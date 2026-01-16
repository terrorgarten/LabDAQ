from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk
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

# Backward compatible mapping: prior driver used "units" selection to choose a query
_UNITS_TO_READOUT: Dict[str, str] = {
    "K": "temperature_K",
    "C": "temperature_C",
    "SENSOR": "sensor_units",
    "LINEAR": "linear",
}

_INPUT_GROUPS = {
    "A": ["1", "2", "3", "4"],
    "B": ["5", "6", "7", "8"],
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
    curve_number: Optional[int] = None  # relevant only to device-side temperature conversion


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

        self._signals: Dict[str, _SignalSpec] = {}
        self._raw_signal_options: Dict[str, Dict[str, Any]] = {}
        self._device_opts: Dict[str, Any] = {}

        self._used_channels: Set[str] = set()
        self._group_sensor_type: Dict[str, str] = {}  # {"A": "...", "B": "..."}
        self._group_sensor_code: Dict[str, int] = {}  # {"A": 0..5, "B": 0..5}

        # Filter config computed at configure time (used when filter_policy=set)
        self._filter_cfg_by_channel: Dict[str, Dict[str, int]] = {}

        # Status polling cache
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
    def get_capabilities(cls) -> Dict[str, Any]:
        return {
            "channels": [f"A{i}" for i in range(1, 5)] + [f"B{i}" for i in range(5, 9)],
            "sensor_types": _SENSOR_TYPE_NAMES,

            "readouts": list(_READOUTS.keys()),
            # Map 'readouts' to 'units' for UI compatibility
            "units": list(_READOUTS.keys()),

            # Add friendly display names for readouts
            "readout_map": {
                "temperature_K": "Temperature (K)",
                "temperature_C": "Temperature (°C)",
                "sensor_units": "Sensor Units",
                "linear": "Linear"
            },

            "read_strategies": sorted(_READ_STRATEGIES),
            "curve_policies": sorted(_CURVE_POLICIES),
            "filter_policies": sorted(_FILTER_POLICIES),

            "defaults": {
                "group_a_sensor_type": "2.5V Diode",
                "group_b_sensor_type": "2.5V Diode",
                "readout": "sensor_units",
                "read_strategy": "auto",
                "bulk_threshold": 2,
                "curve_policy": "ignore",
                "filter_policy": "leave",
                "status_enabled": False,
                "status_period_s": 1.0,
                # if filter_policy == "set"
                "filter_on": 0,
                "filter_points": 2,
                "filter_window": 1,
            },

            "device_schema": {
                "type": "object",
                "properties": {
                    "group_a_sensor_type": {
                        "type": "string",
                        "title": "Group A Type (Ch 1-4)",
                        "enum": _SENSOR_TYPE_NAMES,
                        "default": "2.5V Diode",
                        "description": "Select the sensor type for inputs 1–4. All channels in Group A must use the same type (hardware constraint)."
                    },
                    "group_b_sensor_type": {
                        "type": "string",
                        "title": "Group B Type (Ch 5-8)",
                        "enum": _SENSOR_TYPE_NAMES,
                        "default": "2.5V Diode",
                        "description": "Select the sensor type for inputs 5–8. All channels in Group B must use the same type (hardware constraint)."
                    },
                    "read_strategy": {
                        "type": "string",
                        "title": "Read Strategy",
                        "enum": ["auto", "force_bulk", "force_individual"],
                        "default": "auto",
                        "description": "Controls how readings are fetched: Auto chooses bulk reads when beneficial; Bulk reads all 8 inputs at once; Individual queries each channel separately."
                    },
                    "curve_policy": {
                        "type": "string",
                        "title": "Curve Policy",
                        "enum": ["ignore", "verify", "set"],
                        "default": "ignore",
                        "description": "Controls device curve handling for temperature readouts (KRDG/CRDG): Ignore leaves curves unchanged; Verify warns on mismatch; Set writes configured curve numbers at start."
                    },
                    "filter_policy": {
                         "type": "string",
                         "title": "Filter Policy",
                         "enum": ["leave", "force_off", "set"],
                         "default": "leave",
                         "description": "Controls input digital filtering: Leave keeps instrument settings; Force Off disables filtering; Set applies configured filter parameters for active channels."
                    },
                    "status_enabled": {
                        "type": "boolean",
                        "title": "Enable Status Polling",
                        "default": False,
                        "description": "When enabled, periodically queries input status (RDGST) and attaches flags (range/alarms) to each sample’s metadata."
                    }
                }
            }
        }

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

        # Device-level options (must be consistent if present multiple times)
        self._device_opts = {
            "read_strategy": self._resolve_consistent_opt(channel_settings, "read_strategy", default="auto"),
            "bulk_threshold": int(self._resolve_consistent_opt(channel_settings, "bulk_threshold", default=2)),
            "curve_policy": self._resolve_consistent_opt(channel_settings, "curve_policy", default="ignore"),
            "filter_policy": self._resolve_consistent_opt(channel_settings, "filter_policy", default="leave"),
            "status_enabled": bool(self._resolve_consistent_opt(channel_settings, "status_enabled", default=False)),
            "status_period_s": float(self._resolve_consistent_opt(channel_settings, "status_period_s", default=1.0)),

            # Map schema keys (group_a_sensor, group_b_sensor) if present, else fallback
            "group_a_sensor_type": self._resolve_consistent_opt(channel_settings, "group_a_sensor_type", default=None),
            "group_b_sensor_type": self._resolve_consistent_opt(channel_settings, "group_b_sensor_type", default=None),

            # filter defaults for filter_policy=set
            "filter_on": int(self._resolve_consistent_opt(channel_settings, "filter_on", default=0)),
            "filter_points": int(self._resolve_consistent_opt(channel_settings, "filter_points", default=2)),
            "filter_window": int(self._resolve_consistent_opt(channel_settings, "filter_window", default=1)),
        }

        read_strategy = str(self._device_opts["read_strategy"]).lower()
        if read_strategy not in _READ_STRATEGIES:
            raise ValueError(f"Invalid read_strategy '{read_strategy}'. Must be one of {sorted(_READ_STRATEGIES)}")

        bulk_threshold = int(self._device_opts["bulk_threshold"])
        if bulk_threshold < 1:
            raise ValueError("bulk_threshold must be >= 1")

        curve_policy = str(self._device_opts["curve_policy"]).lower()
        if curve_policy not in _CURVE_POLICIES:
            raise ValueError(f"Invalid curve_policy '{curve_policy}'. Must be one of {sorted(_CURVE_POLICIES)}")

        filter_policy = str(self._device_opts["filter_policy"]).lower()
        if filter_policy not in _FILTER_POLICIES:
            raise ValueError(f"Invalid filter_policy '{filter_policy}'. Must be one of {sorted(_FILTER_POLICIES)}")

        self._status_enabled = bool(self._device_opts["status_enabled"])
        self._status_period_s = max(0.1, float(self._device_opts["status_period_s"]))  # avoid too-fast spam

        # Build per-signal specs
        signals: Dict[str, _SignalSpec] = {}
        raw_opts: Dict[str, Dict[str, Any]] = {}
        used_channels: Set[str] = set()

        # Track per-group sensor type declarations from per-signal options (for validation/inference)
        per_group_types: Dict[str, Set[str]] = {"A": set(), "B": set()}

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

            curve_number = opts.get("curve_number", opts.get("curve"))
            if curve_number is not None:
                curve_number = self._validate_curve_number(curve_number, signal_id=signal_id)
                prior = curve_by_channel.get(ch)
                if prior is not None and prior != curve_number:
                    raise ValueError(
                        f"Conflicting curve_number for physical channel {ch}: {prior} vs {curve_number}. "
                        "If multiple signals share a channel, their curve_number must match."
                    )
                curve_by_channel[ch] = curve_number

            # Per-signal sensor type (optional); used to validate group consistency if provided
            sensor_type = opts.get("sensor_type")
            if sensor_type is not None:
                if sensor_type not in _SENSOR_TYPES:
                    raise ValueError(
                        f"Invalid sensor_type '{sensor_type}' for signal '{signal_id}'. Must be one of {_SENSOR_TYPE_NAMES}."
                    )
                group = "A" if int(ch) <= 4 else "B"
                per_group_types[group].add(sensor_type)

            signals[signal_id] = _SignalSpec(
                signal_id=signal_id,
                channel=ch,
                readout=readout,
                query_cmd=query_cmd,
                units=units,
                rate_hz=float(settings.rate_hz),
                curve_number=curve_by_channel.get(ch),
            )
            used_channels.add(ch)

        # Resolve group sensor types: explicit device-level overrides win, else infer from per-signal sensor_type, else default.
        group_a = self._device_opts.get("group_a_sensor_type") or self._infer_single(per_group_types["A"]) or "2.5V Diode"
        group_b = self._device_opts.get("group_b_sensor_type") or self._infer_single(per_group_types["B"]) or "2.5V Diode"

        # Validate that if per-signal types were provided, they do not contradict explicit group settings.
        if per_group_types["A"] and group_a not in per_group_types["A"]:
            raise ValueError(f"Group A sensor_type mismatch: group_a_sensor_type={group_a} but signals used {per_group_types['A']}")
        if per_group_types["B"] and group_b not in per_group_types["B"]:
            raise ValueError(f"Group B sensor_type mismatch: group_b_sensor_type={group_b} but signals used {per_group_types['B']}")

        self._group_sensor_type = {"A": group_a, "B": group_b}
        self._group_sensor_code = {"A": _SENSOR_TYPES[group_a], "B": _SENSOR_TYPES[group_b]}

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

        # Configure input type per group (hardware constraint: each group must match)
        for group_name in ("A", "B"):
            code = self._group_sensor_code[group_name]
            self._write(f"INTYPE {group_name}, {code}")

        # Enable only needed channels; disable others to increase effective update rate
        for i in range(1, 9):
            ch = str(i)
            self._write(f"INPUT {ch}, {1 if ch in self._used_channels else 0}")

        # Optional: filter policy
        filter_policy = str(self._device_opts.get("filter_policy", "leave")).lower()
        if filter_policy == "force_off":
            for ch in sorted(self._used_channels, key=int):
                # FILTER <input>, <off/on>, <points>, <window>
                # Off still requires valid points/window.
                self._write(f"FILTER {ch}, 0, 2, 1")
        elif filter_policy == "set":
            for ch in sorted(self._used_channels, key=int):
                cfg = self._filter_cfg_by_channel.get(ch, {"on": 0, "points": 2, "window": 1})
                self._write(f"FILTER {ch}, {cfg['on']}, {cfg['points']}, {cfg['window']}")

        # Optional: curve policy for device temperature conversion (KRDG?/CRDG?)
        curve_policy = str(self._device_opts.get("curve_policy", "ignore")).lower()
        if curve_policy in {"set", "verify"}:
            channels_requiring_curve = self._channels_using_device_temperature()
            curve_map = self._curve_map_for_channels(channels_requiring_curve)

            if curve_policy == "set":
                for ch in sorted(channels_requiring_curve, key=int):
                    curve = curve_map.get(ch)
                    if curve is None:
                        logger.warning(
                            f"{self._log_prefix} curve_policy=set but no curve_number configured for input {ch}. Leaving unchanged."
                        )
                        continue
                    self._write(f"INCRV {ch}, {curve}")
            else:  # verify
                for ch in sorted(channels_requiring_curve, key=int):
                    expected = curve_map.get(ch)
                    if expected is None:
                        continue
                    try:
                        resp = self._query(f"INCRV? {ch}")
                        actual = int(resp.strip())
                        if actual != expected:
                            logger.warning(
                                f"{self._log_prefix} Input {ch} curve mismatch: expected {expected}, instrument reports {actual}."
                            )
                    except Exception as e:
                        logger.warning(f"{self._log_prefix} Failed to verify INCRV? for input {ch}: {e}")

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
    def _resolve_consistent_opt(self, channel_settings: Dict[str, ReadSettings], key: str, default: Any) -> Any:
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
        for k in ("channel", "input", "ch"):
            if k in opts and opts[k] is not None:
                val = str(opts[k]).upper()
                # Handle A1..B8 names
                if val.startswith("A") or val.startswith("B"):
                    return val[1:]
                return str(int(val))
        # Back-compat: if signal_id is a channel number
        if signal_id in self.list_channels():
            # If signal_id is "A1", we need to strip prefix for internal physics channel
            if signal_id.startswith("A") or signal_id.startswith("B"):
                return signal_id[1:]
            return signal_id
        raise ValueError(
            f"Cannot resolve physical input for signal '{signal_id}'. Provide options['channel'] (1-8)."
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
            raise ValueError(f"Hardware constraint violated: multiple sensor types in one group: {s}")
        return None

    def _validate_curve_number(self, curve_number: Any, signal_id: str) -> int:
        try:
            curve = int(curve_number)
        except Exception as e:
            raise ValueError(f"Invalid curve_number for signal '{signal_id}': {curve_number}") from e
        if not (curve == 0 or 1 <= curve <= 9 or 21 <= curve <= 28):
            raise ValueError(
                f"Invalid curve_number {curve} for signal '{signal_id}'. Valid: 0, 1-9, 21-28."
            )
        return curve

    def _parse_bulk_values(self, resp: str, cmd: str) -> List[float]:
        parts = [p.strip() for p in resp.strip().split(",") if p.strip() != ""]
        if len(parts) < 8:
            raise ValueError(f"Bulk response for '{cmd} 0' expected 8 values, got {len(parts)}: {resp!r}")
        vals: List[float] = []
        for i in range(8):
            try:
                vals.append(float(parts[i]))
            except Exception as e:
                raise ValueError(f"Failed parsing bulk value {i+1} for '{cmd} 0': {parts[i]!r}") from e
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

    def _curve_map_for_channels(self, channels: Set[str]) -> Dict[str, Optional[int]]:
        curve_map: Dict[str, Optional[int]] = {}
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

            on = self._require_consistent_or_default(on_vals, default_on, f"filter_on for channel {ch}")
            points = self._require_consistent_or_default(points_vals, default_points, f"filter_points for channel {ch}")
            window = self._require_consistent_or_default(window_vals, default_window, f"filter_window for channel {ch}")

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
