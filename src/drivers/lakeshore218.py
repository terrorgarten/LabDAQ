from __future__ import annotations

import logging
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

# Mapping from UI strings to Model 218 integer codes (INTYPE command)
_SENSOR_TYPES: Dict[str, int] = {
    "2.5V Diode": 0,
    "7.5V Diode": 1,
    "250 Ohm Plat": 2,
    "500 Ohm Plat": 3,
    "5k Ohm Plat": 4,
    "Cernox": 5,
}
_SENSOR_TYPE_NAMES = list(_SENSOR_TYPES.keys())

# Readout kinds exposed by this driver.
# Each entry: (SCPI query command, engineering units label)
_READOUTS: Dict[str, Tuple[str, str]] = {
    "temperature_K": ("KRDG?", "K"),
    "temperature_C": ("CRDG?", "C"),
    "sensor_units": ("SRDG?", "SENSOR"),
    "linear": ("LRDG?", "LINEAR"),
}

# Curve modes for temperature readouts
_CURVE_MODES = {"existing", "standard", "user"}

# Standard curve names from Model 218 manual
# These are the factory-installed curves
_STANDARD_CURVE_NAMES: Dict[int, str] = {
    1: "DT-470",  # Silicon diode
    2: "DT-500",  # Silicon diode
    3: "CTI",  # Cernox
    4: "DT-670",  # Silicon diode
    6: "PT-100",  # Platinum RTD
    7: "PT-1000",  # Platinum RTD
}

# Map sensor types to compatible standard curves
# "During curve selection only curves appropriate for the sensor type will be displayed"
_CURVES_BY_SENSOR_TYPE: Dict[str, List[int]] = {
    "2.5V Diode": [1, 2, 4],  # DT-470, DT-500, DT-670
    "7.5V Diode": [1, 2, 4],  # DT-470, DT-500, DT-670
    "250 Ohm Plat": [6, 7],  # PT-100, PT-1000
    "500 Ohm Plat": [6, 7],  # PT-100, PT-1000
    "5k Ohm Plat": [6, 7],  # PT-100, PT-1000
    "Cernox": [3],  # CTI (Cernox curves)
}

# Categorize sensor types for UI grouping
_DIODE_SENSOR_TYPES = {"2.5V Diode", "7.5V Diode"}
_PLATINUM_SENSOR_TYPES = {"250 Ohm Plat", "500 Ohm Plat", "5k Ohm Plat"}
_CERNOX_SENSOR_TYPES = {"Cernox"}


# Standard curves (1-9) typically include factory diode and platinum curves
# User curves (21-28) map to inputs 1-8 respectively
def _user_curve_for_input(input_num: int) -> int:
    """Map input number (1-8) to its user curve slot (21-28)."""
    return 20 + input_num


def _input_from_user_curve(curve_num: int) -> int:
    """Map user curve number (21-28) back to input (1-8)."""
    if 21 <= curve_num <= 28:
        return curve_num - 20
    return 0


# Backward compatible mapping: prior driver used "units" selection to choose a query
_UNITS_TO_READOUT: Dict[str, str] = {
    "K": "temperature_K",
    "C": "temperature_C",
    "SENSOR": "sensor_units",
    "LINEAR": "linear",
}

# Updated to use friendly names A1-A4, B5-B8
_INPUT_GROUPS = {
    "A": ["A1", "A2", "A3", "A4"],
    "B": ["B5", "B6", "B7", "B8"],
}

# Driver policy enums
_READ_STRATEGIES = {"auto", "force_bulk", "force_individual"}
_CURVE_POLICIES = {"ignore", "verify", "set"}
_FILTER_POLICIES = {"leave", "force_off", "set"}


@dataclass(frozen=True)
class _SignalSpec:
    signal_id: str
    channel: str  # "1".."8"
    readout: str  # key into _READOUTS
    query_cmd: str  # e.g. "KRDG?"
    units: str  # e.g. "K", "SENSOR"
    rate_hz: float
    curve_mode: Optional[str] = None  # "existing", "standard", or "user"
    curve_number: Optional[int] = None  # Standard curve (1-9) or user curve (21-28)


@register_driver("lakeshore218")
class Lakeshore218Driver(BaseReadDevice):
    """
    Driver for Lake Shore Model 218 Temperature Monitor.

    Key behaviors:
    - Supports multiple *signals* reading the same physical channel with different readouts.
    - Enforces the hardware constraint that inputs 1-4 share a sensor type, and inputs 5-8 share a sensor type.
    - Supports configurable read strategy:
        - force_individual: query each requested channel individually
        - force_bulk: use <CMD>? 0 bulk reads whenever possible
        - auto: bulk reads when >= bulk_threshold channels are requested for a given readout
    - Optional device-side curve handling via INCRV / INCRV? (only relevant if requesting KRDG?/CRDG?).
    - Optional reading status (RDGST?) caching at a configurable cadence.
    """

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)

        if hasattr(session, "resource_name") and "SOCKET" in session.resource_name:
            session.read_termination = "\n"
            session.write_termination = "\n"

        self._signals: Dict[str, _SignalSpec] = {}
        self._raw_signal_options: Dict[str, Dict[str, Any]] = {}
        self._device_opts: Dict[str, Any] = {}

        self._used_channels: Set[str] = set()
        self._group_sensor_type: Dict[str, str] = {}
        self._group_sensor_code: Dict[str, int] = {}

        self._filter_cfg_by_channel: Dict[str, Dict[str, int]] = {}

        self._status_enabled: bool = False
        self._status_period_s: float = 1.0
        self._last_status_poll_t: float = 0.0
        self._status_cache: Dict[str, Dict[str, Any]] = {}

        self._log_prefix = f"[{self.id}]"

    # ----------------------------
    # Detection / capabilities
    # ----------------------------
    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            try:
                resp = session.query("QIDN?")
            except SessionError:
                resp = session.query("*IDN?")
            return "MODEL218" in resp.upper()
        except Exception:
            return False

    @classmethod
    def supports_web_ui(cls) -> bool:
        """Lakeshore 218 usually uses GPIB/Serial, no built-in web UI."""
        return False

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        # Standard curve names from Model 218 manual
        # 1-5 Diode, 6-9 Platinum
        model_218_curves = {
            1: "DT-470",  # Silicon diode
            2: "DT-500",  # Silicon diode
            3: "CTI (Diode)",  # Cernox/Diode? Manual lists CTI in diode group
            4: "DT-670",  # Silicon diode
            5: "DT-500-D",  # Silicon diode (assumed)
            6: "PT-100",  # Platinum RTD
            7: "PT-1000",  # Platinum RTD
            8: "PT-100 (Sub)",  # Platinum RTD
            9: "PT-1000 (Sub)",  # Platinum RTD
        }

        standard_curves_info = {}
        for curve_num in range(1, 10):
            name = model_218_curves.get(curve_num, f"Standard Curve {curve_num}")
            standard_curves_info[curve_num] = {
                "name": name,
                "display": f"{name} (curve {curve_num})",
            }

        # Simplified compatibility map - manual says checking type is key
        # Diode types (0, 1) -> curves 1-5
        # Platinum types (2, 3, 4) -> curves 6-9
        diode_curves = [1, 2, 3, 4, 5]
        platinum_curves = [6, 7, 8, 9]

        curves_by_sensor_map = {}
        for stype in _SENSOR_TYPE_NAMES:
            if "Diode" in stype or "Cernox" in stype:
                curves_by_sensor_map[stype] = diode_curves
            elif "Plat" in stype:
                curves_by_sensor_map[stype] = platinum_curves
            else:
                curves_by_sensor_map[stype] = list(range(1, 10))

        return {
            # Advertise friendly channel names A1-B8
            "channels": [f"A{i}" for i in range(1, 5)] + [f"B{i}" for i in range(5, 9)],
            "sensor_types": _SENSOR_TYPE_NAMES,
            "readouts": list(_READOUTS.keys()),
            "readout_map": {
                "temperature_K": "Temperature (K)",
                "temperature_C": "Temperature (°C)",
                "sensor_units": "Sensor Units",
                "linear": "Linear",
            },
            "standard_curves": standard_curves_info,
            "curves_by_sensor_type": {
                stype: [
                    {
                        "number": num,
                        "name": model_218_curves.get(num, f"Curve {num}"),
                        "display": f"{model_218_curves.get(num, f'Curve {num}')} (curve {num})",
                    }
                    for num in nums
                ]
                for stype, nums in curves_by_sensor_map.items()
            },
            # Sensor Mapping Strategy
            "sensor_map_strategy": "global_groups",
            "sensor_groups": _INPUT_GROUPS,
            "group_sensor_option_map": {"A": "group_a_sensor_type", "B": "group_b_sensor_type"},
            "read_strategies": sorted(_READ_STRATEGIES),
            "curve_policies": sorted(_CURVE_POLICIES),
            "curve_modes": sorted(_CURVE_MODES),
            "filter_policies": sorted(_FILTER_POLICIES),
            "defaults": {
                "group_a_sensor_type": "2.5V Diode",
                "group_b_sensor_type": "2.5V Diode",
                "readout": "sensor_units",
                "read_strategy": "auto",
                "bulk_threshold": 2,
                "curve_policy": "verify",
                "missing_curve_policy": "warn_only",
                "curve_mode": "existing",
                "filter_policy": "leave",
                "status_enabled": False,
                "status_period_s": 1.0,
                "min_inter_command_delay_s": 0.0,
                "filter_on": 0,
                "filter_points": 5,
                "filter_window": 2,
            },
        }

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        # Group A/B Sensor Types
        sensor_options = [ParameterOption(label=k, value=k) for k in _SENSOR_TYPE_NAMES]
        group_a = DriverParameter(
            name="group_a_sensor_type",
            label="Group A Sensor Type (1-4)",
            type="select",
            default="2.5V Diode",
            options=sensor_options,
            description="Sensor type for inputs 1-4.",
        )
        group_b = DriverParameter(
            name="group_b_sensor_type",
            label="Group B Sensor Type (5-8)",
            type="select",
            default="2.5V Diode",
            options=sensor_options,
            description="Sensor type for inputs 5-8.",
        )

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
            description="Optimize reading efficiency.",
        )

        bulk_threshold = DriverParameter(
            name="bulk_threshold",
            label="Bulk Threshold",
            type="int",
            default=2,
            min=2,
            max=8,
            description="Minimum channels to trigger bulk read.",
        )

        curve_policy = DriverParameter(
            name="curve_policy",
            label="Curve Policy",
            type="select",
            options=[
                ParameterOption(label="Ignore", value="ignore"),
                ParameterOption(label="Verify", value="verify"),
                ParameterOption(label="Set", value="set"),
            ],
            default="verify",
            description="How to handle curve configuration.",
        )

        missing_curve_policy = DriverParameter(
            name="missing_curve_policy",
            label="Missing Curve Policy",
            type="select",
            options=[
                ParameterOption(label="Fail", value="fail"),
                ParameterOption(label="Warn Only", value="warn_only"),
                ParameterOption(label="Fallback to Sensor Units", value="fallback_to_sensor_units"),
            ],
            default="warn_only",
        )

        filter_policy = DriverParameter(
            name="filter_policy",
            label="Filter Policy",
            type="select",
            options=[
                ParameterOption(label="Leave Existing", value="leave"),
                ParameterOption(label="Force Off", value="force_off"),
                ParameterOption(label="Set Configured", value="set"),
            ],
            default="leave",
            description="Controls input digital filtering.",
        )

        filter_on = DriverParameter(
            name="filter_on",
            label="Filter Enable (Default)",
            type="bool",
            default=False,
            visible_if={"filter_policy": "set"},
        )
        filter_points = DriverParameter(
            name="filter_points",
            label="Filter Points",
            type="int",
            default=5,
            min=2,
            max=64,
            visible_if={"filter_policy": "set"},
        )
        filter_window = DriverParameter(
            name="filter_window",
            label="Filter Window (%)",
            type="int",
            default=2,
            min=1,
            max=10,
            visible_if={"filter_policy": "set"},
        )

        status_enabled = DriverParameter(
            name="status_enabled", label="Enable Status Polling", type="bool", default=False
        )

        status_period_s = DriverParameter(
            name="status_period_s",
            label="Status Period (s)",
            type="float",
            default=1.0,
            min=0.1,
            visible_if={"status_enabled": True},
        )

        return DeviceGlobalConfigDefinition(
            parameters=[
                group_a,
                group_b,
                read_strategy,
                bulk_threshold,
                curve_policy,
                missing_curve_policy,
                filter_policy,
                filter_on,
                filter_points,
                filter_window,
                status_enabled,
                status_period_s,
            ]
        )

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        # 1. Readout Parameter
        readout_options = []
        friendly_map = {
            "temperature_K": "Temperature (K)",
            "temperature_C": "Temperature (°C)",
            "sensor_units": "Sensor Units",
            "linear": "Linear",
        }
        for key in _READOUTS.keys():
            label = friendly_map.get(key, key)
            readout_options.append(ParameterOption(label=label, value=key))

        readout_param = DriverParameter(
            name="readout",
            label="Readout",
            type="select",
            default="sensor_units",
            options=readout_options,
        )

        # 2. Curve Mode Parameter (only relevant for temperature readouts)
        curve_mode_param = DriverParameter(
            name="curve_mode",
            label="Curve Mode",
            type="select",
            default="existing",
            options=[
                ParameterOption(label="Use Existing (Don't Change)", value="existing"),
                ParameterOption(label="Standard Curve", value="standard"),
                ParameterOption(label="User Curve (This Input)", value="user"),
            ],
            description="How to configure the temperature curve for this input",
        )

        # 3. Standard Curve Selection (only when curve_mode = "standard")
        # Show friendly names with curve numbers in parentheses
        standard_curve_options = []
        for curve_num, name in sorted(_STANDARD_CURVE_NAMES.items()):
            standard_curve_options.append(
                ParameterOption(label=f"{name} (curve {curve_num})", value=curve_num)
            )

        standard_curve_param = DriverParameter(
            name="standard_curve",
            label="Standard Curve",
            type="select",
            default=1,
            options=standard_curve_options,
            description="Factory-installed calibration curve for common sensors",
        )

        # Channels: expose friendly names A1-A4, B5-B8
        channels = [f"A{i}" for i in range(1, 5)] + [f"B{i}" for i in range(5, 9)]

        return DeviceSignalConfigDefinition(
            channels=channels, parameters=[readout_param, curve_mode_param, standard_curve_param]
        )

    @classmethod
    def validate_global_configuration(cls, settings: Dict[str, Any]) -> None:
        if "group_a_sensor_type" in settings:
            if settings["group_a_sensor_type"] not in _SENSOR_TYPES:
                raise ValueError(f"Invalid Group A sensor type: {settings['group_a_sensor_type']}")

        if "group_b_sensor_type" in settings:
            if settings["group_b_sensor_type"] not in _SENSOR_TYPES:
                raise ValueError(f"Invalid Group B sensor type: {settings['group_b_sensor_type']}")

    @classmethod
    def validate_signal_configuration(
        cls, settings: ReadSettings, channel: str | None = None
    ) -> None:
        opts = settings.options

        # Validate Readout
        readout = opts.get("readout")
        # Legacy "units" check omitted for brevity, assuming new config style
        if readout and readout not in _READOUTS:
            if readout in _UNITS_TO_READOUT:
                pass  # Legacy unit code
            else:
                raise ValueError(f"Invalid readout: {readout}")

        # Validate Channel (if provided)
        if channel:
            valid_channels = cls.get_signal_config_definition().channels
            if channel not in valid_channels:
                # Check if it's a raw number 1-8 which maps to A1-B8
                try:
                    n = int(channel)
                    if not (1 <= n <= 8):
                        raise ValueError
                except ValueError:
                    # Check if we can parse it anyway (e.g. legacy A1 format if list changed)
                    pass

    def list_channels(self) -> List[str]:
        # User requested friendly names to reinforce grouping: A1..A4, B5..B8
        channels = []
        for i in range(1, 1 + 4):
            channels.append(f"A{i}")
        for i in range(5, 5 + 4):
            channels.append(f"B{i}")
        return channels

    # ----------------------------
    # Configuration
    # ----------------------------
    def configure_device(self, settings: Dict[str, Any]) -> None:
        """Apply global device settings."""
        super().configure_device(settings)
        # Optionally perform immediate validation or side-effects here
        # For now, we rely on configure_channels to perform the full setup using self.device_settings

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if not channel_settings:
            self._signals = {}
            self._raw_signal_options = {}
            self._device_opts = {}
            self._used_channels = set()
            self._group_sensor_type = {}
            self._group_sensor_code = {}
            self._filter_cfg_by_channel = {}
            self._status_cache = {}
            return

        # Prepare source for global options:
        # 1. self.device_settings (from configure_device)
        # 2. parameters fished from channel settings (legacy support)
        # 3. defaults

        # Helper to get option from device_settings OR channel_settings
        def get_opt(key: str, default: Any) -> Any:
            # Check explicit device settings first
            if (
                hasattr(self, "device_settings")
                and self.device_settings
                and key in self.device_settings
            ):
                return self.device_settings[key]
            # Fallback to legacy behavior: check if defined in any channel
            return self._resolve_consistent_opt(channel_settings, key, default)

        # Device-level options (must be consistent if present multiple times)
        self._device_opts = {
            "read_strategy": get_opt("read_strategy", default="auto"),
            "bulk_threshold": int(get_opt("bulk_threshold", default=2)),
            "curve_policy": get_opt("curve_policy", default="ignore"),
            "filter_policy": get_opt("filter_policy", default="leave"),
            "status_enabled": bool(get_opt("status_enabled", default=False)),
            "status_period_s": float(get_opt("status_period_s", default=1.0)),
            "group_a_sensor_type": get_opt("group_a_sensor_type", default=None),
            "group_b_sensor_type": get_opt("group_b_sensor_type", default=None),
            # filter defaults for filter_policy=set
            "filter_on": int(get_opt("filter_on", default=0)),
            "filter_points": int(get_opt("filter_points", default=2)),
            "filter_window": int(get_opt("filter_window", default=1)),
        }

        read_strategy = str(self._device_opts["read_strategy"]).lower()
        if read_strategy not in _READ_STRATEGIES:
            raise ValueError(
                f"Invalid read_strategy '{read_strategy}'. Must be one of {sorted(_READ_STRATEGIES)}"
            )

        bulk_threshold = int(self._device_opts["bulk_threshold"])
        if bulk_threshold < 1:
            raise ValueError("bulk_threshold must be >= 1")

        curve_policy = str(self._device_opts["curve_policy"]).lower()
        if curve_policy not in _CURVE_POLICIES:
            raise ValueError(
                f"Invalid curve_policy '{curve_policy}'. Must be one of {sorted(_CURVE_POLICIES)}"
            )

        filter_policy = str(self._device_opts["filter_policy"]).lower()
        if filter_policy not in _FILTER_POLICIES:
            raise ValueError(
                f"Invalid filter_policy '{filter_policy}'. Must be one of {sorted(_FILTER_POLICIES)}"
            )

        self._status_enabled = bool(self._device_opts["status_enabled"])
        self._status_period_s = max(
            0.1, float(self._device_opts["status_period_s"])
        )  # avoid too-fast spam

        # Build per-signal specs
        signals: Dict[str, _SignalSpec] = {}
        raw_opts: Dict[str, Dict[str, Any]] = {}
        used_channels: Set[str] = set()

        # Track curve numbers per physical channel for conflict checking
        curve_by_channel: Dict[str, Optional[int]] = {}

        for signal_id, settings in channel_settings.items():
            opts = dict(settings.options or {})
            raw_opts[signal_id] = opts

            ch = self._resolve_channel(signal_id, opts)
            try:
                ch_int = int(ch)
                valid = 1 <= ch_int <= 8
            except ValueError:
                valid = False

            if not valid:
                raise ValueError(f"Invalid channel '{ch}' for signal '{signal_id}'. Must be 1-8.")

            readout = self._resolve_readout(opts)
            if readout not in _READOUTS:
                raise ValueError(
                    f"Invalid readout '{readout}' for signal '{signal_id}'. Must be one of {list(_READOUTS.keys())}."
                )

            query_cmd, units = _READOUTS[readout]

            # Handle curve configuration for temperature readouts
            curve_mode = opts.get("curve_mode", "existing")
            curve_number = None

            if readout in {"temperature_K", "temperature_C"}:
                # Temperature readout requires curve handling
                if curve_mode not in _CURVE_MODES:
                    raise ValueError(
                        f"Invalid curve_mode '{curve_mode}' for signal '{signal_id}'. Must be one of {sorted(_CURVE_MODES)}."
                    )

                if curve_mode == "standard":
                    # Use standard curve 1-9
                    curve_number = opts.get(
                        "standard_curve", opts.get("curve_number", opts.get("curve"))
                    )
                    if curve_number is None:
                        raise ValueError(
                            f"Signal '{signal_id}' uses curve_mode='standard' but no standard_curve specified."
                        )
                    curve_number = int(curve_number)
                    if not (1 <= curve_number <= 9):
                        raise ValueError(
                            f"Invalid standard_curve {curve_number} for signal '{signal_id}'. Must be 1-9."
                        )
                elif curve_mode == "user":
                    # Use user curve for this specific input (21-28)
                    curve_number = _user_curve_for_input(int(ch))
                # else: curve_mode == "existing" - don't set curve_number, driver won't touch INCRV

                # Check for conflicts if multiple signals use same channel
                if curve_number is not None:
                    prior = curve_by_channel.get(ch)
                    if prior is not None and prior != curve_number:
                        raise ValueError(
                            f"Conflicting curve_number for physical channel {ch}: {prior} vs {curve_number}. "
                            "If multiple signals share a channel, their curve settings must match."
                        )
                    curve_by_channel[ch] = curve_number
            else:
                # Non-temperature readout - curve settings are not used
                if curve_mode != "existing":
                    logger.warning(
                        f"{self._log_prefix} Signal '{signal_id}' uses readout '{readout}' (not temperature) "
                        f"but has curve_mode='{curve_mode}'. Curve settings are ignored for non-temperature readouts."
                    )

            # Legacy: per-signal sensor_type is no longer used (it's device-level per group)
            # If present, just log a warning for backward compatibility
            sensor_type = opts.get("sensor_type")
            if sensor_type is not None:
                logger.warning(
                    f"{self._log_prefix} Signal '{signal_id}' has sensor_type='{sensor_type}' in options. "
                    f"This is ignored - sensor type is now configured at device level per group (Group A: 1-4, Group B: 5-8)."
                )

            signals[signal_id] = _SignalSpec(
                signal_id=signal_id,
                channel=ch,
                readout=readout,
                query_cmd=query_cmd,
                units=units,
                rate_hz=float(settings.rate_hz),
                curve_mode=curve_mode if readout in {"temperature_K", "temperature_C"} else None,
                curve_number=curve_number,
            )
            used_channels.add(ch)

        # Resolve group sensor types from device-level configuration (required)
        group_a = self._device_opts.get("group_a_sensor_type") or "2.5V Diode"
        group_b = self._device_opts.get("group_b_sensor_type") or "2.5V Diode"

        # Validate sensor types
        if group_a not in _SENSOR_TYPES:
            raise ValueError(
                f"Invalid group_a_sensor_type '{group_a}'. Must be one of {_SENSOR_TYPE_NAMES}"
            )
        if group_b not in _SENSOR_TYPES:
            raise ValueError(
                f"Invalid group_b_sensor_type '{group_b}'. Must be one of {_SENSOR_TYPE_NAMES}"
            )

        self._group_sensor_type = {"A": group_a, "B": group_b}
        self._group_sensor_code = {"A": _SENSOR_TYPES[group_a], "B": _SENSOR_TYPES[group_b]}

        logger.info(
            f"{self._log_prefix} Sensor types: Group A (1-4) = {group_a}, Group B (5-8) = {group_b}"
        )

        # Compute filter configs per channel (used only when filter_policy=set)
        self._filter_cfg_by_channel = self._compute_filter_cfg_by_channel(signals, raw_opts)

        # Store final state
        self._signals = signals
        self._raw_signal_options = raw_opts
        self._used_channels = used_channels

        # Reset caches on reconfig
        self._status_cache = {}
        self._last_status_poll_t = 0.0

    # ----------------------------
    # Acquisition lifecycle
    # ----------------------------
    def start_acquisition(self) -> None:
        if not self._signals:
            return

        logger.info(f"{self._log_prefix} Starting acquisition...")

        # STEP 1: Configure INTYPE for each group (sensor type)
        # This MUST be done first as it affects curve compatibility
        # "inputs are grouped in two sets of four" - manual
        logger.info(f"{self._log_prefix} Step 1: Configuring sensor types (INTYPE)...")
        for group_name in ("A", "B"):
            sensor_type = self._group_sensor_type[group_name]
            code = self._group_sensor_code[group_name]
            channels = "1-4" if group_name == "A" else "5-8"
            logger.info(
                f"{self._log_prefix}   Group {group_name} (Ch {channels}): {sensor_type} (code {code})"
            )
            self._write(f"INTYPE {group_name}, {code}")

        # STEP 2: Enable only needed channels; disable others to increase effective update rate
        logger.info(f"{self._log_prefix} Step 2: Enabling active channels...")
        enabled_channels = []
        for i in range(1, 9):
            ch = str(i)
            enabled = ch in self._used_channels
            self._write(f"INPUT {ch}, {1 if enabled else 0}")
            if enabled:
                enabled_channels.append(ch)
        logger.info(f"{self._log_prefix}   Active channels: {', '.join(enabled_channels)}")

        # STEP 3: Optional filter policy
        filter_policy = str(self._device_opts.get("filter_policy", "leave")).lower()
        if filter_policy != "leave":
            logger.info(f"{self._log_prefix} Step 3: Applying filter policy '{filter_policy}'...")
        if filter_policy == "force_off":
            for ch in sorted(self._used_channels, key=int):
                # FILTER <input>, <off/on>, <points>, <window>
                # Off still requires valid points/window.
                self._write(f"FILTER {ch}, 0, 2, 1")
        elif filter_policy == "set":
            for ch in sorted(self._used_channels, key=int):
                cfg = self._filter_cfg_by_channel.get(ch, {"on": 0, "points": 2, "window": 1})
                self._write(f"FILTER {ch}, {cfg['on']}, {cfg['points']}, {cfg['window']}")

        # STEP 4: Configure curves for temperature readouts (INCRV)
        # This MUST be done AFTER INTYPE since "sensor type must be selected before curves"
        curve_policy = str(self._device_opts.get("curve_policy", "verify")).lower()
        channels_requiring_curve = self._channels_using_device_temperature()

        if channels_requiring_curve:
            logger.info(
                f"{self._log_prefix} Step 4: Configuring temperature curves (INCRV), policy='{curve_policy}'..."
            )

            if curve_policy in {"set", "verify"}:
                curve_map = self._curve_map_for_channels(channels_requiring_curve)

                if curve_policy == "set":
                    for ch in sorted(channels_requiring_curve, key=int):
                        curve = curve_map.get(ch)
                        if curve is None:
                            # Check if any signal on this channel is using "existing" mode
                            is_existing_mode = any(
                                s.channel == ch and s.curve_mode == "existing"
                                for s in self._signals.values()
                            )
                            if is_existing_mode:
                                logger.info(
                                    f"{self._log_prefix}   Input {ch}: curve_mode='existing', leaving INCRV unchanged."
                                )
                            else:
                                raise ValueError(
                                    f"Input {ch} requires temperature readout but no curve configured. "
                                    f"Set curve_mode='standard' or 'user' in signal options, or use curve_policy='verify' to check only."
                                )
                            continue

                        # Query the curve name for better logging
                        curve_name = self._query_curve_name(curve)
                        logger.info(
                            f"{self._log_prefix}   Setting Input {ch} → {curve_name} (curve {curve})"
                        )
                        self._write(f"INCRV {ch}, {curve}")

                else:  # verify
                    for ch in sorted(channels_requiring_curve, key=int):
                        expected = curve_map.get(ch)
                        if expected is None:
                            # Verify that instrument has SOME curve set
                            try:
                                resp = self._query(f"INCRV? {ch}")
                                actual = int(resp.strip())
                                if actual == 0:
                                    raise ValueError(
                                        f"Input {ch} needs temperature readout but instrument curve is 0 (no curve). "
                                        f"Configure a curve: set curve_mode='standard' or 'user' in signal options."
                                    )
                                curve_name = self._query_curve_name(actual)
                                logger.info(
                                    f"{self._log_prefix}   Input {ch}: using existing curve → {curve_name} (curve {actual})"
                                )
                            except ValueError:
                                raise
                            except Exception as e:
                                logger.warning(
                                    f"{self._log_prefix} Failed to verify INCRV? for input {ch}: {e}"
                                )
                        else:
                            # Verify the curve matches what we expect
                            try:
                                resp = self._query(f"INCRV? {ch}")
                                actual = int(resp.strip())
                                if actual != expected:
                                    expected_name = self._query_curve_name(expected)
                                    actual_name = self._query_curve_name(actual)
                                    raise ValueError(
                                        f"Input {ch} curve mismatch: configuration expects {expected_name} (curve {expected}), "
                                        f"but instrument has {actual_name} (curve {actual}). Set curve_policy='set' to automatically configure curves."
                                    )
                                curve_name = self._query_curve_name(actual)
                                logger.info(
                                    f"{self._log_prefix}   Input {ch}: verified curve → {curve_name} (curve {actual})"
                                )
                            except ValueError:
                                raise
                            except Exception as e:
                                logger.warning(
                                    f"{self._log_prefix} Failed to verify INCRV? for input {ch}: {e}"
                                )
            elif curve_policy == "ignore":
                logger.info(
                    f"{self._log_prefix}   Curve policy is 'ignore', skipping curve configuration."
                )

        logger.info(f"{self._log_prefix} Acquisition started successfully.")

        # Small settle delay for serial/GPIB stability under load
        time.sleep(0.1)

    def stop_acquisition(self) -> None:
        pass

    # ----------------------------
    # Reading
    # ----------------------------
    def read(self) -> Dict[str, SampleChunk]:
        if not self._signals:
            return {}

        t0 = time.time()

        # Refresh status cache if enabled and interval elapsed
        if self._status_enabled:
            self._maybe_poll_status(t0)

        # Build query batches: cmd -> set(channels)
        cmd_to_channels: Dict[str, Set[str]] = {}
        for spec in self._signals.values():
            cmd_to_channels.setdefault(spec.query_cmd, set()).add(spec.channel)

        # Execute queries with chosen strategy
        read_strategy = str(self._device_opts.get("read_strategy", "auto")).lower()
        bulk_threshold = int(self._device_opts.get("bulk_threshold", 2))

        values_by_cmd_channel: Dict[Tuple[str, str], float] = {}

        for cmd, channels in cmd_to_channels.items():
            use_bulk = False
            if read_strategy == "force_bulk":
                use_bulk = True
            elif read_strategy == "force_individual":
                use_bulk = False
            else:  # auto
                use_bulk = len(channels) >= bulk_threshold

            if use_bulk:
                try:
                    resp = self._query(f"{cmd} 0")
                    all_vals = self._parse_bulk_values(resp, cmd=cmd)
                    for ch in channels:
                        values_by_cmd_channel[(cmd, ch)] = all_vals[int(ch) - 1]
                except Exception as e:
                    logger.warning(f"{self._log_prefix} Bulk read failed for {cmd}: {e}")
                    # Fall back to individual reads this cycle.
                    for ch in channels:
                        self._try_individual_read(cmd, ch, values_by_cmd_channel)
            else:
                for ch in channels:
                    self._try_individual_read(cmd, ch, values_by_cmd_channel)

        # Fan-out results to configured signals
        out: Dict[str, SampleChunk] = {}
        for spec in self._signals.values():
            key = (spec.query_cmd, spec.channel)
            if key not in values_by_cmd_channel:
                continue

            val = values_by_cmd_channel[key]

            meta: Dict[str, Any] = {
                "device": self.id,
                "channel": spec.channel,
                "readout": spec.readout,
                "units": spec.units,
            }
            if self._status_enabled:
                st = self._status_cache.get(spec.channel)
                if st is not None:
                    meta["status"] = st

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

    # ----------------------------
    # Helpers
    # ----------------------------
    def _resolve_consistent_opt(
        self, channel_settings: Dict[str, ReadSettings], key: str, default: Any
    ) -> Any:
        seen = []
        for settings in channel_settings.values():
            opts = settings.options or {}
            # Check device options carried in each signal
            # Also check if option is in root (depends on how config loader works, usually overrides in options)
            if key in opts and opts[key] is not None:
                seen.append(opts[key])

        if not seen:
            return default

        first = seen[0]
        for v in seen[1:]:
            if v != first:
                # We relax consistency check for now because different signals might not have set it,
                # but if they set it differently it's an error.
                # However, the UI sets device options on the device, not the signal.
                # To support device-level config passed via side-channels or global store, we need to know where they come from.
                # In this architecture, all settings usually flow through configure_channels(settings).
                # NOTE: The UI I implemented puts 'options' in the device config, but the Orchestrator/InstrumentSession
                # usually calls configure_channels with per-channel settings.
                # Does the system propagate device-level options to here?
                # Usually yes, via a separate call or merged into channel options.
                # Let's assume consistent options are required if present.
                raise ValueError(f"Device-level option '{key}' must be consistent. Saw: {seen}")
        return first

    def _resolve_channel(self, signal_id: str, opts: Dict[str, Any]) -> str:
        # Resolve candidate string
        candidate = None
        for k in ("channel", "input", "ch"):
            if k in opts and opts[k] is not None:
                candidate = str(opts[k])
                break

        if candidate is None:
            # If signal_id looks like a channel (A1..B8 or 1..8), use it
            candidate = signal_id

        s = candidate.strip().upper()

        # Strip generic prefixes if any (though typically just A/B)
        # Filter for digits to handle "A1", "B5", "1", "Channel 1", etc.
        digits = "".join(filter(str.isdigit, s))

        if digits:
            try:
                val = int(digits)
                if 1 <= val <= 8:
                    return str(val)
            except ValueError:
                pass

        raise ValueError(
            f"Cannot resolve physical input for signal '{signal_id}' (candidate '{candidate}'). Provide options['channel'] (1-8) or A1-A4, B5-B8."
        )

    def _resolve_readout(self, opts: Dict[str, Any]) -> str:
        if "readout" in opts and opts["readout"] is not None:
            return str(opts["readout"])
        # Back-compat: units selector.
        units = opts.get("units")
        if units is not None:
            # Check if using friendly key from capabilities
            if units in _READOUTS:
                return units
            # Check if using short code (K, C)
            u = str(units).upper()
            if u in _UNITS_TO_READOUT:
                return _UNITS_TO_READOUT[u]
        return "sensor_units"

    def _infer_single(self, s: Set[str]) -> Optional[str]:
        if len(s) == 1:
            return next(iter(s))
        if len(s) > 1:
            raise ValueError(
                f"Hardware constraint violated: multiple sensor types in one group: {s}"
            )
        return None

    def _validate_curve_number(self, curve_number: Any, signal_id: str) -> int:
        try:
            curve = int(curve_number)
        except Exception as e:
            raise ValueError(
                f"Invalid curve_number for signal '{signal_id}': {curve_number}"
            ) from e
        if not (curve == 0 or 1 <= curve <= 9 or 21 <= curve <= 28):
            raise ValueError(
                f"Invalid curve_number {curve} for signal '{signal_id}'. Valid: 0, 1-9, 21-28."
            )
        return curve

    def _parse_bulk_values(self, resp: str, cmd: str) -> List[float]:
        parts = [p.strip() for p in resp.strip().split(",") if p.strip() != ""]
        if len(parts) < 8:
            raise ValueError(
                f"Bulk response for '{cmd} 0' expected 8 values, got {len(parts)}: {resp!r}"
            )
        vals: List[float] = []
        for i in range(8):
            try:
                vals.append(float(parts[i]))
            except Exception as e:
                raise ValueError(
                    f"Failed parsing bulk value {i + 1} for '{cmd} 0': {parts[i]!r}"
                ) from e
        return vals

    def _try_individual_read(self, cmd: str, ch: str, out: Dict[Tuple[str, str], float]) -> None:
        try:
            resp = self._query(f"{cmd} {ch}")
            out[(cmd, ch)] = float(resp.strip())
        except (ValueError, SessionError) as e:
            logger.warning(f"{self._log_prefix} Read failed: {cmd} {ch}: {e}")

    def _maybe_poll_status(self, now_t: float) -> None:
        if (now_t - self._last_status_poll_t) < self._status_period_s:
            return
        self._last_status_poll_t = now_t

        for ch in sorted(self._used_channels, key=int):
            try:
                resp = self._query(f"RDGST? {ch}")
                bits = int(resp.strip())
                self._status_cache[ch] = self._decode_rdgst(bits)
            except Exception as e:
                logger.warning(f"{self._log_prefix} RDGST? failed for input {ch}: {e}")

    def _decode_rdgst(self, bits: int) -> Dict[str, Any]:
        return {
            "bit_weight": bits,
            "low_alarm": bool(bits & 1),
            "high_alarm": bool(bits & 2),
            "temp_over_or_under_range": bool(bits & 4),
            "sensor_over_or_under_range": bool(bits & 8),
            "temp_under_range": bool(bits & 16),
            "temp_over_range": bool(bits & 32),
            "units_under_range": bool(bits & 64),
            "units_over_range": bool(bits & 128),
        }

    def _channels_using_device_temperature(self) -> Set[str]:
        chans: Set[str] = set()
        for s in self._signals.values():
            if s.readout in {"temperature_K", "temperature_C"}:
                chans.add(s.channel)
        return chans

    def _curve_map_for_channels(self, channels: Set[str]) -> Dict[str, int]:
        """Get curve numbers for channels that have explicit curve configuration."""
        curve_map: Dict[str, int] = {}
        for s in self._signals.values():
            if s.channel in channels and s.curve_number is not None:
                curve_map[s.channel] = s.curve_number
        return curve_map

    def _compute_filter_cfg_by_channel(
        self, signals: Dict[str, _SignalSpec], raw_opts: Dict[str, Dict[str, Any]]
    ) -> Dict[str, Dict[str, int]]:
        default_on = int(self._device_opts.get("filter_on", 0))
        default_points = int(self._device_opts.get("filter_points", 2))
        default_window = int(self._device_opts.get("filter_window", 1))

        cfg_by_ch: Dict[str, Dict[str, int]] = {}
        signals_by_ch: Dict[str, List[str]] = {}
        for sid, spec in signals.items():
            signals_by_ch.setdefault(spec.channel, []).append(sid)

        for ch, sids in signals_by_ch.items():
            on_vals: List[int] = []
            points_vals: List[int] = []
            window_vals: List[int] = []

            for sid in sids:
                o = raw_opts.get(sid, {})
                fcfg = o.get("filter")
                if isinstance(fcfg, dict):
                    if "on" in fcfg and fcfg["on"] is not None:
                        on_vals.append(int(fcfg["on"]))
                    if "points" in fcfg and fcfg["points"] is not None:
                        points_vals.append(int(fcfg["points"]))
                    if "window" in fcfg and fcfg["window"] is not None:
                        window_vals.append(int(fcfg["window"]))

                if "filter_on" in o and o["filter_on"] is not None:
                    on_vals.append(int(o["filter_on"]))
                if "filter_points" in o and o["filter_points"] is not None:
                    points_vals.append(int(o["filter_points"]))
                if "filter_window" in o and o["filter_window"] is not None:
                    window_vals.append(int(o["filter_window"]))

            on = self._require_consistent_or_default(
                on_vals, default_on, f"filter_on for channel {ch}"
            )
            points = self._require_consistent_or_default(
                points_vals, default_points, f"filter_points for channel {ch}"
            )
            window = self._require_consistent_or_default(
                window_vals, default_window, f"filter_window for channel {ch}"
            )

            if on not in (0, 1):
                raise ValueError(f"Invalid filter_on={on} for channel {ch}. Must be 0 or 1.")
            if not (2 <= points <= 64):
                raise ValueError(f"Invalid filter_points={points} for channel {ch}. Must be 2-64.")
            if not (1 <= window <= 10):
                raise ValueError(f"Invalid filter_window={window} for channel {ch}. Must be 1-10.")

            cfg_by_ch[ch] = {"on": on, "points": points, "window": window}

        return cfg_by_ch

    def _require_consistent_or_default(self, values: List[int], default: int, label: str) -> int:
        if not values:
            return default
        first = values[0]
        for v in values[1:]:
            if v != first:
                raise ValueError(f"Inconsistent {label}: {values}")
        return first

    def _write(self, cmd: str) -> None:
        self.session.write(cmd)

    def _query(self, cmd: str) -> str:
        return self.session.query(cmd)

    def _query_curve_name(self, curve_num: int) -> str:
        """Query the curve name from the instrument using CRVHDR?"""
        try:
            # CRVHDR? returns: <name>,<SN>,<format>,<limit>,<coeff>
            # We only need the first field (name)
            resp = self._query(f"CRVHDR? {curve_num}")
            parts = resp.split(",")
            if parts:
                name = parts[0].strip().strip('"')
                if name:
                    return name
        except Exception as e:
            logger.debug(f"{self._log_prefix} Failed to query curve {curve_num} name: {e}")

        # Fallback to known standard curve names or generic label
        if curve_num in _STANDARD_CURVE_NAMES:
            return _STANDARD_CURVE_NAMES[curve_num]
        elif 21 <= curve_num <= 28:
            input_num = _input_from_user_curve(curve_num)
            return f"User Curve (Input {input_num})"
        else:
            return f"Curve {curve_num}"
