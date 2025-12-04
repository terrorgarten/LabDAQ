from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple
import logging
import math
import numpy as np
import time

from src.core.models import ReadMode, ReadSettings, SampleChunk
from .base import BaseReadDevice
from .registry import register_driver
from .session.base import InstrumentSession

logger = logging.getLogger(__name__)

# =============================================================================
# CONSTANTS & SCPI MAPPINGS
# =============================================================================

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

_RANGES_BY_FUNCTION: Dict[str, List[str]] = {
    "DCV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "1000.0"],
    "ACV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "DCI": ["AUTO", "10e-6", "100e-6", "1e-3", "10e-3", "100e-3", "1.0", "3.0"],
    "ACI": ["AUTO", "100e-6", "1e-3", "10e-3", "100e-3", "1.0", "3.0"],
    "2WRES": ["AUTO", "10", "100", "1e3", "10e3", "100e3", "1e6", "10e6", "100e6"],
    "4WRES": ["AUTO", "1", "10", "100", "1e3", "10e3", "100e3", "1e6", "10e6", "100e6"],
}

_NPLC_OPTIONS = [0.0005, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]
_AUTOZERO_OPTIONS = ["ON", "OFF", "ONCE"]

_MAX_TRACE_POINTS = 1000000
_POWER_LINE_FREQ = 60.0

# Model 7700 Capabilities (Slot 1)
_7700_GENERAL_CHANNELS = range(101, 121)
_7700_CURRENT_CHANNELS = range(121, 123)

_ALLOWED_GENERAL_FUNCS = {
    "VOLT:DC", "VOLT:AC", "RES", "FRES", "FREQ", "PER", "TEMP", "CONT", "DIOD"
}
_ALLOWED_CURRENT_FUNCS = {"CURR:DC", "CURR:AC"}


@register_driver
class Daq6510Driver(BaseReadDevice):
    """
    Production-ready driver for Keithley DAQ6510 with Model 7700 Multiplexer.
    """

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._channel_configs: Dict[str, Dict[str, Any]] = {}
        self._scan_channels: List[str] = []
        self._mode: ReadMode | None = None
        self._sample_rate: float | None = None
        self._batch_size: int = 1

        # Rate limiting for single mode
        self._last_read_time: float = 0.0

        self._log_prefix = f"[{self.id}]"
        self._buffer_name = "defbuffer1"
        self._buffer_capacity = 0
        self._read_cursor = 0

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            session.write(":ABOR")
            session.write("*CLS")
            idn = session.query("*IDN?").upper()
            return "KEITHLEY" in idn and "DAQ6510" in idn
        except Exception:
            return False

    def list_channels(self) -> List[str]:
        return [str(i) for i in range(101, 123)]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if not channel_settings:
            return

        self._verify_hardware_configuration()

        first_ch = next(iter(channel_settings.values()))
        global_mode = self._resolve_mode(first_ch.mode)
        global_rate = first_ch.rate_hz
        global_batch = first_ch.batch_size if global_mode == ReadMode.BUFFERED else 1

        temp_configs = {}
        used_channels: Set[int] = set()

        for ch_str, settings in channel_settings.items():
            try:
                ch_id = int(ch_str)
            except ValueError:
                raise ValueError(f"Invalid channel ID format '{ch_str}'. Must be integer (e.g. '101').")

            if ch_id not in _7700_GENERAL_CHANNELS and ch_id not in _7700_CURRENT_CHANNELS:
                raise ValueError(f"Channel {ch_id} is not available on Model 7700 Module (Slot 1).")

            ch_mode = self._resolve_mode(settings.mode)
            if ch_mode != global_mode:
                raise ValueError(f"Mixed modes not supported on DAQ6510. Device set to {global_mode}, but Ch {ch_id} requested {ch_mode}.")

            if global_mode == ReadMode.BUFFERED and not math.isclose(settings.rate_hz, global_rate, rel_tol=1e-4):
                raise ValueError(f"Buffered scan requires uniform rate. Ch {ch_id} rate {settings.rate_hz} != {global_rate}.")

            norm_conf = self._normalize_channel_options(settings, str(ch_id))
            func = norm_conf["func"]

            # Hardware Constraints
            if ch_id in _7700_GENERAL_CHANNELS:
                if func not in _ALLOWED_GENERAL_FUNCS:
                    raise ValueError(f"Channel {ch_id} does not support Current measurements. (Requested: {func})")
            elif ch_id in _7700_CURRENT_CHANNELS:
                if func not in _ALLOWED_CURRENT_FUNCS:
                    raise ValueError(f"Channel {ch_id} supports CURRENT measurements only. (Requested: {func})")

            if ch_id in used_channels:
                raise ValueError(f"Channel {ch_id} is configured multiple times.")
            used_channels.add(ch_id)

            if func == "FRES":  # 4-Wire
                if not (101 <= ch_id <= 110):
                    raise ValueError(f"4-Wire Resistance invalid on Ch {ch_id}. Must be 101-110 for 7700 Card.")
                paired_ch = ch_id + 10
                if paired_ch in used_channels:
                    raise ValueError(f"4-Wire Ch {ch_id} conflicts with explicitly configured Paired Ch {paired_ch}.")
                used_channels.add(paired_ch)

            temp_configs[str(ch_id)] = norm_conf

        self._channel_configs = temp_configs
        self._mode = global_mode
        self._sample_rate = global_rate
        self._batch_size = max(1, global_batch)
        self._scan_channels = sorted(self._channel_configs.keys())

        if self._mode == ReadMode.BUFFERED:
            max_nplc = max(c["nplc"] for c in self._channel_configs.values())
            self._validate_scan_timing(global_rate, max_nplc, len(self._scan_channels))

    def start_acquisition(self) -> None:
        if not self._channel_configs:
            raise RuntimeError("No channels configured")

        self._reset_instrument()
        self._read_cursor = 0
        self._buffer_capacity = 0
        self._last_read_time = 0.0  # Reset rate limiting timestamp

        if self._mode == ReadMode.BUFFERED:
            self._setup_buffered_scan()
        else:
            self._setup_single_mode()

    def read(self) -> Dict[str, SampleChunk]:
        if self._mode == ReadMode.BUFFERED:
            return self._read_buffered_scan()

        # Rate limiting for SINGLE mode
        if self._sample_rate and self._sample_rate > 0:
            interval = 1.0 / self._sample_rate
            now = time.time()
            elapsed = now - self._last_read_time

            if elapsed < interval:
                # Not enough time has passed, return empty dict
                return {}

            self._last_read_time = now

        return self._read_single_polled()

    def stop_acquisition(self) -> None:
        try:
            self._write(":ABOR")
            self._write(f':TRAC:CLE "{self._buffer_name}"')
            self._write(":ROUT:OPEN:ALL")
        except Exception as e:
            logger.debug("%s Error stopping acquisition: %s", self._log_prefix, e)

        self._read_cursor = 0

    def shutdown(self) -> None:
        self.stop_acquisition()
        super().shutdown()

    # =========================================================================
    # INTERNAL HELPERS
    # =========================================================================

    def _verify_hardware_configuration(self) -> None:
        try:
            resp = self._query(":SYST:CARD? 1")
            if "7700" not in resp and resp.strip() != "0":
                logger.warning("%s Detected card '%s' in Slot 1. Driver validated for 7700.", self._log_prefix, resp.strip())
        except Exception:
            pass

    def _resolve_mode(self, mode: ReadMode | str) -> ReadMode:
        if isinstance(mode, ReadMode):
            return mode
        mode_str = str(mode).lower().strip()
        if "buf" in mode_str:
            return ReadMode.BUFFERED
        return ReadMode.SINGLE

    def _normalize_channel_options(self, settings: ReadSettings, ch_id: str) -> Dict[str, Any]:
        opts = dict(settings.options)
        m_type = str(opts.get("measurement_type", "DCV")).upper()
        if m_type not in _MEASUREMENT_MODES:
            raise ValueError(f"Unknown measurement_type '{m_type}' for Ch {ch_id}")
        func = _MEASUREMENT_MODES[m_type]

        rng = str(opts.get("range", "AUTO")).upper()
        if rng != "AUTO":
            try:
                float(rng)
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

        return {
            "channel": ch_id,
            "func": func,
            "range": rng,
            "nplc": nplc,
            "autozero": autozero,
            "raw_opts": opts
        }

    def _validate_scan_timing(self, rate_hz: float, max_nplc: float, num_channels: int) -> None:
        relay_overhead_s = 0.005
        meas_time_s = max_nplc / _POWER_LINE_FREQ
        time_per_scan_s = num_channels * (meas_time_s + relay_overhead_s)
        req_interval_s = 1.0 / rate_hz

        if time_per_scan_s > req_interval_s:
            logger.warning("%s Rate %.2f Hz may be too fast for NPLC %.2f.", self._log_prefix, rate_hz, max_nplc)

    def _reset_instrument(self) -> None:
        try:
            self._write(":ABOR")
            self._write("*CLS")
            self._write("*RST")
            self._write(":ROUT:OPEN:ALL")
            time.sleep(0.5)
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

        # USE DOUBLE QUOTES FOR STRINGS
        self._write(f':SENS:FUNC "{func}", (@{ch_id})')

        if rng == "AUTO":
            self._write(f":SENS:{func}:RANG:AUTO ON, (@{ch_id})")
        else:
            self._write(f":SENS:{func}:RANG:AUTO OFF, (@{ch_id})")
            self._write(f":SENS:{func}:RANG {rng}, (@{ch_id})")

        if func not in ["FREQ", "PER", "CONT", "DIOD"]:
            self._write(f":SENS:{func}:NPLC {cfg['nplc']}, (@{ch_id})")

        try:
            self._write(f":SENS:{func}:AZER {cfg['autozero']}, (@{ch_id})")
        except Exception:
            pass

        if func == "TEMP":
            t_type = cfg["raw_opts"].get("transducer", "TC")
            self._write(f":SENS:TEMP:TRAN {t_type}, (@{ch_id})")
            if t_type == "TC":
                tc_type = cfg["raw_opts"].get("tc_type", "K")
                self._write(f":SENS:TEMP:TC:TYPE {tc_type}, (@{ch_id})")
                self._write(f":SENS:TEMP:TC:RJUN:RSEL INT, (@{ch_id})")

    def _read_single_polled(self) -> Dict[str, SampleChunk]:
        """
        Reads channels by explicitly closing relay then READing.
        Using :READ? preserves the configuration we set up in _setup_single_mode.
        :MEAS? would reset everything to defaults.
        """
        results = {}
        t0 = time.time()

        for ch_id in self._scan_channels:
            try:
                # 1. Close Relay
                self._write(f":ROUT:CLOS (@{ch_id})")

                # 2. Wait for relay settling (optional, but 7700 is slow)
                # The READ? command usually handles the measurement delay,
                # but explicit relay closing might need a tiny sleep if hardware doesn't block.
                # Standard SCPI :READ? implies "Initiate -> Fetch", waiting for completion.

                # 3. Read
                val_str = self._query(":READ?")
                val = float(val_str.split(',')[0])

                results[ch_id] = SampleChunk(
                    signal_id="",
                    t0=t0,
                    dt=None,
                    values=np.array([val], dtype=float),
                    mode=ReadMode.SINGLE,
                    meta={"mode": "single_polled"},
                    rtt_ms=self._latest_rtt_ms()
                )
            except Exception as e:
                logger.error("%s Error reading Ch %s: %s", self._log_prefix, ch_id, e)
                # Try to clean up relay state
                try:
                    self._write(f":ROUT:OPEN (@{ch_id})")
                except:
                    pass

        return results

    # =========================================================================
    # BUFFERED SCAN MODE
    # =========================================================================

    def _setup_buffered_scan(self) -> None:
        for ch_id, cfg in self._channel_configs.items():
            self._apply_scpi_config(ch_id, cfg)

        chan_list_str = ",".join(self._scan_channels)
        self._write(f":ROUT:SCAN:CRE (@{chan_list_str})")

        interval = 1.0 / (self._sample_rate or 1.0)
        self._write(f":ROUT:SCAN:INT {interval:.6f}")
        self._write(":ROUT:SCAN:COUN:SCAN INF")

        num_ch = len(self._scan_channels)
        total_points = self._batch_size * num_ch * 10
        total_points = min(total_points, _MAX_TRACE_POINTS)

        self._buffer_capacity = total_points

        # DOUBLE QUOTES for buffer name
        self._write(f':TRAC:CLE "{self._buffer_name}"')
        self._write(f':TRAC:POIN {total_points}, "{self._buffer_name}"')
        self._write(f':TRAC:FILL:MODE CONT, "{self._buffer_name}"')

        self._write(":INIT")
        logger.info("%s Scan started. Channels: %s, Rate: %.2f Hz",
                    self._log_prefix, chan_list_str, self._sample_rate)

    def _read_buffered_scan(self) -> Dict[str, SampleChunk]:
        try:
            end_s = self._query(f':TRAC:ACT:END? "{self._buffer_name}"')
            buffer_end = int(float(end_s))
            start_s = self._query(f':TRAC:ACT:STAR? "{self._buffer_name}"')
            buffer_start = int(float(start_s))
        except Exception:
            return {}

        if buffer_end == 0:
            return {}

        if self._read_cursor == 0:
            self._read_cursor = buffer_start

        if not self._index_in_span(buffer_start, buffer_end, self._read_cursor):
            logger.warning("%s Read cursor overwritten.", self._log_prefix)
            self._read_cursor = buffer_start

        available = self._distance_forward(self._read_cursor, buffer_end)
        num_ch = len(self._scan_channels)
        points_needed = self._batch_size * num_ch

        if available < points_needed:
            return {}

        try:
            data_pairs = self._drain_buffer_pairs(points_needed)
        except Exception as e:
            logger.error("%s Buffer read error: %s", self._log_prefix, e)
            return {}

        if not data_pairs:
            return {}

        demux: Dict[str, List[float]] = {ch: [] for ch in self._scan_channels}

        for val, ch_float in data_pairs:
            ch_str = str(int(ch_float))
            if ch_str in demux:
                demux[ch_str].append(val)

        dt = 1.0 / (self._sample_rate or 1.0)
        t_now = time.time()

        results = {}
        for ch_id, values in demux.items():
            count = len(values)
            if count == 0:
                continue

            t0 = t_now - (count * dt)
            results[ch_id] = SampleChunk(
                signal_id="",
                t0=t0,
                dt=dt,
                values=np.array(values, dtype=float),
                mode=ReadMode.BUFFERED,
                meta={"mode": "scan_buffered", "batch_len": count},
                rtt_ms=self._latest_rtt_ms()
            )

        return results

    def _drain_buffer_pairs(self, count: int) -> List[Tuple[float, float]]:
        collected = []
        remaining = count

        while remaining > 0:
            points_to_cap = self._buffer_capacity - self._read_cursor + 1
            chunk_size = min(remaining, points_to_cap)

            start = self._read_cursor
            end = self._read_cursor + chunk_size - 1

            # DOUBLE QUOTES for buffer name
            cmd = f':TRAC:DATA? {start},{end},"{self._buffer_name}",READ,CHAN'
            resp = self._query(cmd)

            tokens = self._parse_scpi_list(resp)

            if len(tokens) % 2 != 0:
                logger.error("%s SCPI Protocol Error: Odd number of tokens.", self._log_prefix)
                break

            for i in range(0, len(tokens), 2):
                collected.append((tokens[i], tokens[i+1]))

            read_count = len(tokens) // 2
            remaining -= read_count
            self._read_cursor = self._normalize_index(end + 1)

            if read_count < chunk_size:
                break

        return collected

    def _index_in_span(self, start: int, end: int, idx: int) -> bool:
        if self._buffer_capacity <= 0: return False
        if end >= start:
            return start <= idx <= end
        return idx >= start or idx <= end

    def _distance_forward(self, start: int, end: int) -> int:
        if self._buffer_capacity <= 0: return 0
        if end >= start:
            return end - start + 1
        return (self._buffer_capacity - start + 1) + end

    def _normalize_index(self, idx: int) -> int:
        if self._buffer_capacity <= 0: return 1
        val = (idx - 1) % self._buffer_capacity
        return val + 1

    def _parse_scpi_list(self, resp: str) -> List[float]:
        if not resp: return []
        try:
            return [float(x) for x in resp.split(",")]
        except ValueError:
            return []

    def _write(self, cmd: str) -> None:
        logger.debug("%s >> %s", self._log_prefix, cmd)
        self.session.write(cmd)

    def _query(self, cmd: str) -> str:
        logger.debug("%s ?? %s", self._log_prefix, cmd)
        resp = self.session.query(cmd)
        logger.debug("%s << %s", self._log_prefix, resp)
        return resp