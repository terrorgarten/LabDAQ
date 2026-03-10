from __future__ import annotations

import logging
import math
import time
from typing import Any, Dict, List

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk
from src.drivers.schema import DeviceSignalConfigDefinition, DriverParameter, ParameterOption

from .base import BaseReadDevice
from .registry import register_driver
from .session.base import InstrumentSession
from .session.exceptions import SessionError

logger = logging.getLogger(__name__)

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

_NPLC_OPTIONS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 20.0]
_AUTZERO_OPTIONS = ["ON", "OFF", "ONCE"]

_MAX_TRACE_POINTS = 1000000
_DEFAULT_BUFFER_MULTIPLIER = 5
_POWER_LINE_FREQ = 60.0
_LOG_RESPONSE_PREVIEW_CHARS = 200


@register_driver("dmm6500")
class Dmm6500Driver(BaseReadDevice):
    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._channel_settings: Dict[str, ReadSettings] = {}
        self._config: Dict[str, Any] = {}
        self._mode: ReadMode | None = None

        self._sample_rate: float | None = None
        self._sample_count: int | None = None

        self._log_prefix = f"[{self.id}]"

        self._buffer_name = "defbuffer1"
        self._buffer_size = 0
        self._read_cursor = 0
        self._min_chunk_points = 0

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            session.write(":ABOR")
            time.sleep(0.05)
            session.write("*CLS")
            time.sleep(0.05)
            idn = session.query("*IDN?").upper()
        except Exception:
            return False
        return "KEITHLEY" in idn and "DMM6500" in idn

    @classmethod
    def supports_web_ui(cls) -> bool:
        """DMM6500 supports web interface via HTTP."""
        return True

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        return {
            "channels": ["ch1"],
            "nplc": _NPLC_OPTIONS,
            "modes": _MEASUREMENT_MODES,
            "ranges": _RANGES_BY_FUNCTION,
            "defaults": {"nplc": 1.0, "mode": "DCV"},
        }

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
        # Map ranges: _RANGES_BY_FUNCTION keys match mode values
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
            type="float",  # using float so we have min/max/step if needed, though NPLC is discrete usually we allow selection
            # But the UI showed a combo box for NPLC choices.
            # So maybe we should use 'select' type for NPLC if we want specific values?
            # Existing UI config_editor.py uses QComboBox for NPLC populated from list.
            # So let's use 'select' type for NPLC here too.
            default=1.0,
            options=[ParameterOption(label=str(n), value=n) for n in _NPLC_OPTIONS],
            allow_custom=True,  # Allow custom NPLC? Usually yes.
        )
        # Wait, allow_custom=True acts as a combo box with edit.
        # But if type="float", generally implies a SpinBox.
        # Let's check schema. type="select" with allow_custom=True is good for "Pick 1.0 or type 1.23".

        channels = ["ch1"]

        return DeviceSignalConfigDefinition(
            channels=channels, parameters=[mode_param, range_param, nplc_param]
        )

    @classmethod
    def validate_signal_configuration(
        cls, settings: ReadSettings, channel: str | None = None
    ) -> None:
        # Custom validation logic for ch1 check
        if channel and channel != "ch1":
            raise ValueError(f"Invalid channel '{channel}'. Only 'ch1' is supported.")

        # Use Base Validation for Schema checks (Ranges, Modes, NPLC)
        super().validate_signal_configuration(settings, channel)

    def validate_configuration(self, settings: ReadSettings, channel: str | None = None) -> None:
        if settings.options.get("mode") not in _MEASUREMENT_MODES:
            raise ValueError(f"Invalid mode: {settings.options.get('mode')}")
        if channel and channel != "ch1":
            raise ValueError(f"Invalid channel '{channel}'. Only 'ch1' is supported.")
        # Add more validation if needed

    def list_channels(self) -> List[str]:
        return ["ch1"]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if len(channel_settings) != 1:
            raise ValueError(
                "DMM6500 only supports a single configured signal mapped to channel 'ch1'"
            )

        signal_key, settings = next(iter(channel_settings.items()))
        channel_raw = settings.options.get("channel", signal_key)
        channel = str(channel_raw).strip().lower()
        if channel == "1":
            channel = "ch1"
        if channel != "ch1":
            raise ValueError("DMM6500 only supports single channel 'ch1'")
        if settings.rate_hz <= 0:
            raise ValueError("rate_hz must be positive")

        # Robust Mode Detection
        raw_mode = settings.mode
        if isinstance(raw_mode, ReadMode):
            mode = raw_mode
        else:
            mode_str = str(raw_mode).lower().strip()
            if "buf" in mode_str:
                mode = ReadMode.BUFFERED
            else:
                mode = ReadMode.SINGLE

        batch_size = 1 if mode == ReadMode.SINGLE else max(1, settings.batch_size)

        normalized = ReadSettings(
            mode=mode,
            rate_hz=settings.rate_hz,
            batch_size=batch_size,
            options=dict(settings.options),
        )
        cfg = self._normalize_options(normalized)

        self._channel_settings = {"ch1": normalized}
        self._config = cfg
        self._mode = normalized.mode

        if normalized.mode == ReadMode.BUFFERED:
            self._sample_rate = cfg.get("sample_rate", normalized.rate_hz)
            self._sample_count = batch_size
            self._validate_buffered_rate(self._sample_rate, cfg["nplc"])
        else:
            self._validate_single_rate(normalized.rate_hz, cfg["nplc"])
            self._sample_rate = None
            self._sample_count = None

    def _normalize_options(self, settings: ReadSettings) -> Dict[str, Any]:
        opts = dict(settings.options)

        # Logic adapted to match DAQ6510 robust detection
        m_type_input = opts.get("mode") or opts.get("measurement_type", "DCV")

        friendly_mode = "DCV"
        func = "VOLT:DC"

        if str(m_type_input).upper() in _MEASUREMENT_MODES:
            friendly_mode = str(m_type_input).upper()
            func = _MEASUREMENT_MODES[friendly_mode]
        else:
            # Reverse lookup for SCPI
            for k, v in _MEASUREMENT_MODES.items():
                if v == m_type_input:
                    friendly_mode = k
                    func = v
                    break

        measurement_type = friendly_mode

        ranges = _RANGES_BY_FUNCTION.get(measurement_type, ["AUTO"])
        rng = str(opts.get("range", "AUTO")).upper()
        if rng not in ranges:
            rng = "AUTO"

        try:
            nplc = float(opts.get("nplc", 1.0))
            if nplc not in _NPLC_OPTIONS:
                nplc = min(_NPLC_OPTIONS, key=lambda x: abs(x - nplc))
        except Exception:
            nplc = 1.0

        autozero = str(opts.get("autozero", "OFF")).upper()
        if autozero not in _AUTZERO_OPTIONS:
            autozero = "OFF"

        digits = int(opts.get("digits", 6))
        digits = max(4, min(6, digits))

        sample_rate = float(opts.get("sample_rate", settings.rate_hz))
        sample_count = settings.batch_size

        buffer_points_opt = opts.get("buffer_points")
        buffer_seconds_opt = float(opts.get("buffer_seconds", 0) or 0.0)
        buffer_multiplier = float(opts.get("buffer_multiplier", _DEFAULT_BUFFER_MULTIPLIER))

        if buffer_points_opt is not None:
            buffer_points = max(sample_count, int(buffer_points_opt))
        elif buffer_seconds_opt > 0:
            buffer_points = max(sample_count, int(math.ceil(sample_rate * buffer_seconds_opt)))
        else:
            buffer_points = max(sample_count, int(math.ceil(sample_count * buffer_multiplier)))

        buffer_points = min(buffer_points, _MAX_TRACE_POINTS)
        read_chunk_points = sample_count

        return {
            "measurement_type": measurement_type,
            "func": func,
            "range": rng,
            "nplc": nplc,
            "autozero": autozero,
            "digits": digits,
            "sample_rate": sample_rate,
            "sample_count": sample_count,
            "buffer_points": buffer_points,
            "read_chunk_points": read_chunk_points,
        }

    def _validate_single_rate(self, rate_hz: float, nplc: float) -> None:
        measurement_time = (nplc / _POWER_LINE_FREQ) + 0.0005
        max_rate = 1.0 / measurement_time
        if rate_hz > max_rate:
            logger.warning(
                "%s Requested rate %.2f Hz exceeds maximum achievable rate %.2f Hz for NPLC=%.2f in SINGLE mode",
                self._log_prefix,
                rate_hz,
                max_rate,
                nplc,
            )

    def _validate_buffered_rate(self, rate_hz: float, nplc: float) -> None:
        measurement_time = (nplc / _POWER_LINE_FREQ) + 0.0002
        max_rate = 1.0 / measurement_time
        if rate_hz > max_rate:
            raise ValueError(
                f"Requested rate {rate_hz} Hz exceeds maximum {max_rate:.1f} Hz for NPLC={nplc}."
            )

    def start_acquisition(self) -> None:
        if not self._channel_settings or self._mode is None:
            raise RuntimeError("No channels configured")

        self._initialize_instrument()
        self._read_cursor = 0
        self._buffer_size = 0
        self._min_chunk_points = 0

        if self._mode == ReadMode.BUFFERED:
            self._configure_continuous_buffered_mode()
        else:
            self._apply_standard_config()

    def _initialize_instrument(self) -> None:
        try:
            self._write(":ABOR")
            time.sleep(0.05)
        except SessionError as exc:
            # Best-effort: instrument may already be idle or abort may not be accepted yet.
            logger.debug("%s ABOR failed during init: %s", self._log_prefix, exc)
        self._write("*RST")
        self._write("*CLS")
        time.sleep(0.2)

    def _apply_standard_config(self) -> None:
        cfg = self._config
        func = cfg["func"]
        rng = cfg["range"]

        self._write(f":SENS:FUNC '{func}'")

        if rng == "AUTO":
            self._write(f":SENS:{func}:RANG:AUTO ON")
        else:
            self._write(f":SENS:{func}:RANG:AUTO OFF")
            self._write(f":SENS:{func}:RANG {rng}")

        self._write(f":SENS:{func}:NPLC {cfg['nplc']}")
        self._write(f":SENS:{func}:AZER {cfg['autozero']}")

    def _configure_continuous_buffered_mode(self) -> None:
        cfg = self._config
        batch_size = int(cfg["sample_count"])
        buffer_size = int(cfg["buffer_points"])
        rate_hz = float(cfg["sample_rate"])

        if batch_size > _MAX_TRACE_POINTS:
            raise ValueError(f"batch_size {batch_size} exceeds limit {_MAX_TRACE_POINTS}")
        if buffer_size > _MAX_TRACE_POINTS:
            raise ValueError(f"buffer_points {buffer_size} exceeds limit {_MAX_TRACE_POINTS}")
        if buffer_size < batch_size:
            raise ValueError("buffer_points must be >= batch_size")

        self._buffer_size = buffer_size
        self._min_chunk_points = batch_size
        self._read_cursor = 0

        # 1. Apply Measurement Settings
        self._apply_standard_config()

        # 2. Configure Buffer (Circular)
        # Fix: Order is <Size>, "<Name>" for POIN
        self._write(f':TRAC:CLE "{self._buffer_name}"')
        self._write(f':TRAC:POIN {buffer_size}, "{self._buffer_name}"')
        # Fix: Order is <Mode>, "<Name>" for FILL:MODE
        self._write(f':TRAC:FILL:MODE CONT, "{self._buffer_name}"')

        # 3. Configure Trigger Model for Exact Timing (Using Delay Block)
        period_s = 1.0 / rate_hz

        # Block 1: Clear Buffer
        self._write(f':TRIG:BLOC:BUFF:CLE 1, "{self._buffer_name}"')

        # Block 2: Measure ONE reading into buffer
        self._write(f':TRIG:BLOC:MEAS 2, "{self._buffer_name}"')

        # Block 3: Delay (Pacing)
        # This replaces the complex TIMER subsystem which was causing syntax errors
        self._write(f":TRIG:BLOC:DEL:CONS 3, {period_s:.6f}")

        # Block 4: Loop Always back to Block 2
        self._write(":TRIG:BLOC:BRAN:ALW 4, 2")

        # 4. Start Acquisition
        self._write(":INIT")

        time.sleep(0.1)
        self._ensure_trigger_running()

        logger.info(
            "%s Configured buffered mode: rate=%.2f Hz, batch=%d, buffer=%d, nplc=%.2f",
            self._log_prefix,
            rate_hz,
            batch_size,
            buffer_size,
            cfg["nplc"],
        )

    def _ensure_trigger_running(self) -> None:
        try:
            state = self._query(":TRIG:STAT?")
            if "IDLE" in state:
                logger.warning(
                    "%s Trigger model is IDLE immediately after start. Check configuration.",
                    self._log_prefix,
                )
        except SessionError as exc:
            logger.debug("%s Unable to query trigger state: %s", self._log_prefix, exc)

    def read(self) -> Dict[str, SampleChunk]:
        if self._mode == ReadMode.BUFFERED:
            return self._read_buffered_continuous()
        return self._read_single()

    def _read_single(self) -> Dict[str, SampleChunk]:
        start_time = time.time()
        cfg = self._config
        func = cfg["func"]
        resp = self._query(f":MEAS:{func}?")
        value = self._parse_value(resp)

        chunk = SampleChunk(
            signal_id="",
            t0=start_time,
            dt=None,
            values=np.array([value], dtype=float),
            mode=ReadMode.SINGLE,
            meta={"mode": "single"},
            rtt_ms=self._latest_rtt_ms(),
        )
        return {"ch1": chunk}

    def _read_buffered_continuous(self) -> Dict[str, SampleChunk]:
        if self._buffer_size <= 0:
            return {}

        try:
            # Check where the buffer is currently written
            buffer_end_str = self._query(f':TRAC:ACT:END? "{self._buffer_name}"')
            buffer_end = int(float(buffer_end_str))

            if buffer_end == 0:
                return {}
        except Exception as e:
            logger.warning("%s Failed to query buffer status: %s", self._log_prefix, e)
            return {}

        if self._read_cursor == 0:
            start_str = self._query(f':TRAC:ACT:STAR? "{self._buffer_name}"')
            self._read_cursor = int(float(start_str))

        buffer_start_str = self._query(f':TRAC:ACT:STAR? "{self._buffer_name}"')
        buffer_start = int(float(buffer_start_str))

        if not self._index_in_span(buffer_start, buffer_end, self._read_cursor):
            logger.warning(
                "%s Read cursor %d overwritten (buffer=[%d:%d]), syncing to start",
                self._log_prefix,
                self._read_cursor,
                buffer_start,
                buffer_end,
            )
            self._read_cursor = buffer_start

        available = self._distance_forward(self._read_cursor, buffer_end)

        # STRICT BATCHING: Return NOTHING until we have full batch size available
        if available < self._min_chunk_points:
            return {}

        # If we have enough, read exactly 'min_chunk_points' (which is batch_size)
        points_to_read = self._min_chunk_points
        values = self._drain_buffer(points_to_read)

        if not values:
            return {}

        dt = 1.0 / (self._sample_rate or 1.0)
        t0 = time.time() - (len(values) * dt)

        chunk = SampleChunk(
            signal_id="",
            t0=t0,
            dt=dt,
            values=np.array(values, dtype=float),
            mode=ReadMode.BUFFERED,
            meta={
                "mode": "buffered_continuous",
                "chunk_length": len(values),
            },
            rtt_ms=self._latest_rtt_ms(),
        )

        return {"ch1": chunk}

    def stop_acquisition(self) -> None:
        try:
            self._write(":ABOR")
            self._write(f':TRAC:CLE "{self._buffer_name}"')
        except Exception:
            logger.debug("%s ABOR failed", self._log_prefix)

        self._read_cursor = 0
        self._buffer_size = 0

    def _distance_forward(self, start: int, end: int) -> int:
        if self._buffer_size <= 0:
            return 0
        if end >= start:
            return end - start + 1
        else:
            return (self._buffer_size - start + 1) + end

    def _index_in_span(self, span_start: int, span_end: int, idx: int) -> bool:
        if self._buffer_size <= 0:
            return False
        if span_end >= span_start:
            return span_start <= idx <= span_end
        else:
            return idx >= span_start or idx <= span_end

    def _normalize_index(self, idx: int) -> int:
        if self._buffer_size <= 0:
            return idx
        val = (idx - 1) % self._buffer_size
        return val + 1

    def _drain_buffer(self, count: int) -> List[float]:
        collected: List[float] = []
        remaining = count
        cursor = self._read_cursor

        while remaining > 0:
            points_to_end = self._buffer_size - cursor + 1
            chunk_size = min(remaining, points_to_end)

            start_idx = cursor
            end_idx = cursor + chunk_size - 1

            try:
                # Use DOUBLE QUOTES
                resp = self._query(f':TRAC:DATA? {start_idx},{end_idx},"{self._buffer_name}",READ')
                chunk_vals = self._parse_list(resp)

                if len(chunk_vals) != chunk_size:
                    logger.warning("%s Buffer read mismatch", self._log_prefix)
                    collected.extend(chunk_vals)
                    cursor = self._normalize_index(cursor + len(chunk_vals))
                    break

                collected.extend(chunk_vals)
                remaining -= chunk_size
                cursor = self._normalize_index(cursor + chunk_size)

            except Exception as e:
                logger.error("%s Error reading buffer: %s", self._log_prefix, e)
                break

        self._read_cursor = cursor
        return collected

    def _parse_value(self, resp: str) -> float:
        try:
            # Check for common SCPI error strings that might be returned as data
            if "FAILURE" in resp or "error" in resp.lower():
                logger.error(
                    "%s Device returned error string instead of data: %s", self._log_prefix, resp
                )
                raise RuntimeError(f"Device returned error: {resp}")
            return float(resp.strip().split(",")[0])
        except ValueError:
            return float("nan")

    def _parse_list(self, resp: str) -> List[float]:
        if not resp:
            return []
        # Check for error strings in bulk data
        if "FAILURE" in resp or "error" in resp.lower():
            logger.error("%s Device returned error string in list data: %s", self._log_prefix, resp)
            raise RuntimeError(f"Device returned error: {resp}")

        parts = resp.split(",")
        values: List[float] = []
        for part in parts:
            p = part.strip()
            if not p:
                continue
            try:
                values.append(float(p))
            except Exception:
                continue
        return values

    def _write(self, cmd: str) -> None:
        logger.info("%s >> %s", self._log_prefix, cmd)
        self.session.write(cmd)

    def _query(self, cmd: str) -> str:
        logger.info("%s ?? %s", self._log_prefix, cmd)
        resp = self.session.query(cmd)
        preview = resp.strip()
        if len(preview) > _LOG_RESPONSE_PREVIEW_CHARS:
            preview = f"{preview[:_LOG_RESPONSE_PREVIEW_CHARS]}... [len={len(resp)}]"
        logger.info("%s << %s", self._log_prefix, preview)
        return resp
