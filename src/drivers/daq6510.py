from __future__ import annotations

import logging
import math
import threading
import time
from typing import Any, Dict, List, Set, Tuple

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
# CONSTANTS & SCPI MAPPINGS
# =============================================================================

# Map human‑friendly measurement types to SCPI function names.
_MEASUREMENT_MODES: Dict[str, str] = {
    "DCV": "VOLT:DC",
    "ACV": "VOLT:AC",
    "DCI": "CURR:DC",
    "ACI": "CURR:AC",
    "2WRES": "RES",
    "4WRES": "FRES",
    "FREQ": "FREQ",
    "PER": "PER",
    "TEMP": "TEMP",
    "CONT": "CONT",
    "DIOD": "DIOD",
}

# Range lists for each function.
_RANGES_BY_FUNCTION: Dict[str, List[str]] = {
    "DCV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "1000.0"],
    "ACV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "DCI": ["AUTO", "0.00001", "0.0001", "0.001", "0.01", "0.1", "1.0", "3.0"],
    "ACI": ["AUTO", "0.0001", "0.001", "0.01", "0.1", "1.0", "3.0"],
    "2WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "4WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "FREQ": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "PER": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "TEMP": ["AUTO"],
    "CONT": ["AUTO"],
    "DIOD": ["AUTO"],
}

_NPLC_OPTIONS = [0.0005, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]
_AUTOZERO_OPTIONS = ["ON", "OFF", "ONCE"]

_MAX_TRACE_POINTS = 6000000
_POWER_LINE_FREQ = 60.0

# Model 7700 Capabilities (Slot 1)
_7700_GENERAL_CHANNELS = range(101, 121)
_7700_CURRENT_CHANNELS = range(121, 123)

_ALLOWED_GENERAL_FUNCS = {
    "VOLT:DC",
    "VOLT:AC",
    "RES",
    "FRES",
    "FREQ",
    "PER",
    "TEMP",
    "CONT",
    "DIOD",
}
_ALLOWED_CURRENT_FUNCS = {"CURR:DC", "CURR:AC"}


@register_driver("daq6510")
class Daq6510Driver(BaseReadDevice):
    """
    Production-ready driver for Keithley DAQ6510.
    Implements TRUE INDEFINITE SCANNING using the Trigger Model.
    """

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._channel_configs: Dict[str, Dict[str, Any]] = {}
        self._scan_channels: List[str] = []
        self._mode: ReadMode | None = None
        self._sample_rate: float | None = None
        self._batch_size: int = 1

        self._log_prefix = f"[{self.id}]"
        self._buffer_name = "defbuffer1"
        self._buffer_capacity = 0
        self._read_cursor = 0
        self._is_scanning = False
        self._num_channels = 0
        self._io_lock = threading.RLock()

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            # Safe detection sequence
            session.write(":ABOR")
            session.write("*CLS")
            idn = session.query("*IDN?").upper()
            return "KEITHLEY" in idn and "DAQ6510" in idn
        except Exception:
            return False

    @classmethod
    def supports_web_ui(cls) -> bool:
        """DAQ6510 supports web interface via HTTP."""
        return True

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        return {
            "channels": [str(i) for i in range(101, 123)],  # Default 7700 module
            "nplc": _NPLC_OPTIONS,
            "modes": _MEASUREMENT_MODES,
            "ranges": _RANGES_BY_FUNCTION,
            "defaults": {"nplc": 1.0, "mode": "DCV"},
        }

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        # Currently no global settings exposed (e.g. Line Frequency is hardcoded 60Hz)
        return DeviceGlobalConfigDefinition(parameters=[])

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        # Define Mode Parameter
        mode_options = [
            ParameterOption(label=name, value=name) for name in _MEASUREMENT_MODES.keys()
        ]
        mode_param = DriverParameter(
            name="mode", label="Mode", type="select", default="DCV", options=mode_options
        )

        # Define Range Parameter (dependent on mode)
        range_options_map = {}
        for func, ranges in _RANGES_BY_FUNCTION.items():
            range_options_map[func] = [ParameterOption(label=r, value=r) for r in ranges]

        range_param = DriverParameter(
            name="range",
            label="Range",
            type="select",
            default="AUTO",
            dependency="mode",
            options_map=range_options_map,
        )

        # Define NPLC Parameter
        nplc_param = DriverParameter(
            name="nplc",
            label="NPLC",
            type="float",
            default=1.0,
            options=[ParameterOption(label=str(n), value=n) for n in _NPLC_OPTIONS],
            allow_custom=True,
        )

        # Channels: 101-120 (General), 121-122 (Current only on 7700)
        # We list all potential channels here.
        channels = [str(i) for i in range(101, 123)]

        return DeviceSignalConfigDefinition(
            channels=channels, parameters=[mode_param, range_param, nplc_param]
        )

    @classmethod
    def validate_global_configuration(cls, settings: Dict[str, Any]) -> None:
        pass

    @classmethod
    def validate_signal_configuration(
        cls, settings: ReadSettings, channel: str | None = None
    ) -> None:
        # Use Base Validation for Schema checks (Ranges, Modes, NPLC)
        super().validate_signal_configuration(settings, channel)

        # Additional Custom Logic for Cross-Parameter Constraints (Channel vs Mode)
        opts = settings.options
        m_type_input = opts.get("mode") or opts.get("measurement_type", "DCV")

        # Reverse lookup or direct match
        friendly_mode = "DCV"
        func = "VOLT:DC"

        if str(m_type_input).upper() in _MEASUREMENT_MODES:
            friendly_mode = str(m_type_input).upper()
            func = _MEASUREMENT_MODES[friendly_mode]
        else:
            found = False
            for k, v in _MEASUREMENT_MODES.items():
                if v == m_type_input:
                    friendly_mode = k
                    func = v
                    found = True
                    break
            if not found:
                # Should have been caught by schema validation if options map covers it
                pass

        # Validate Channel Capabilities (if channel provided)
        if channel:
            try:
                ch_id = int(channel)
            except ValueError:
                # Schema validation catches invalid channel strings if not in channels list
                return

            if ch_id in _7700_GENERAL_CHANNELS:
                if func not in _ALLOWED_GENERAL_FUNCS:
                    raise ValueError(f"Channel {channel} does not support {friendly_mode}")
            elif ch_id in _7700_CURRENT_CHANNELS:
                if func not in _ALLOWED_CURRENT_FUNCS:
                    raise ValueError(
                        f"Channel {channel} supports CURRENT only. Requested: {friendly_mode}"
                    )

    def list_channels(self) -> List[str]:
        return [str(i) for i in range(101, 123)]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if not channel_settings:
            return

        # 1. Validation and Normalization
        first_ch = next(iter(channel_settings.values()))
        global_mode = self._resolve_mode(first_ch.mode)
        global_rate = first_ch.rate_hz
        global_batch = first_ch.batch_size if global_mode == ReadMode.BUFFERED else 1

        temp_configs = {}
        used_channels: Set[int] = set()

        for signal_key, settings in channel_settings.items():
            channel_raw = settings.options.get("channel", signal_key)
            channel_text = str(channel_raw).strip()
            try:
                ch_id = int(channel_text)
            except ValueError:
                raise ValueError(
                    f"Invalid channel ID format '{channel_text}' (signal key '{signal_key}')."
                ) from None

            # Validate Hardware Capabilities (Model 7700)
            if ch_id not in _7700_GENERAL_CHANNELS and ch_id not in _7700_CURRENT_CHANNELS:
                raise ValueError(f"Channel {ch_id} is not available on Model 7700 Module (Slot 1).")

            # Validate Mode Consistency
            ch_mode = self._resolve_mode(settings.mode)
            if ch_mode != global_mode:
                raise ValueError(f"Mixed modes not supported. Device set to {global_mode}.")

            # Validate Rate Consistency for Buffered Mode
            if global_mode == ReadMode.BUFFERED and not math.isclose(
                settings.rate_hz, global_rate, rel_tol=1e-4
            ):
                raise ValueError(f"Buffered scan requires uniform rate. Ch {ch_id} rate mismatch.")

            norm_conf = self._normalize_channel_options(settings, str(ch_id))
            func = norm_conf["func"]

            # Validate Function Capability vs Channel Type
            if ch_id in _7700_GENERAL_CHANNELS:
                if func not in _ALLOWED_GENERAL_FUNCS:
                    raise ValueError(
                        f"Channel {ch_id} does not support {func}. Allowed: {_ALLOWED_GENERAL_FUNCS}"
                    )
            elif ch_id in _7700_CURRENT_CHANNELS:
                if func not in _ALLOWED_CURRENT_FUNCS:
                    raise ValueError(f"Channel {ch_id} supports CURRENT only. Requested: {func}")

            # Validate Duplicates
            if ch_id in used_channels:
                raise ValueError(f"Channel {ch_id} is configured multiple times.")
            used_channels.add(ch_id)

            # 4-Wire Resistance Pairing Checks
            if func == "FRES":
                if not (101 <= ch_id <= 110):
                    raise ValueError(
                        f"4-Wire Resistance invalid on Ch {ch_id}. Must be 101-110 for 7700 Card."
                    )
                paired_ch = ch_id + 10
                if paired_ch in used_channels:
                    raise ValueError(f"4-Wire Ch {ch_id} conflicts with Paired Ch {paired_ch}.")
                used_channels.add(paired_ch)

            temp_configs[str(ch_id)] = norm_conf

        self._channel_configs = temp_configs
        self._mode = global_mode
        self._sample_rate = global_rate
        self._batch_size = max(1, global_batch)
        self._scan_channels = sorted(self._channel_configs.keys())
        self._num_channels = len(self._scan_channels)

        # Validate Timing constraints
        if self._mode == ReadMode.BUFFERED:
            max_nplc = max(c["nplc"] for c in self._channel_configs.values())
            self._validate_scan_timing(global_rate, max_nplc, self._num_channels)

    def start_acquisition(self) -> None:
        with self._io_lock:
            if not self._channel_configs:
                raise RuntimeError("No channels configured")

            self._reset_instrument()
            self._read_cursor = 0
            self._buffer_capacity = 0
            self._is_scanning = False

            if self._mode == ReadMode.BUFFERED:
                self._setup_trigger_model_scan()
            else:
                self._setup_single_mode()

    def read(self) -> Dict[str, SampleChunk]:
        with self._io_lock:
            if self._mode == ReadMode.BUFFERED:
                return self._read_buffered_scan()

            # Software Polling Logic for Single Mode
            return self._read_single_polled()

    def stop_acquisition(self) -> None:
        with self._io_lock:
            try:
                self._write(":ABOR")
                self._write(f":TRAC:CLE '{self._buffer_name}'")
                self._write(":ROUT:OPEN:ALL")
            except Exception as e:
                logger.warning("%s Error stopping acquisition: %s", self._log_prefix, e)
                return

            self._read_cursor = 0
            self._is_scanning = False

    def shutdown(self) -> None:
        try:
            self.stop_acquisition()
        except SessionError as exc:
            logger.debug("%s Error stopping acquisition during shutdown: %s", self._log_prefix, exc)
        super().shutdown()

    # =========================================================================
    # CONFIGURATION HELPERS
    # =========================================================================

    def _resolve_mode(self, mode: ReadMode | str) -> ReadMode:
        if isinstance(mode, ReadMode):
            return mode
        if "buf" in str(mode).lower().strip():
            return ReadMode.BUFFERED
        return ReadMode.SINGLE

    def _normalize_channel_options(self, settings: ReadSettings, ch_id: str) -> Dict[str, Any]:
        opts = dict(settings.options)

        # Get measurement type (Friendly Name)
        # Note: config_editor.py sends 'mode' as SCPI string if selected from combo,
        # but 'measurement_type' might be legacy.
        # SignalConfigDialog sends: options["mode"] = SCPI string (e.g. VOLT:DC)
        # BUT 'ReadSettings' in code might have 'options' with keys.

        # Check if 'mode' option exists (from UI) or 'measurement_type'
        # The UI sets options["mode"] = "VOLT:DC" (SCPI)
        # But _MEASUREMENT_MODES maps "DCV" -> "VOLT:DC".
        # We need to reverse lookup or standardize.

        m_type_input = opts.get("mode") or opts.get("measurement_type", "DCV")

        # Determine Function and Friendly Name
        func = None
        friendly_mode = "DCV"  # Default

        # Check if input is a known Friendly Name
        if str(m_type_input).upper() in _MEASUREMENT_MODES:
            friendly_mode = str(m_type_input).upper()
            func = _MEASUREMENT_MODES[friendly_mode]
        # Check if input is a known SCPI string (Reverse lookup)
        else:
            found = False
            for k, v in _MEASUREMENT_MODES.items():
                if v == m_type_input:
                    friendly_mode = k
                    func = v
                    found = True
                    break
            if not found:
                # Fallback / Error
                # Maybe it's a raw SCPI string not in our map (unlikely for UI)
                # Assume DCV default if invalid
                friendly_mode = "DCV"
                func = "VOLT:DC"
                # raise ValueError(f"Unknown mode '{m_type_input}' for Ch {ch_id}")

        # Range Validation
        rng = str(opts.get("range", "AUTO")).upper()
        allowed_ranges = _RANGES_BY_FUNCTION.get(friendly_mode, ["AUTO"])

        if rng not in allowed_ranges:
            # Try to match numerically (e.g. "10" vs "10.0")
            try:
                val = float(rng)
                matched = False
                for ar in allowed_ranges:
                    if ar == "AUTO":
                        continue
                    if math.isclose(val, float(ar), rel_tol=1e-5):
                        rng = ar
                        matched = True
                        break
                if not matched:
                    # Fallback to AUTO if invalid range requested
                    rng = "AUTO"
            except ValueError:
                rng = "AUTO"

        try:
            nplc = float(opts.get("nplc", 1.0))
            if nplc not in _NPLC_OPTIONS:
                nplc = min(_NPLC_OPTIONS, key=lambda x: abs(x - nplc))
        except (ValueError, TypeError):
            nplc = 1.0

        autozero = str(opts.get("autozero", "OFF")).upper()
        if autozero not in _AUTOZERO_OPTIONS:
            autozero = "OFF"

        # Extract other params
        raw_opts = dict(opts)

        return {
            "channel": ch_id,
            "func": func,
            "range": rng,
            "nplc": nplc,
            "autozero": autozero,
            "raw_opts": raw_opts,
        }

    def _validate_scan_timing(self, rate_hz: float, max_nplc: float, num_channels: int) -> None:
        relay_overhead_s = 0.005  # ~5ms per channel switch
        meas_time_s = max_nplc / _POWER_LINE_FREQ
        time_per_scan_s = (num_channels * (meas_time_s + relay_overhead_s)) + 0.002
        req_interval_s = 1.0 / rate_hz

        if time_per_scan_s > req_interval_s:
            logger.warning(
                "%s CONFIG WARNING: Rate %.2f Hz (%.3fs) is too fast for NPLC %.2f with %d channels. "
                "Minimum required time per scan is ~%.3fs.",
                self._log_prefix,
                rate_hz,
                req_interval_s,
                max_nplc,
                num_channels,
                time_per_scan_s,
            )

    def _reset_instrument(self) -> None:
        """Robust reset with error clearing and state verification"""
        try:
            self._write(":ABOR")
            self._write("*CLS")
            self._write("*RST")
            time.sleep(0.5)
            self._write(":ROUT:OPEN:ALL")
            time.sleep(0.5)
            self._write("*CLS")

            # Verify communication
            idn = self._query("*IDN?")
            logger.info("%s Connected to: %s", self._log_prefix, idn.strip())
        except Exception as e:
            logger.error("%s Failed to reset instrument: %s", self._log_prefix, e)
            raise

    # =========================================================================
    # SINGLE MODE (POLLED)
    # =========================================================================

    def _setup_single_mode(self) -> None:
        for ch_id, cfg in self._channel_configs.items():
            self._apply_scpi_config(ch_id, cfg)

    def _apply_scpi_config(self, ch_id: str, cfg: Dict[str, Any]) -> None:
        func = cfg["func"]
        rng = cfg["range"]

        self._write(f":FUNC '{func}', (@{ch_id})")

        # Skip Range for Temperature, Continuity, Diode
        if func not in ["TEMP", "CONT", "DIOD"]:
            if rng == "AUTO":
                self._write(f":{func}:RANG:AUTO ON, (@{ch_id})")
            else:
                self._write(f":{func}:RANG:AUTO OFF, (@{ch_id})")
                self._write(f":{func}:RANG {rng}, (@{ch_id})")

        if func not in ["FREQ", "PER", "CONT", "DIOD"]:
            self._write(f":{func}:NPLC {cfg['nplc']}, (@{ch_id})")

        try:
            self._write(f":{func}:AZER {cfg['autozero']}, (@{ch_id})")
        except SessionError as exc:
            # Some function modes/devices may not support AZER; treat as best-effort.
            logger.debug(
                "%s AZER unsupported/failed for %s (@%s): %s", self._log_prefix, func, ch_id, exc
            )

        if func == "TEMP":
            t_type = cfg["raw_opts"].get("transducer", "TC")
            self._write(f":TEMP:TRAN {t_type}, (@{ch_id})")
            if t_type == "TC":
                tc_type = cfg["raw_opts"].get("tc_type", "K")
                self._write(f":TEMP:TC:TYPE {tc_type}, (@{ch_id})")
                self._write(f":TEMP:TC:RJUN:RSEL INT, (@{ch_id})")

    def _read_single_polled(self) -> Dict[str, SampleChunk]:
        results = {}
        t0 = time.time()
        try:
            for ch_id in self._scan_channels:
                try:
                    # Keep the scan card in a single closed-route state while polling.
                    self._write(f":ROUT:CLOS:EXCL (@{ch_id})")
                    val_str = self._query(":READ?")
                    val = float(val_str.split(",")[0])
                    results[ch_id] = SampleChunk(
                        signal_id="",
                        t0=t0,
                        dt=None,
                        values=np.array([val], dtype=float),
                        mode=ReadMode.SINGLE,
                        meta={"mode": "single_polled"},
                        rtt_ms=self._latest_rtt_ms(),
                    )
                except Exception as e:
                    logger.error("%s Error reading Ch %s: %s", self._log_prefix, ch_id, e)
        finally:
            try:
                self._write(":ROUT:OPEN:ALL")
            except SessionError as exc:
                logger.debug("%s Failed to reopen channels after poll loop: %s", self._log_prefix, exc)
        return results

    # =========================================================================
    # INDEFINITE SCAN MODE (TRIGGER MODEL)
    # =========================================================================

    def _setup_trigger_model_scan(self) -> None:
        """
        Sets up true indefinite scanning using the Trigger Model (TRIG:BLOC).
        This bypasses ROUT:SCAN count limits.
        """
        # 1. Configure Channels
        for ch_id, cfg in self._channel_configs.items():
            self._apply_scpi_config(ch_id, cfg)

        # 2. Configure Buffer (Circular Mode)
        self._buffer_capacity = min(1000000, _MAX_TRACE_POINTS)
        self._write(f":TRAC:CLE '{self._buffer_name}'")
        self._write(f":TRAC:POIN {self._buffer_capacity}, '{self._buffer_name}'")
        self._write(f":TRAC:FILL:MODE CONT, '{self._buffer_name}'")

        # 3. Create Scan List
        chan_list_str = ",".join(self._scan_channels)
        self._write(f":ROUT:SCAN:CRE (@{chan_list_str})")

        # Set the buffer for scan data
        self._write(f":ROUT:SCAN:BUFF '{self._buffer_name}'")

        # 4. Build Custom Trigger Model for Infinite Scanning
        scan_interval_s = 1.0 / (self._sample_rate or 1.0)

        # CRITICAL FIX: Use MEAS block, not SCAN block
        # MEAS executes the active scan list and stores data in the configured buffer
        self._write(':TRIG:LOAD "Empty"')
        self._write(f":TRIG:BLOC:BUFF:CLE 1, '{self._buffer_name}'")
        self._write(f":TRIG:BLOC:DEL:CONS 2, {scan_interval_s:.6f}")
        self._write(":TRIG:BLOC:MEAS 3")  # Execute scan list
        self._write(":TRIG:BLOC:BRAN:ALW 4, 2")

        # 5. Verify trigger model loaded
        try:
            trig_stat = self._query(":TRIG:STAT?")
            logger.debug(
                "%s Trigger model status after load: %s", self._log_prefix, trig_stat.strip()
            )
        except SessionError as exc:
            logger.debug(
                "%s Unable to query trigger model status after load: %s", self._log_prefix, exc
            )

        # 6. Initiate
        self._write("*WAI")
        self._query("*OPC?")
        self._write(":INIT")
        self._is_scanning = True

        logger.info(
            "%s Infinite Trigger Model Scan started. Channels: %s, Rate: %.2f Hz, Buffer: %d points",
            self._log_prefix,
            chan_list_str,
            self._sample_rate,
            self._buffer_capacity,
        )

    def _read_buffered_scan(self) -> Dict[str, SampleChunk]:
        if not self._is_scanning:
            logger.warning("%s Not scanning when read called", self._log_prefix)
            return {}

        # 1. Check Trigger State (Watchdog)
        try:
            state = self._query(":TRIG:STAT?")
            if "IDLE" in state or "ABORT" in state:
                logger.error("%s Scan stopped unexpectedly (State: %s).", self._log_prefix, state)
                self._is_scanning = False
                return {}
        except Exception as e:
            logger.debug("%s Could not check trigger state: %s", self._log_prefix, e)

        # 2. Get Buffer Pointers
        try:
            end_s = self._query(f":TRAC:ACT:END? '{self._buffer_name}'")
            buffer_end = int(float(end_s))
            start_s = self._query(f":TRAC:ACT:STAR? '{self._buffer_name}'")
            buffer_start = int(float(start_s))
        except Exception as e:
            logger.error("%s Failed to get buffer pointers: %s", self._log_prefix, e)
            return {}

        if buffer_end == 0:
            return {}  # Buffer empty

        # 3. Handle Cursor Initialization
        if self._read_cursor == 0:
            self._read_cursor = buffer_start
            logger.debug("%s Initialized cursor to %d", self._log_prefix, self._read_cursor)

        # 4. Handle Buffer Wrap/Overwrite
        if not self._index_in_span(buffer_start, buffer_end, self._read_cursor):
            logger.warning(
                "%s Read cursor %d overwritten (Window: %d-%d). Resyncing.",
                self._log_prefix,
                self._read_cursor,
                buffer_start,
                buffer_end,
            )
            self._read_cursor = buffer_start

        # 5. Calculate Available Samples
        available_points = self._distance_forward(self._read_cursor, buffer_end)
        required_points = self._batch_size * self._num_channels

        if available_points < required_points:
            logger.debug(
                "%s Not enough data: have %d, need %d (cursor: %d, end: %d)",
                self._log_prefix,
                available_points,
                required_points,
                self._read_cursor,
                buffer_end,
            )
            return {}

        # 6. Fetch and Parse Data
        try:
            data_pairs = self._drain_buffer_pairs(required_points)
        except Exception as e:
            logger.error("%s Buffer drain error: %s", self._log_prefix, e)
            return {}

        if not data_pairs:
            return {}

        # 7. Demultiplex by Channel
        demux: Dict[str, List[float]] = {ch: [] for ch in self._scan_channels}
        for val, ch_float in data_pairs:
            ch_str = str(int(ch_float))
            if ch_str in demux:
                demux[ch_str].append(val)

        # 8. Create Sample Chunks with timestamps
        dt = 1.0 / (self._sample_rate or 1.0)
        t_now = time.time()

        results = {}
        for ch_id, values in demux.items():
            count = len(values)
            if count == 0:
                continue

            # Back-calculate start time for this batch
            t0 = t_now - (count * dt)
            results[ch_id] = SampleChunk(
                signal_id="",
                t0=t0,
                dt=dt,
                values=np.array(values, dtype=float),
                mode=ReadMode.BUFFERED,
                meta={
                    "mode": "trigger_model_infinite",
                    "batch_len": count,
                    "buffer_cursor": self._read_cursor,
                },
                rtt_ms=self._latest_rtt_ms(),
            )

        logger.debug(
            "%s Read %d samples from %d channels", self._log_prefix, len(data_pairs), len(results)
        )
        return results

    def _drain_buffer_pairs(self, count: int) -> List[Tuple[float, float]]:
        """Fetch pairs of (value, channel) from instrument buffer"""
        collected = []
        remaining = count
        MAX_CHUNK_READ = 5000

        while remaining > 0:
            # Calculate how many points we can read before buffer wrap
            points_to_end = self._buffer_capacity - self._read_cursor + 1
            chunk_size = min(remaining, points_to_end, MAX_CHUNK_READ)

            start = self._read_cursor
            end = self._read_cursor + chunk_size - 1

            # Fetch Value and Channel ID pairs
            cmd = f":TRAC:DATA? {start},{end},'{self._buffer_name}',READ,CHAN"
            resp = self._query(cmd)

            tokens = self._parse_scpi_list(resp)

            if len(tokens) % 2 != 0:
                logger.error(
                    "%s SCPI Protocol Error: Expected even number of tokens, got %d.",
                    self._log_prefix,
                    len(tokens),
                )
                break

            for i in range(0, len(tokens), 2):
                collected.append((tokens[i], tokens[i + 1]))

            read_count = len(tokens) // 2
            remaining -= read_count
            self._read_cursor = self._normalize_index(end + 1)

            if read_count < chunk_size:
                # Got fewer points than requested, stop
                break

        return collected

    # =========================================================================
    # DEBUG WRAPPERS
    # =========================================================================

    def _write(self, cmd: str) -> None:
        with self._io_lock:
            logger.info(f"CMD: {cmd}")
            try:
                self.session.write(cmd)
            except Exception as e:
                logger.error("%s Write failed for '%s': %s", self._log_prefix, cmd, e)
                self._log_error_queue(f"write '{cmd}'")
                raise

    def _query(self, cmd: str) -> str:
        with self._io_lock:
            logger.info(f"QRY: {cmd}")
            try:
                resp = self.session.query(cmd)
                log_resp = resp.strip()
                if len(log_resp) > 100:
                    log_resp = log_resp[:100] + "..."
                logger.info(f"RSP: {log_resp}")
            except Exception as e:
                logger.error("%s Query failed for '%s': %s", self._log_prefix, cmd, e)
                self._log_error_queue(f"query '{cmd}'")
                raise

            return resp

    def _log_error_queue(self, context: str, max_entries: int = 5) -> None:
        """Best-effort diagnostic read of the error queue after failures."""
        errors: list[str] = []
        try:
            for _ in range(max_entries):
                err_resp = self.session.query("SYST:ERR?")
                msg = err_resp.strip()
                if "No error" in msg or "+0" in msg:
                    break
                errors.append(msg)
        except Exception as e:
            logger.debug("%s Failed to inspect error queue after %s: %s", self._log_prefix, context, e)
            return

        if errors:
            logger.error(
                "%s Instrument error queue after %s: %s",
                self._log_prefix,
                context,
                " | ".join(errors),
            )

    # =========================================================================
    # MATH HELPERS
    # =========================================================================
    def _index_in_span(self, start: int, end: int, idx: int) -> bool:
        """Check if index is within circular buffer span"""
        if self._buffer_capacity <= 0:
            return False
        if end >= start:
            return start <= idx <= end
        return idx >= start or idx <= end

    def _distance_forward(self, start: int, end: int) -> int:
        """Calculate number of points from start to end in circular buffer"""
        if self._buffer_capacity <= 0:
            return 0
        if end >= start:
            return end - start + 1
        return (self._buffer_capacity - start + 1) + end

    def _normalize_index(self, idx: int) -> int:
        """Normalize index to valid buffer range (1-based)"""
        if self._buffer_capacity <= 0:
            return 1
        val = (idx - 1) % self._buffer_capacity
        return val + 1

    def _parse_scpi_list(self, resp: str) -> List[float]:
        """Parse SCPI comma-separated response into floats"""
        if not resp:
            return []

        # Check for error strings in bulk data
        if "FAILURE" in resp or "error" in resp.lower():
            logger.error("%s Device returned error string in list data: %s", self._log_prefix, resp)
            raise RuntimeError(f"Device returned error: {resp}")

        try:
            return [float(x) for x in resp.split(",")]
        except ValueError as e:
            logger.error("%s Failed to parse SCPI list response: %s", self._log_prefix, e)
            return []
