"""
Lake Shore Model 224 Temperature Monitor Driver

This driver supports the Lake Shore Model 224 Temperature Monitor with
12 temperature sensor inputs (A, B, C1-C5, D1-D5).

Key differences from Model 218:
- 12 inputs instead of 8, named A, B, C1-C5, D1-D5
- Per-input sensor type configuration (not grouped)
- User curves are shareable across inputs (slots 21-59)
- Ethernet socket requires pacing and single-session semantics
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk
from src.drivers.schema import (
    DeviceGlobalConfigDefinition,
    DeviceSignalConfigDefinition,
    DriverParameter,
    ParameterOption,
)

from .base import BaseReadDevice
from .registry import register_driver
from .session.base import InstrumentSession
from .session.exceptions import SessionError

logger = logging.getLogger(__name__)

# =============================================================================
# Constants and Mappings
# =============================================================================

# Model 224 has 12 inputs in this fixed order
INPUT_ORDER: List[str] = ["A", "B", "C1", "C2", "C3", "C4", "C5", "D1", "D2", "D3", "D4", "D5"]
INPUT_INDEX: Dict[str, int] = {ch: i for i, ch in enumerate(INPUT_ORDER)}

# Sensor types for Model 224 (INTYPE command format differs from 218)
# INTYPE <input>, <sensor type>, <autorange>, <range>, <compensation>, <units>
# Sensor type codes:
#   0 = Disabled
#   1 = Diode
#   2 = Platinum RTD  (front panel: "PTC RTD (Platinum)")
#   3 = NTC RTD       (front panel: "NTC RTD (Cernox)")
_SENSOR_TYPES: Dict[str, int] = {
    "Disabled": 0,
    "Diode": 1,
    "PTC RTD (Platinum)": 2,
    "NTC RTD (Cernox)": 3,
}
_SENSOR_TYPE_NAMES = list(_SENSOR_TYPES.keys())
_SENSOR_TYPE_FROM_CODE: Dict[int, str] = {v: k for k, v in _SENSOR_TYPES.items()}
_SENSOR_TYPE_ALIASES: Dict[str, str] = {
    # Disabled
    "0": "Disabled",
    "disable": "Disabled",
    "disabled": "Disabled",
    "none": "Disabled",
    # Diode
    "1": "Diode",
    "diode": "Diode",
    "silicon diode": "Diode",
    "gaalas diode": "Diode",
    "gallium aluminum arsenide diode": "Diode",
    # PTC / Platinum
    "2": "PTC RTD (Platinum)",
    "ptc": "PTC RTD (Platinum)",
    "pt": "PTC RTD (Platinum)",
    "platinum": "PTC RTD (Platinum)",
    "platinum rtd": "PTC RTD (Platinum)",
    "ptc rtd": "PTC RTD (Platinum)",
    "ptc rtd (platinum)": "PTC RTD (Platinum)",
    "pt-100": "PTC RTD (Platinum)",
    "pt100": "PTC RTD (Platinum)",
    "pt-1000": "PTC RTD (Platinum)",
    "pt1000": "PTC RTD (Platinum)",
    # NTC / Cernox
    "3": "NTC RTD (Cernox)",
    "ntc": "NTC RTD (Cernox)",
    "cernox": "NTC RTD (Cernox)",
    "ntc rtd": "NTC RTD (Cernox)",
    "ntc rtd (cernox)": "NTC RTD (Cernox)",
    "rox": "NTC RTD (Cernox)",
    "carbon glass": "NTC RTD (Cernox)",
    "germanium": "NTC RTD (Cernox)",
    "thermox": "NTC RTD (Cernox)",
}


def _normalize_sensor_type(value: Any) -> str:
    """Normalize user/UI sensor type values to canonical Model 224 names."""
    if value is None:
        return "Diode"
    s = str(value).strip()
    if s in _SENSOR_TYPES:
        return s
    alias = _SENSOR_TYPE_ALIASES.get(s.casefold())
    if alias is not None:
        return alias
    raise ValueError(f"Invalid sensor_type: {value!r}. Expected one of {_SENSOR_TYPE_NAMES}.")


def _sensor_type_option_key(input_name: str) -> str:
    """Legacy device-level option name for per-input sensor type."""
    return f"input_{input_name.lower()}_sensor_type"


_INPUT_SENSOR_OPTION_MAP: Dict[str, str] = {
    input_name: _sensor_type_option_key(input_name) for input_name in INPUT_ORDER
}

# INTYPE range codes by sensor type.
_DIODE_RANGES: Dict[str, int] = {
    "2.5 V": 0,
    "10 V": 1,
}

_PLATINUM_RTD_RANGES: Dict[str, int] = {
    "10 Ohm": 0,
    "30 Ohm": 1,
    "100 Ohm": 2,
    "300 Ohm": 3,
    "1 kOhm": 4,
    "3 kOhm": 5,
    "10 kOhm": 6,
}

_NTC_RTD_RANGES: Dict[str, int] = {
    "10 Ohm": 0,
    "30 Ohm": 1,
    "100 Ohm": 2,
    "300 Ohm": 3,
    "1 kOhm": 4,
    "3 kOhm": 5,
    "10 kOhm": 6,
    "30 kOhm": 7,
    "100 kOhm": 8,
}

_RANGES_BY_SENSOR_TYPE: Dict[str, Dict[str, int]] = {
    "Disabled": {},
    "Diode": _DIODE_RANGES,
    "PTC RTD (Platinum)": _PLATINUM_RTD_RANGES,
    "NTC RTD (Cernox)": _NTC_RTD_RANGES,
}

_PREFERRED_UNITS: Dict[str, int] = {
    "Kelvin": 1,
    "Celsius": 2,
    "Sensor": 3,
}
_PREFERRED_UNITS_FROM_CODE: Dict[int, str] = {v: k for k, v in _PREFERRED_UNITS.items()}
_PREFERRED_UNITS_ALIASES: Dict[str, str] = {
    "1": "Kelvin",
    "kelvin": "Kelvin",
    "k": "Kelvin",
    "2": "Celsius",
    "celsius": "Celsius",
    "c": "Celsius",
    "3": "Sensor",
    "sensor": "Sensor",
    "sensor units": "Sensor",
    "sensor_units": "Sensor",
}


def _normalize_preferred_units(value: Any) -> str:
    """Normalize preferred INTYPE units to canonical names."""
    if value is None:
        return "Kelvin"
    s = str(value).strip()
    if s in _PREFERRED_UNITS:
        return s
    alias = _PREFERRED_UNITS_ALIASES.get(s.casefold())
    if alias is not None:
        return alias
    raise ValueError(
        f"Invalid preferred_units: {value!r}. Expected one of {list(_PREFERRED_UNITS.keys())}."
    )


_DIODE_CURRENTS: Dict[str, int] = {
    "10 uA": 0,
    "1 mA": 1,
}
_DIODE_CURRENT_ALIASES: Dict[str, str] = {
    "0": "10 uA",
    "10 ua": "10 uA",
    "10ua": "10 uA",
    "10 microamp": "10 uA",
    "10 microamps": "10 uA",
    "10 microampere": "10 uA",
    "10 microamperes": "10 uA",
    "1": "1 mA",
    "1 ma": "1 mA",
    "1ma": "1 mA",
    "1 milliamp": "1 mA",
    "1 milliamps": "1 mA",
}


def _normalize_diode_current(value: Any) -> str:
    """Normalize diode current values to canonical names."""
    if value is None:
        return "10 uA"
    s = str(value).strip()
    if s in _DIODE_CURRENTS:
        return s
    alias = _DIODE_CURRENT_ALIASES.get(s.casefold())
    if alias is not None:
        return alias
    raise ValueError(
        f"Invalid diode_current: {value!r}. Expected one of {list(_DIODE_CURRENTS.keys())}."
    )


# Readout kinds exposed by this driver
# Each entry: (SCPI query command, engineering units label)
_READOUTS: Dict[str, Tuple[str, str]] = {
    "temperature_K": ("KRDG?", "K"),
    "temperature_C": ("CRDG?", "C"),
    "sensor_units": ("SRDG?", "SENSOR"),
}

# Curve ranges
# Standard curves: 1-20
# User curves: 21-59
_STANDARD_CURVE_MIN = 1
_STANDARD_CURVE_MAX = 20
_USER_CURVE_MIN = 21
_USER_CURVE_MAX = 59

# Driver policy enums
_READ_STRATEGIES = {"auto", "force_bulk", "force_individual"}
_CURVE_POLICIES = {"ignore", "verify", "set"}
_MISSING_CURVE_POLICIES = {"fail", "fallback_to_sensor_units", "warn_only"}

_DEFAULT_SENSOR_TYPE = "Diode"
_DEFAULT_PREFERRED_UNITS = "Kelvin"
_DEFAULT_DIODE_CURRENT = "10 uA"
_DEFAULT_FILTER_ON = False
_DEFAULT_FILTER_POINTS = 8
_DEFAULT_FILTER_WINDOW = 10

# Pacing defaults for 224 (ethernet socket is sensitive)
_DEFAULT_MIN_INTER_COMMAND_DELAY_S = 0.05
_DEFAULT_MAX_TRANSACTIONS_PER_SECOND = 20


# =============================================================================
# Data Classes
# =============================================================================


@dataclass(frozen=True)
class _InputConfig:
    """Resolved configuration for a physical input."""

    input_name: str
    sensor_type: str
    sensor_type_code: int
    preferred_units: str
    preferred_units_code: int
    autorange: bool
    range_code: int
    compensation: bool
    diode_current: Optional[str]
    diode_current_code: Optional[int]
    curve_number: int  # 0 = no curve, 1-20 = standard, 21-59 = user
    filter_config: Dict[str, int]  # on, points, window


@dataclass(frozen=True)
class _SignalSpec:
    """Internal signal specification."""

    signal_id: str
    input_name: str  # One of INPUT_ORDER
    readout: str  # key into _READOUTS
    query_cmd: str  # e.g. "KRDG?"
    units: str  # e.g. "K", "SENSOR"
    rate_hz: float
    # Per-signal curve config (resolved from options)
    curve_number: Optional[int] = None  # Explicit curve setting for this signal


@dataclass
class _PacingState:
    """Rate limiting state for communication."""

    last_command_time: float = 0.0
    min_inter_command_delay_s: float = _DEFAULT_MIN_INTER_COMMAND_DELAY_S


# =============================================================================
# Driver Implementation
# =============================================================================


@register_driver("lakeshore224")
class Lakeshore224Driver(BaseReadDevice):
    """
    Driver for Lake Shore Model 224 Temperature Monitor.

    Key features:
    - 12 inputs: A, B, C1-C5, D1-D5
    - Per-input sensor type configuration
    - Shared user curve slots (21-59)
    - Rate-limited communication for ethernet stability
    - Multiple signals per input (e.g., temperature + sensor_units)
    """

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)

        # Configure termination for socket connections
        if hasattr(session, "resource_name") and "SOCKET" in session.resource_name.upper():
            session.read_termination = "\n"
            session.write_termination = "\n"

        # Signal and configuration state
        self._signals: Dict[str, _SignalSpec] = {}
        self._raw_signal_options: Dict[str, Dict[str, Any]] = {}
        self._device_opts: Dict[str, Any] = {}

        # Per-input resolved configuration
        self._input_configs: Dict[str, _InputConfig] = {}
        self._used_inputs: Set[str] = set()

        # Status polling
        self._status_enabled: bool = False
        self._status_period_s: float = 1.0
        self._last_status_poll_t: float = 0.0
        self._status_cache: Dict[str, Dict[str, Any]] = {}

        # Pacing for rate limiting
        self._pacing = _PacingState()
        self._lock = threading.Lock()

        self._log_prefix = f"[{self.id}]"

    # =========================================================================
    # Detection / Capabilities
    # =========================================================================

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        """Detect if this session is connected to a LakeShore 224."""
        try:
            resp = session.query("*IDN?")
            return "MODEL224" in resp.upper() or "LSCI,MODEL224" in resp.upper()
        except Exception:
            return False

    @classmethod
    def supports_web_ui(cls) -> bool:
        """LakeShore 224 supports web interface via HTTP when on TCP/IP."""
        return True

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        """Return driver capabilities for UI/introspection."""
        return {
            "channels": INPUT_ORDER.copy(),
            "inputs": INPUT_ORDER.copy(),
            "sensor_types": _SENSOR_TYPE_NAMES,
            "readouts": list(_READOUTS.keys()),
            "readout_map": {
                "temperature_K": "Temperature (K)",
                "temperature_C": "Temperature (C)",
                "sensor_units": "Sensor Units",
            },
            "sensor_map_strategy": "per_signal",
            "ranges_by_sensor_type": {
                stype: list(ranges.keys()) for stype, ranges in _RANGES_BY_SENSOR_TYPE.items()
            },
            "preferred_units": list(_PREFERRED_UNITS.keys()),
            "diode_currents": list(_DIODE_CURRENTS.keys()),
            "read_strategies": sorted(_READ_STRATEGIES),
            "curve_policies": sorted(_CURVE_POLICIES),
            "missing_curve_policies": sorted(_MISSING_CURVE_POLICIES),
            "standard_curve_range": [_STANDARD_CURVE_MIN, _STANDARD_CURVE_MAX],
            "user_curve_range": [_USER_CURVE_MIN, _USER_CURVE_MAX],
            "defaults": {
                "sensor_type": _DEFAULT_SENSOR_TYPE,
                "autorange": True,
                "range": "2.5 V",
                "compensation": True,
                "readout": "sensor_units",
                "preferred_units": _DEFAULT_PREFERRED_UNITS,
                "diode_current": _DEFAULT_DIODE_CURRENT,
                "filter_on": _DEFAULT_FILTER_ON,
                "filter_points": _DEFAULT_FILTER_POINTS,
                "filter_window": _DEFAULT_FILTER_WINDOW,
                "use_existing_curve": True,
                "curve_number": 0,
                "read_strategy": "auto",
                "bulk_threshold": 3,
                "curve_policy": "verify",
                "missing_curve_policy": "warn_only",
                "disable_unused_inputs": True,
                "status_enabled": False,
                "status_period_s": 1.0,
                "min_inter_command_delay_s": _DEFAULT_MIN_INTER_COMMAND_DELAY_S,
                "verify_input_programming": True,
            },
        }

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        """Define global device configuration parameters."""
        read_strategy = DriverParameter(
            name="read_strategy",
            label="Read Strategy",
            type="select",
            options=[
                ParameterOption(label="Auto", value="auto"),
                ParameterOption(label="Force Bulk", value="force_bulk"),
                ParameterOption(label="Force Individual", value="force_individual"),
            ],
            default="auto",
            description="Controls how readings are fetched. Auto chooses bulk when beneficial.",
        )

        bulk_threshold = DriverParameter(
            name="bulk_threshold",
            label="Bulk Threshold",
            type="int",
            default=3,
            min=1,
            max=12,
            description="Number of channels that triggers bulk read (auto strategy).",
        )

        curve_policy = DriverParameter(
            name="curve_policy",
            label="Curve Policy",
            type="select",
            options=[
                ParameterOption(label="Ignore (Don't Touch)", value="ignore"),
                ParameterOption(label="Verify Only", value="verify"),
                ParameterOption(label="Set Curves", value="set"),
            ],
            default="verify",
            description="Controls temperature curve handling at startup.",
        )

        missing_curve_policy = DriverParameter(
            name="missing_curve_policy",
            label="Missing Curve Policy",
            type="select",
            options=[
                ParameterOption(label="Fail", value="fail"),
                ParameterOption(label="Fallback to Sensor Units", value="fallback_to_sensor_units"),
                ParameterOption(label="Warn Only", value="warn_only"),
            ],
            default="warn_only",
            description="Action when a temperature readout has no valid curve.",
        )

        disable_unused = DriverParameter(
            name="disable_unused_inputs",
            label="Disable Unused Inputs",
            type="bool",
            default=True,
            description="Turn off unused inputs to improve scan rate.",
        )

        verify_input_programming = DriverParameter(
            name="verify_input_programming",
            label="Verify INTYPE Readback",
            type="bool",
            default=True,
            description="After programming each input, read INTYPE? and fail on mismatch.",
        )

        status_enabled = DriverParameter(
            name="status_enabled",
            label="Enable Status Polling",
            type="bool",
            default=False,
            description="Periodically query RDGST for status flags.",
        )

        status_period_s = DriverParameter(
            name="status_period_s",
            label="Status Poll Period (s)",
            type="float",
            default=1.0,
            min=0.1,
            max=60.0,
            step=0.1,
            visible_if={"status_enabled": True},
            description="How often to poll input status.",
        )

        min_inter_command_delay_s = DriverParameter(
            name="min_inter_command_delay_s",
            label="Min Command Delay (s)",
            type="float",
            default=_DEFAULT_MIN_INTER_COMMAND_DELAY_S,
            min=0.0,
            max=1.0,
            step=0.01,
            description="Minimum delay between commands (for socket stability).",
        )

        return DeviceGlobalConfigDefinition(
            parameters=[
                read_strategy,
                bulk_threshold,
                curve_policy,
                missing_curve_policy,
                disable_unused,
                verify_input_programming,
                status_enabled,
                status_period_s,
                min_inter_command_delay_s,
            ]
        )

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        """Define per-signal/channel configuration parameters."""
        sensor_type_options = [
            ParameterOption(label=name, value=name) for name in _SENSOR_TYPE_NAMES
        ]
        sensor_type = DriverParameter(
            name="sensor_type",
            label="Sensor Type",
            type="select",
            options=sensor_type_options,
            default=_DEFAULT_SENSOR_TYPE,
            description="INTYPE sensor type for this physical input.",
        )

        preferred_units = DriverParameter(
            name="preferred_units",
            label="Preferred Units",
            type="select",
            options=[ParameterOption(label=name, value=name) for name in _PREFERRED_UNITS.keys()],
            default=_DEFAULT_PREFERRED_UNITS,
            description="INTYPE units: Kelvin, Celsius, or Sensor.",
        )

        autorange = DriverParameter(
            name="autorange",
            label="Autorange",
            type="bool",
            default=True,
            visible_if={"sensor_type": ["PTC RTD (Platinum)", "NTC RTD (Cernox)"]},
            description="RTD autorange (ignored for Diode and Disabled).",
        )

        range_options_map: Dict[str, List[ParameterOption]] = {}
        for stype, ranges in _RANGES_BY_SENSOR_TYPE.items():
            range_options_map[stype] = [
                ParameterOption(label=name, value=name) for name in ranges.keys()
            ]

        default_range = list(_DIODE_RANGES.keys())[0] if _DIODE_RANGES else ""
        range_param = DriverParameter(
            name="range",
            label="Range",
            type="select",
            default=default_range,
            dependency="sensor_type",
            options_map=range_options_map,
            visible_if={"sensor_type": ["Diode", "PTC RTD (Platinum)", "NTC RTD (Cernox)"]},
            description="For RTD sensors this is used when autorange is off. Diode uses fixed range selection.",
        )

        compensation = DriverParameter(
            name="compensation",
            label="Current Reversal Compensation",
            type="bool",
            default=True,
            visible_if={"sensor_type": ["PTC RTD (Platinum)", "NTC RTD (Cernox)"]},
            description="Current reversal compensation for RTD sensors (ignored for Diode).",
        )

        diode_current = DriverParameter(
            name="diode_current",
            label="Diode Current",
            type="select",
            options=[ParameterOption(label=name, value=name) for name in _DIODE_CURRENTS.keys()],
            default=_DEFAULT_DIODE_CURRENT,
            visible_if={"sensor_type": ["Diode"]},
            description="10 uA (calibrated) or 1 mA (not calibrated for standard Lake Shore diodes).",
        )

        filter_on = DriverParameter(
            name="filter_on",
            label="Filter Enable",
            type="bool",
            default=_DEFAULT_FILTER_ON,
            description="Enable per-input reading filter (FILTER command).",
        )
        filter_points = DriverParameter(
            name="filter_points",
            label="Filter Points",
            type="int",
            default=_DEFAULT_FILTER_POINTS,
            min=2,
            max=64,
            visible_if={"filter_on": True},
        )
        filter_window = DriverParameter(
            name="filter_window",
            label="Filter Window (%)",
            type="int",
            default=_DEFAULT_FILTER_WINDOW,
            min=1,
            max=10,
            visible_if={"filter_on": True},
        )

        readout_options = [
            ParameterOption(label="Temperature (K)", value="temperature_K"),
            ParameterOption(label="Temperature (C)", value="temperature_C"),
            ParameterOption(label="Sensor Units", value="sensor_units"),
        ]
        readout = DriverParameter(
            name="readout",
            label="Readout",
            type="select",
            options=readout_options,
            default="sensor_units",
            description="Value to read from this input.",
        )

        use_existing_curve = DriverParameter(
            name="use_existing_curve",
            label="Use Existing Curve",
            type="bool",
            default=True,
            visible_if={"readout": ["temperature_K", "temperature_C"]},
            description="Don't modify curve assignment (use what's on instrument).",
        )

        curve_number = DriverParameter(
            name="curve_number",
            label="Curve Number",
            type="int",
            default=0,
            min=0,
            max=_USER_CURVE_MAX,
            visible_if={"readout": ["temperature_K", "temperature_C"], "use_existing_curve": False},
            description="Calibration curve: 0=none, 1-20=standard, 21-59=user.",
        )

        return DeviceSignalConfigDefinition(
            channels=INPUT_ORDER.copy(),
            parameters=[
                sensor_type,
                preferred_units,
                autorange,
                range_param,
                compensation,
                diode_current,
                filter_on,
                filter_points,
                filter_window,
                readout,
                use_existing_curve,
                curve_number,
            ],
        )

    @classmethod
    def validate_global_configuration(cls, settings: Dict[str, Any]) -> None:
        """Validate global device settings."""
        read_strategy = settings.get("read_strategy", "auto")
        if read_strategy not in _READ_STRATEGIES:
            raise ValueError(f"Invalid read_strategy: {read_strategy}")

        curve_policy = settings.get("curve_policy", "verify")
        if curve_policy not in _CURVE_POLICIES:
            raise ValueError(f"Invalid curve_policy: {curve_policy}")

        if "verify_input_programming" in settings:
            bool(settings["verify_input_programming"])

    @classmethod
    def validate_signal_configuration(
        cls, settings: ReadSettings, channel: str | None = None
    ) -> None:
        """Validate per-signal configuration."""
        opts = settings.options

        # Validate channel
        if channel and channel not in INPUT_ORDER:
            raise ValueError(f"Invalid channel '{channel}'. Must be one of {INPUT_ORDER}")

        sensor_type = _normalize_sensor_type(opts.get("sensor_type", _DEFAULT_SENSOR_TYPE))
        preferred_units = _normalize_preferred_units(
            opts.get("preferred_units", _DEFAULT_PREFERRED_UNITS)
        )
        _ = preferred_units  # normalized for validation side effect
        diode_current = _normalize_diode_current(opts.get("diode_current", _DEFAULT_DIODE_CURRENT))
        _ = diode_current

        if "autorange" in opts:
            bool(opts.get("autorange"))
        if "compensation" in opts:
            bool(opts.get("compensation"))

        range_name = opts.get("range")
        if range_name is not None:
            available_ranges = _RANGES_BY_SENSOR_TYPE.get(sensor_type, {})
            if range_name not in available_ranges:
                raise ValueError(
                    f"Invalid range '{range_name}' for sensor_type '{sensor_type}'. "
                    f"Allowed: {list(available_ranges.keys())}"
                )

        filter_points = int(opts.get("filter_points", _DEFAULT_FILTER_POINTS))
        filter_window = int(opts.get("filter_window", _DEFAULT_FILTER_WINDOW))
        if not (2 <= filter_points <= 64):
            raise ValueError(f"Invalid filter_points: {filter_points}. Must be 2..64.")
        if not (1 <= filter_window <= 10):
            raise ValueError(f"Invalid filter_window: {filter_window}. Must be 1..10.")

        readout = opts.get("readout", "sensor_units")
        if readout not in _READOUTS:
            raise ValueError(f"Invalid readout: {readout}")

        if readout in {"temperature_K", "temperature_C"} and not bool(
            opts.get("use_existing_curve", True)
        ):
            curve_number = opts.get("curve_number", 0)
            curve_number = int(curve_number)
            if curve_number != 0 and not (_STANDARD_CURVE_MIN <= curve_number <= _USER_CURVE_MAX):
                raise ValueError(
                    f"Invalid curve_number: {curve_number}. "
                    f"Must be 0, {_STANDARD_CURVE_MIN}-{_STANDARD_CURVE_MAX} (standard), "
                    f"or {_USER_CURVE_MIN}-{_USER_CURVE_MAX} (user)."
                )

    def list_channels(self) -> List[str]:
        """Return available input channels."""
        return INPUT_ORDER.copy()

    # =========================================================================
    # Configuration
    # =========================================================================

    def configure_device(self, settings: Dict[str, Any]) -> None:
        """Apply global device settings."""
        super().configure_device(settings)

        # Configure pacing
        self._pacing.min_inter_command_delay_s = float(
            settings.get("min_inter_command_delay_s", _DEFAULT_MIN_INTER_COMMAND_DELAY_S)
        )

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        """Configure channels/signals for acquisition."""
        if not channel_settings:
            self._signals = {}
            self._raw_signal_options = {}
            self._device_opts = {}
            self._input_configs = {}
            self._used_inputs = set()
            self._status_cache = {}
            return

        # Helper to get options from device_settings or defaults
        def get_device_opt(key: str, default: Any) -> Any:
            if (
                hasattr(self, "device_settings")
                and self.device_settings
                and key in self.device_settings
            ):
                return self.device_settings[key]
            return default

        # Device-level options
        self._device_opts = {
            "read_strategy": get_device_opt("read_strategy", "auto"),
            "bulk_threshold": int(get_device_opt("bulk_threshold", 3)),
            "curve_policy": get_device_opt("curve_policy", "verify"),
            "missing_curve_policy": get_device_opt("missing_curve_policy", "warn_only"),
            "disable_unused_inputs": bool(get_device_opt("disable_unused_inputs", True)),
            "verify_input_programming": bool(get_device_opt("verify_input_programming", True)),
            "status_enabled": bool(get_device_opt("status_enabled", False)),
            "status_period_s": float(get_device_opt("status_period_s", 1.0)),
            "min_inter_command_delay_s": float(
                get_device_opt("min_inter_command_delay_s", _DEFAULT_MIN_INTER_COMMAND_DELAY_S)
            ),
            # Legacy global defaults kept only for backward compatibility with existing configs.
            "legacy_preferred_units": _normalize_preferred_units(
                get_device_opt("preferred_units", _DEFAULT_PREFERRED_UNITS)
            ),
        }
        for _input_name, opt_key in _INPUT_SENSOR_OPTION_MAP.items():
            self._device_opts[opt_key] = _normalize_sensor_type(
                get_device_opt(opt_key, _DEFAULT_SENSOR_TYPE)
            )

        self._status_enabled = self._device_opts["status_enabled"]
        self._status_period_s = max(0.1, self._device_opts["status_period_s"])
        self._pacing.min_inter_command_delay_s = self._device_opts["min_inter_command_delay_s"]

        # Build per-signal specs and collect per-input configurations
        signals: Dict[str, _SignalSpec] = {}
        raw_opts: Dict[str, Dict[str, Any]] = {}
        used_inputs: Set[str] = set()

        # Track per-input configuration for conflict detection
        input_config_sources: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}

        for signal_id, settings in channel_settings.items():
            opts = dict(settings.options or {})
            raw_opts[signal_id] = opts

            # Resolve input name
            input_name = self._resolve_input(signal_id, opts)
            if input_name not in INPUT_ORDER:
                raise ValueError(
                    f"Invalid input '{input_name}' for signal '{signal_id}'. "
                    f"Must be one of {INPUT_ORDER}"
                )

            # Resolve readout
            readout = opts.get("readout", "sensor_units")
            if readout not in _READOUTS:
                raise ValueError(
                    f"Invalid readout '{readout}' for signal '{signal_id}'. "
                    f"Must be one of {list(_READOUTS.keys())}"
                )

            query_cmd, units = _READOUTS[readout]

            # Resolve curve number for temperature readouts
            curve_number = None
            if readout in {"temperature_K", "temperature_C"}:
                use_existing = opts.get("use_existing_curve", True)
                if not use_existing:
                    curve_number = int(opts.get("curve_number", 0))

            signals[signal_id] = _SignalSpec(
                signal_id=signal_id,
                input_name=input_name,
                readout=readout,
                query_cmd=query_cmd,
                units=units,
                rate_hz=float(settings.rate_hz),
                curve_number=curve_number,
            )
            used_inputs.add(input_name)

            # Track config sources for conflict detection
            input_config_sources.setdefault(input_name, []).append((signal_id, opts))

        # Resolve per-input configurations (filter params also resolved here)
        input_configs: Dict[str, _InputConfig] = {}
        for input_name in used_inputs:
            config = self._resolve_input_config(input_name, input_config_sources[input_name])
            input_configs[input_name] = config

        # Store state
        self._signals = signals
        self._raw_signal_options = raw_opts
        self._used_inputs = used_inputs
        self._input_configs = input_configs

        # Reset caches
        self._status_cache = {}
        self._last_status_poll_t = 0.0

    def _resolve_input(self, signal_id: str, opts: Dict[str, Any]) -> str:
        """Resolve the physical input name from signal options."""
        for key in ("channel", "input", "ch"):
            if key in opts and opts[key] is not None:
                val = str(opts[key]).upper()
                if val in INPUT_ORDER:
                    return val
                raise ValueError(
                    f"Invalid input specifier '{val}' in signal '{signal_id}'. "
                    f"Use one of: {INPUT_ORDER}"
                )

        signal_upper = signal_id.upper()
        if signal_upper in INPUT_ORDER:
            return signal_upper

        raise ValueError(
            f"Cannot resolve input for signal '{signal_id}'. "
            f"Provide options['channel'] as one of {INPUT_ORDER}"
        )

    def _resolve_input_config(
        self, input_name: str, sources: List[Tuple[str, Dict[str, Any]]]
    ) -> _InputConfig:
        """Resolve configuration for a physical input."""
        sensor_types: List[str] = []
        preferred_units_values: List[str] = []
        autoranges: List[bool] = []
        ranges: List[str] = []
        compensations: List[bool] = []
        diode_currents: List[str] = []
        curve_numbers: List[int] = []

        filters_on: List[bool] = []
        filters_points: List[int] = []
        filters_window: List[int] = []

        for _signal_id, opts in sources:
            if "sensor_type" in opts:
                sensor_types.append(_normalize_sensor_type(opts["sensor_type"]))
            if "preferred_units" in opts:
                preferred_units_values.append(_normalize_preferred_units(opts["preferred_units"]))
            if "autorange" in opts:
                autoranges.append(bool(opts["autorange"]))
            if "range" in opts:
                ranges.append(str(opts["range"]))
            if "compensation" in opts:
                compensations.append(bool(opts["compensation"]))
            if "diode_current" in opts:
                diode_currents.append(_normalize_diode_current(opts["diode_current"]))
            if "curve_number" in opts and not opts.get("use_existing_curve", True):
                curve_numbers.append(int(opts["curve_number"]))

            if "filter_on" in opts:
                filters_on.append(bool(opts["filter_on"]))
            if "filter_points" in opts:
                filters_points.append(int(opts["filter_points"]))
            if "filter_window" in opts:
                filters_window.append(int(opts["filter_window"]))

        # Sensor type and units
        default_sensor_type = _normalize_sensor_type(
            self._device_opts.get(_INPUT_SENSOR_OPTION_MAP[input_name], _DEFAULT_SENSOR_TYPE)
        )
        default_preferred_units = _normalize_preferred_units(
            self._device_opts.get("legacy_preferred_units", _DEFAULT_PREFERRED_UNITS)
        )
        sensor_type = self._consistent_or_default(
            sensor_types,
            default_sensor_type,
            f"sensor_type for input {input_name}",
        )
        preferred_units = self._consistent_or_default(
            preferred_units_values,
            default_preferred_units,
            f"preferred_units for input {input_name}",
        )
        preferred_units_code = _PREFERRED_UNITS[preferred_units]

        # Sensor-specific behavior
        if sensor_type in {"Disabled", "Diode"}:
            autorange = False
            compensation = False
        else:
            autorange = self._consistent_or_default(
                autoranges, True, f"autorange for input {input_name}"
            )
            compensation = self._consistent_or_default(
                compensations, True, f"compensation for input {input_name}"
            )

        available_ranges = _RANGES_BY_SENSOR_TYPE.get(sensor_type, {})
        default_range = list(available_ranges.keys())[0] if available_ranges else None
        if sensor_type == "Disabled":
            range_code = 0
        elif sensor_type in {"PTC RTD (Platinum)", "NTC RTD (Cernox)"} and autorange:
            # With autorange enabled, user-selected range is ignored by the instrument.
            range_code = 0
        else:
            range_name = self._consistent_or_default(
                ranges, default_range, f"range for input {input_name}"
            )
            if range_name not in available_ranges:
                raise ValueError(
                    f"Invalid range '{range_name}' for input {input_name} and sensor_type '{sensor_type}'. "
                    f"Allowed: {list(available_ranges.keys())}"
                )
            range_code = available_ranges[range_name]

        curve_number = self._consistent_or_default(
            curve_numbers, 0, f"curve_number for input {input_name}"
        )

        sensor_type_code = _SENSOR_TYPES[sensor_type]

        if sensor_type == "Diode":
            diode_current = self._consistent_or_default(
                diode_currents,
                _DEFAULT_DIODE_CURRENT,
                f"diode_current for input {input_name}",
            )
            diode_current_code = _DIODE_CURRENTS[diode_current]
        else:
            diode_current = None
            diode_current_code = None

        f_on = self._consistent_or_default(
            filters_on, _DEFAULT_FILTER_ON, f"filter_on for input {input_name}"
        )
        f_points = self._consistent_or_default(
            filters_points, _DEFAULT_FILTER_POINTS, f"filter_points for input {input_name}"
        )
        f_window = self._consistent_or_default(
            filters_window, _DEFAULT_FILTER_WINDOW, f"filter_window for input {input_name}"
        )
        if not (2 <= int(f_points) <= 64):
            raise ValueError(
                f"Invalid filter_points for input {input_name}: {f_points}. Must be 2..64."
            )
        if not (1 <= int(f_window) <= 10):
            raise ValueError(
                f"Invalid filter_window for input {input_name}: {f_window}. Must be 1..10."
            )
        if sensor_type == "Disabled":
            f_on = False

        filter_cfg = {
            "on": int(bool(f_on)),
            "points": int(f_points),
            "window": int(f_window),
        }

        return _InputConfig(
            input_name=input_name,
            sensor_type=sensor_type,
            sensor_type_code=sensor_type_code,
            preferred_units=preferred_units,
            preferred_units_code=preferred_units_code,
            autorange=autorange,
            range_code=range_code,
            compensation=compensation,
            diode_current=diode_current,
            diode_current_code=diode_current_code,
            curve_number=curve_number,
            filter_config=filter_cfg,
        )

    def _consistent_or_default(self, values: List[Any], default: Any, label: str) -> Any:
        if not values:
            return default
        first = values[0]
        for v in values[1:]:
            if v != first:
                raise ValueError(f"Inconsistent {label}: {values}")
        return first

    # =========================================================================
    # Acquisition Lifecycle
    # =========================================================================

    def start_acquisition(self) -> None:
        """Configure hardware and start acquisition."""
        if not self._signals:
            return

        logger.info(f"{self._log_prefix} Starting acquisition...")
        verify_programming = bool(self._device_opts.get("verify_input_programming", True))

        # Step 0: Disable unused inputs if requested
        if self._device_opts.get("disable_unused_inputs", True):
            logger.info(f"{self._log_prefix} Step 0: Disabling unused inputs...")
            for input_name in INPUT_ORDER:
                if input_name not in self._used_inputs:
                    self._write_paced(
                        f"INTYPE {input_name},0,0,0,0,{_PREFERRED_UNITS[_DEFAULT_PREFERRED_UNITS]}"
                    )

        # Step 1: Configure INTYPE
        logger.info(f"{self._log_prefix} Step 1: Configuring input types (INTYPE)...")
        for input_name in sorted(self._used_inputs, key=lambda x: INPUT_INDEX[x]):
            cfg = self._input_configs[input_name]
            autorange_val = 1 if cfg.autorange else 0
            comp_val = 1 if cfg.compensation else 0
            self._write_paced(
                f"INTYPE {input_name},{cfg.sensor_type_code},{autorange_val},"
                f"{cfg.range_code},{comp_val},{cfg.preferred_units_code}"
            )
            if verify_programming:
                self._verify_intype_programming(input_name, cfg)

        # Step 1b: Configure diode current after INTYPE (INTYPE->Diode resets current to 10 uA).
        logger.info(f"{self._log_prefix} Step 1b: Configuring diode current (DIOCUR)...")
        for input_name in sorted(self._used_inputs, key=lambda x: INPUT_INDEX[x]):
            cfg = self._input_configs[input_name]
            if cfg.sensor_type == "Diode" and cfg.diode_current_code is not None:
                self._write_paced(f"DIOCUR {input_name},{cfg.diode_current_code}")

        # Step 1c: Configure per-input filters.
        logger.info(f"{self._log_prefix} Step 1c: Configuring filters (FILTER)...")
        for input_name in sorted(self._used_inputs, key=lambda x: INPUT_INDEX[x]):
            cfg = self._input_configs[input_name]
            fcfg = cfg.filter_config
            if cfg.sensor_type == "Disabled":
                self._write_paced(f"FILTER {input_name},0,2,1")
                continue
            self._write_paced(
                f"FILTER {input_name},{1 if fcfg['on'] else 0},{fcfg['points']},{fcfg['window']}"
            )

        # Step 2: Configure curves (INCRV).
        curve_policy = str(self._device_opts.get("curve_policy", "verify")).lower()
        missing_curve_policy = str(
            self._device_opts.get("missing_curve_policy", "warn_only")
        ).lower()
        inputs_needing_curves = self._inputs_using_temperature()

        if inputs_needing_curves:
            logger.info(
                f"{self._log_prefix} Step 2: Configuring curves (INCRV), "
                f"policy='{curve_policy}', missing_policy='{missing_curve_policy}'..."
            )
            if curve_policy == "set":
                self._apply_curves_set(inputs_needing_curves, missing_curve_policy)
            elif curve_policy == "verify":
                self._verify_curves(inputs_needing_curves, missing_curve_policy)

        time.sleep(0.1)

        logger.info(f"{self._log_prefix} Acquisition started successfully.")

    def _verify_intype_programming(self, input_name: str, cfg: _InputConfig) -> None:
        """Read back INTYPE and fail early when the instrument did not apply requested settings."""
        resp = self._query_paced(f"INTYPE? {input_name}").strip()
        parts = [p.strip() for p in resp.split(",")]
        if len(parts) < 5:
            raise ValueError(f"INTYPE verify failed for {input_name}: malformed response {resp!r}")

        sensor_code = int(parts[0])
        autorange_code = int(parts[1])
        range_code = int(parts[2])
        compensation_code = int(parts[3])
        units_code = int(parts[4])

        if sensor_code != cfg.sensor_type_code:
            raise ValueError(
                f"INTYPE verify failed for {input_name}: wrote sensor={cfg.sensor_type_code} "
                f"({cfg.sensor_type}), read sensor={sensor_code} (resp={resp!r})"
            )
        if units_code != cfg.preferred_units_code:
            raise ValueError(
                f"INTYPE verify failed for {input_name}: wrote units={cfg.preferred_units_code} "
                f"({cfg.preferred_units}), read units={units_code} (resp={resp!r})"
            )
        expected_autorange = 1 if cfg.autorange else 0
        expected_comp = 1 if cfg.compensation else 0
        if autorange_code != expected_autorange:
            raise ValueError(
                f"INTYPE verify failed for {input_name}: wrote autorange={expected_autorange}, "
                f"read autorange={autorange_code} (resp={resp!r})"
            )
        if compensation_code != expected_comp:
            raise ValueError(
                f"INTYPE verify failed for {input_name}: wrote compensation={expected_comp}, "
                f"read compensation={compensation_code} (resp={resp!r})"
            )
        if not cfg.autorange and range_code != cfg.range_code:
            raise ValueError(
                f"INTYPE verify failed for {input_name}: wrote range={cfg.range_code}, "
                f"read range={range_code} (resp={resp!r})"
            )

    def _apply_curves_set(self, inputs: Set[str], missing_policy: str) -> None:
        """Apply curve settings to inputs (curve_policy='set')."""
        for input_name in sorted(inputs, key=lambda x: INPUT_INDEX[x]):
            # Check if any signal requests a specific curve
            curve_number = self._get_curve_for_input(input_name)

            if curve_number is None or curve_number == 0:
                # No curve specified - check missing policy
                if missing_policy == "fail":
                    raise ValueError(
                        f"Input {input_name} requires temperature readout but no curve specified. "
                        "Set curve_number in signal options or change missing_curve_policy."
                    )
                elif missing_policy == "fallback_to_sensor_units":
                    logger.warning(
                        f"{self._log_prefix}   Input {input_name}: No curve, will return sensor units."
                    )
                else:  # warn_only
                    logger.warning(
                        f"{self._log_prefix}   Input {input_name}: No curve specified, "
                        "using existing instrument setting."
                    )
                continue

            # Set the curve
            curve_name = self._query_curve_name(curve_number)
            logger.info(
                f"{self._log_prefix}   Setting Input {input_name} → {curve_name} (curve {curve_number})"
            )
            self._write_paced(f"INCRV {input_name},{curve_number}")

            # Verify it was set correctly
            time.sleep(0.05)
            try:
                actual = int(self._query_paced(f"INCRV? {input_name}").strip())
                if actual != curve_number:
                    if actual == 0:
                        raise ValueError(
                            f"Input {input_name}: INCRV returned 0 after setting curve {curve_number}. "
                            "The curve may be incompatible with the sensor type or missing."
                        )
                    else:
                        raise ValueError(
                            f"Input {input_name}: Curve mismatch after set. "
                            f"Expected {curve_number}, got {actual}."
                        )
            except ValueError:
                raise
            except Exception as e:
                logger.warning(f"{self._log_prefix} Failed to verify INCRV for {input_name}: {e}")

    def _verify_curves(self, inputs: Set[str], missing_policy: str) -> None:
        """Verify curve settings on inputs (curve_policy='verify')."""
        for input_name in sorted(inputs, key=lambda x: INPUT_INDEX[x]):
            try:
                actual = int(self._query_paced(f"INCRV? {input_name}").strip())

                expected = self._get_curve_for_input(input_name)

                if expected is not None and expected != 0:
                    # We expect a specific curve
                    if actual != expected:
                        expected_name = self._query_curve_name(expected)
                        actual_name = self._query_curve_name(actual) if actual > 0 else "none"
                        raise ValueError(
                            f"Input {input_name}: Curve mismatch. "
                            f"Expected {expected_name} (curve {expected}), "
                            f"instrument has {actual_name} (curve {actual}). "
                            "Use curve_policy='set' to auto-configure."
                        )
                    curve_name = self._query_curve_name(actual)
                    logger.info(
                        f"{self._log_prefix}   Input {input_name}: Verified curve → {curve_name} (curve {actual})"
                    )
                else:
                    # No expected curve - just check instrument has something
                    if actual == 0:
                        if missing_policy == "fail":
                            raise ValueError(
                                f"Input {input_name}: No curve assigned but temperature readout requested."
                            )
                        elif missing_policy == "warn_only":
                            logger.warning(
                                f"{self._log_prefix}   Input {input_name}: No curve assigned (INCRV=0)"
                            )
                        else:  # fallback_to_sensor_units
                            logger.warning(
                                f"{self._log_prefix}   Input {input_name}: No curve, readings may be raw."
                            )
                    else:
                        curve_name = self._query_curve_name(actual)
                        logger.info(
                            f"{self._log_prefix}   Input {input_name}: Using existing curve → "
                            f"{curve_name} (curve {actual})"
                        )
            except ValueError:
                raise
            except Exception as e:
                logger.warning(f"{self._log_prefix} Failed to verify INCRV for {input_name}: {e}")

    def _inputs_using_temperature(self) -> Set[str]:
        """Get inputs that have temperature readout signals."""
        inputs: Set[str] = set()
        for spec in self._signals.values():
            if spec.readout in {"temperature_K", "temperature_C"}:
                inputs.add(spec.input_name)
        return inputs

    def _get_curve_for_input(self, input_name: str) -> Optional[int]:
        """Get the curve number requested for an input (from any signal)."""
        for spec in self._signals.values():
            if spec.input_name == input_name and spec.curve_number is not None:
                return spec.curve_number
        return None

    def stop_acquisition(self) -> None:
        """Stop acquisition (no-op for this device)."""
        pass

    # =========================================================================
    # Reading
    # =========================================================================

    def read(self) -> Dict[str, SampleChunk]:
        """Read current values from configured signals."""
        if not self._signals:
            return {}

        t0 = time.time()

        # Refresh status if enabled
        if self._status_enabled:
            self._maybe_poll_status(t0)

        # Group signals by query command
        cmd_to_inputs: Dict[str, Set[str]] = {}
        for spec in self._signals.values():
            cmd_to_inputs.setdefault(spec.query_cmd, set()).add(spec.input_name)

        # Execute queries
        read_strategy = str(self._device_opts.get("read_strategy", "auto")).lower()
        bulk_threshold = int(self._device_opts.get("bulk_threshold", 3))

        values_by_cmd_input: Dict[Tuple[str, str], float] = {}

        for cmd, inputs in cmd_to_inputs.items():
            use_bulk = False
            if read_strategy == "force_bulk":
                use_bulk = True
            elif read_strategy == "force_individual":
                use_bulk = False
            else:  # auto
                use_bulk = len(inputs) >= bulk_threshold

            if use_bulk:
                try:
                    resp = self._query_paced(f"{cmd} 0")
                    all_vals = self._parse_bulk_values(resp, cmd)
                    for input_name in inputs:
                        idx = INPUT_INDEX[input_name]
                        values_by_cmd_input[(cmd, input_name)] = all_vals[idx]
                except Exception as e:
                    logger.warning(f"{self._log_prefix} Bulk read failed for {cmd}: {e}")
                    # Fallback to individual reads
                    for input_name in inputs:
                        self._try_individual_read(cmd, input_name, values_by_cmd_input)
            else:
                for input_name in inputs:
                    self._try_individual_read(cmd, input_name, values_by_cmd_input)

        # Build output chunks
        out: Dict[str, SampleChunk] = {}
        missing_policy = str(self._device_opts.get("missing_curve_policy", "warn_only")).lower()

        for spec in self._signals.values():
            key = (spec.query_cmd, spec.input_name)
            if key not in values_by_cmd_input:
                continue

            val = values_by_cmd_input[key]

            # Check for missing curve sentinel values
            # KRDG? returns 0.00000 -> 0.0
            # CRDG? returns -273.15
            is_missing_curve = False
            if spec.readout == "temperature_K" and abs(val - 0.0) < 0.001:
                is_missing_curve = True
            elif spec.readout == "temperature_C" and abs(val - (-273.15)) < 0.01:
                is_missing_curve = True

            meta: Dict[str, Any] = {
                "device": self.id,
                "input": spec.input_name,
                "channel": spec.input_name,
                "readout": spec.readout,
                "units": spec.units,
            }

            if self._status_enabled:
                status = self._status_cache.get(spec.input_name)
                if status is not None:
                    meta["status"] = status

            if is_missing_curve:
                meta["error"] = "missing_curve"
                if "status" not in meta:
                    meta["status"] = {}
                # Ensure status is a dict (it might be if we just loaded it)
                if isinstance(meta["status"], dict):
                    meta["status"]["missing_curve"] = True

                if missing_policy == "fail":
                    # If policy is fail, we should probably raise visibility or just log error
                    logger.error(
                        f"{self._log_prefix} Signal {spec.signal_id}: Missing curve detected (val={val})."
                    )
                    val = float("nan")
                elif missing_policy == "warn_only":
                    val = float("nan")
                elif missing_policy == "fallback_to_sensor_units":
                    # We can't actually provide sensor units here without another query,
                    # which breaks the read() flow.
                    # We will emit NaN but with a specific note.
                    # Or we could try to read SRDG? on demand, but that might be slow.
                    # For now, treat as NaN with metadata hint.
                    val = float("nan")
                    meta["fallback_suggestion"] = "Use sensor_units readout"

            out[spec.signal_id] = SampleChunk(
                signal_id=spec.signal_id,
                t0=t0,
                dt=None,
                values=np.array([val], dtype=float),
                mode=ReadMode.SINGLE,
                meta=meta,
                rtt_ms=self._latest_rtt_ms(),
            )

        return out

    def _parse_bulk_values(self, resp: str, cmd: str) -> List[float]:
        """Parse bulk response (12 comma-separated values)."""
        parts = [p.strip() for p in resp.strip().split(",") if p.strip()]
        if len(parts) < 12:
            raise ValueError(
                f"Bulk response for '{cmd} 0' expected 12 values, got {len(parts)}: {resp!r}"
            )
        vals: List[float] = []
        for i in range(12):
            try:
                vals.append(float(parts[i]))
            except Exception as e:
                raise ValueError(
                    f"Failed parsing bulk value {i + 1} for '{cmd} 0': {parts[i]!r}"
                ) from e
        return vals

    def _try_individual_read(
        self, cmd: str, input_name: str, out: Dict[Tuple[str, str], float]
    ) -> None:
        """Try to read a single input individually."""
        try:
            resp = self._query_paced(f"{cmd} {input_name}")
            out[(cmd, input_name)] = float(resp.strip())
        except (ValueError, SessionError) as e:
            logger.warning(f"{self._log_prefix} Read failed: {cmd} {input_name}: {e}")

    # =========================================================================
    # Status Polling
    # =========================================================================

    def _maybe_poll_status(self, now_t: float) -> None:
        """Poll input status if interval has elapsed."""
        if (now_t - self._last_status_poll_t) < self._status_period_s:
            return
        self._last_status_poll_t = now_t

        for input_name in sorted(self._used_inputs, key=lambda x: INPUT_INDEX[x]):
            try:
                resp = self._query_paced(f"RDGST? {input_name}")
                bits = int(resp.strip())
                self._status_cache[input_name] = self._decode_rdgst(bits)
            except Exception as e:
                logger.warning(f"{self._log_prefix} RDGST? failed for input {input_name}: {e}")

    def _decode_rdgst(self, bits: int) -> Dict[str, Any]:
        """Decode RDGST bit flags for Model 224."""
        # Model 224 RDGST bits (from manual):
        # Bit 0: Invalid reading
        # Bit 4: Temperature underrange
        # Bit 5: Temperature overrange
        # Bit 6: Sensor units zero
        # Bit 7: Sensor units overrange
        return {
            "bit_weight": bits,
            "invalid_reading": bool(bits & 1),
            "temp_underrange": bool(bits & 16),
            "temp_overrange": bool(bits & 32),
            "sensor_zero": bool(bits & 64),
            "sensor_overrange": bool(bits & 128),
        }

    # =========================================================================
    # Communication Helpers (with pacing)
    # =========================================================================

    def _write_paced(self, cmd: str) -> None:
        """Write command with rate limiting."""
        with self._lock:
            self._enforce_pacing()
            self.session.write(cmd)
            self._pacing.last_command_time = time.time()

    def _query_paced(self, cmd: str) -> str:
        """Query with rate limiting."""
        with self._lock:
            self._enforce_pacing()
            result = self.session.query(cmd)
            self._pacing.last_command_time = time.time()
            return result

    def _enforce_pacing(self) -> None:
        """Enforce minimum inter-command delay."""
        elapsed = time.time() - self._pacing.last_command_time
        remaining = self._pacing.min_inter_command_delay_s - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def _query_curve_name(self, curve_num: int) -> str:
        """Query curve name from instrument using CRVHDR?"""
        if curve_num == 0:
            return "No Curve"
        try:
            # CRVHDR? returns: <name>,<SN>,<format>,<limit>,<coeff>
            resp = self._query_paced(f"CRVHDR? {curve_num}")
            parts = resp.split(",")
            if parts:
                name = parts[0].strip().strip('"')
                if name:
                    return name
        except Exception as e:
            logger.debug(f"{self._log_prefix} Failed to query curve {curve_num} name: {e}")

        # Fallback labels
        if _STANDARD_CURVE_MIN <= curve_num <= _STANDARD_CURVE_MAX:
            return f"Standard Curve {curve_num}"
        elif _USER_CURVE_MIN <= curve_num <= _USER_CURVE_MAX:
            return f"User Curve {curve_num}"
        return f"Curve {curve_num}"

    # =========================================================================
    # Utility Methods
    # =========================================================================

    def refresh_curve_catalog(self, slots: Optional[List[int]] = None) -> Dict[int, Dict[str, Any]]:
        """
        Refresh curve catalog from instrument.

        Args:
            slots: List of curve slots to query. If None, queries user curves (21-59).

        Returns:
            Dict mapping curve number to curve info (name, serial, format, etc.)
        """
        if slots is None:
            slots = list(range(_USER_CURVE_MIN, _USER_CURVE_MAX + 1))

        catalog: Dict[int, Dict[str, Any]] = {}

        for slot in slots:
            try:
                resp = self._query_paced(f"CRVHDR? {slot}")
                parts = [p.strip().strip('"') for p in resp.split(",")]

                if len(parts) >= 5:
                    name = parts[0]
                    serial = parts[1]
                    data_format = int(parts[2]) if parts[2] else 0
                    limit = float(parts[3]) if parts[3] else 0.0
                    coeff = int(parts[4]) if parts[4] else 0

                    if name:  # Only include non-empty curves
                        catalog[slot] = {
                            "name": name,
                            "serial": serial,
                            "format": data_format,
                            "limit": limit,
                            "coefficient": coeff,
                            "display": f"{name} (curve {slot})"
                            + (f" SN:{serial}" if serial else ""),
                        }
            except Exception as e:
                logger.debug(f"{self._log_prefix} Failed to query curve {slot}: {e}")

        return catalog

    def get_input_status(self, input_name: str) -> Dict[str, Any]:
        """Get current status for a specific input."""
        if input_name not in INPUT_ORDER:
            raise ValueError(f"Invalid input: {input_name}")

        try:
            resp = self._query_paced(f"RDGST? {input_name}")
            bits = int(resp.strip())
            return self._decode_rdgst(bits)
        except Exception as e:
            logger.warning(f"{self._log_prefix} Failed to get status for {input_name}: {e}")
            return {"error": str(e)}

    def get_input_type(self, input_name: str) -> Dict[str, Any]:
        """Query current INTYPE settings for an input."""
        if input_name not in INPUT_ORDER:
            raise ValueError(f"Invalid input: {input_name}")

        try:
            # INTYPE? returns: <sensor type>,<autorange>,<range>,<compensation>,<units>
            resp = self._query_paced(f"INTYPE? {input_name}")
            parts = [p.strip() for p in resp.split(",")]

            if len(parts) >= 5:
                sensor_code = int(parts[0])
                units_code = int(parts[4])
                return {
                    "sensor_type": _SENSOR_TYPE_FROM_CODE.get(
                        sensor_code, f"Unknown ({sensor_code})"
                    ),
                    "sensor_type_code": sensor_code,
                    "autorange": bool(int(parts[1])),
                    "range_code": int(parts[2]),
                    "compensation": bool(int(parts[3])),
                    "units_code": units_code,
                    "units": _PREFERRED_UNITS_FROM_CODE.get(units_code, f"Unknown ({units_code})"),
                }
        except Exception as e:
            logger.warning(f"{self._log_prefix} Failed to query INTYPE for {input_name}: {e}")

        return {}

    def get_input_curve(self, input_name: str) -> int:
        """Query the currently assigned curve for an input."""
        if input_name not in INPUT_ORDER:
            raise ValueError(f"Invalid input: {input_name}")

        try:
            resp = self._query_paced(f"INCRV? {input_name}")
            return int(resp.strip())
        except Exception as e:
            logger.warning(f"{self._log_prefix} Failed to query INCRV for {input_name}: {e}")
            return 0
