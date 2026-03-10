from __future__ import annotations

import logging
import time
from typing import Any, Dict, List

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk
from src.drivers.schema import (
    DeviceGlobalConfigDefinition,
    DeviceSignalConfigDefinition,
    DriverParameter,
    ParameterOption,
)
from src.drivers.utils import normalize_dmm_options, resolve_mode

from .base import BaseReadDevice
from .registry import register_driver
from .session.base import InstrumentSession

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
    "DCI": ["AUTO", "0.00001", "0.0001", "0.001", "0.01", "0.1", "1.0", "10.0"],
    "ACI": ["AUTO", "0.0001", "0.001", "0.01", "0.1", "1.0", "10.0"],
    "2WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "4WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "FREQ": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "PER": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "TEMP": ["AUTO"],
    "CONT": ["AUTO"],
    "DIOD": ["AUTO"],
}

_NPLC_OPTIONS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]
_AUTZERO_OPTIONS = ["ON", "OFF", "ONCE"]

# Conservative upper bound for standard trace buffer
_MAX_TRACE_POINTS = 27000
_LOG_RESPONSE_PREVIEW_CHARS = 200

@register_driver("dmm7510")
class Dmm7510Driver(BaseReadDevice):
    """Driver for Keithley DMM7510 bench DMM (single channel)."""

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._channel_settings: Dict[str, ReadSettings] = {}
        self._config: Dict[str, Any] = {}
        self._mode: ReadMode | None = None
        self._sample_rate: float | None = None
        self._sample_count: int | None = None
        self._log_prefix = f"[{self.id}]"
        self._buffer_name = "defbuffer1"

        # Buffered timing state to avoid seams across batches
        self._buffer_started: bool = False          # Have we emitted first chunk yet?
        self._buffer_t0_next: float | None = None   # t0 for next chunk
        self._buffer_global_index: int = 0          # monotonically increasing sample index

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            idn = session.query("*IDN?").upper()
        except Exception:
            return False
        return "KEITHLEY" in idn and "DMM7510" in idn

    @classmethod
    def supports_web_ui(cls) -> bool:
        """DMM7510 supports web interface via HTTP."""
        return True

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        return {
            "channels": ["ch1"],
            "nplc": _NPLC_OPTIONS,
            "modes": _MEASUREMENT_MODES,
            "ranges": _RANGES_BY_FUNCTION,
            "defaults": {
                "nplc": 1.0,
                "mode": "DCV"
            }
        }

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        return DeviceGlobalConfigDefinition(parameters=[])

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        mode_options = [
            ParameterOption(label=name, value=name)
            for name in _MEASUREMENT_MODES.keys()
        ]
        mode_param = DriverParameter(
            name="mode",
            label="Mode",
            type="select",
            default="DCV",
            options=mode_options
        )

        # Define Range Parameter (dependent on mode)
        range_options_map = {}
        for func, ranges in _RANGES_BY_FUNCTION.items():
            range_options_map[func] = [
                ParameterOption(label=r, value=r) for r in ranges
            ]

        range_param = DriverParameter(
            name="range",
            label="Range",
            type="select",
            default="AUTO",
            dependency="mode",
            options_map=range_options_map
        )

        nplc_param = DriverParameter(
            name="nplc",
            label="NPLC",
            type="float",
            default=1.0,
            options=[ParameterOption(label=str(n), value=n) for n in _NPLC_OPTIONS],
            allow_custom=True
        )

        channels = ["ch1"]
        return DeviceSignalConfigDefinition(
            channels=channels,
            parameters=[mode_param, range_param, nplc_param]
        )

    def list_channels(self) -> List[str]:
        return ["ch1"]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if len(channel_settings) != 1:
            raise ValueError("DMM7510 currently exposes a single channel 'ch1'")

        signal_key, settings = next(iter(channel_settings.items()))
        channel_raw = settings.options.get("channel", signal_key)
        channel = str(channel_raw).strip().lower()
        if channel == "1":
            channel = "ch1"
        if channel != "ch1":
            raise ValueError("DMM7510 currently exposes a single channel 'ch1'")
        if settings.rate_hz <= 0:
            raise ValueError("rate_hz must be positive")

        mode = resolve_mode(settings.mode)
        batch_size = 1 if mode == ReadMode.SINGLE else max(1, settings.batch_size)

        normalized = ReadSettings(
            mode=mode,
            rate_hz=settings.rate_hz,
            batch_size=batch_size,
            options=dict(settings.options),
        )

        cfg = normalize_dmm_options(
            normalized,
            _MEASUREMENT_MODES,
            _RANGES_BY_FUNCTION,
            _NPLC_OPTIONS,
            _AUTZERO_OPTIONS
        )
        cfg["sample_rate"] = normalized.rate_hz
        cfg["digits"] = 6

        self._channel_settings = {"ch1": normalized}
        self._config = cfg
        self._mode = mode

        if mode == ReadMode.BUFFERED:
            self._sample_rate = float(cfg.get("sample_rate", normalized.rate_hz))
            if self._sample_rate <= 0:
                self._sample_rate = normalized.rate_hz
            self._sample_count = batch_size
        else:
            self._sample_rate = None
            self._sample_count = None


    def start_acquisition(self) -> None:
        if not self._channel_settings or self._mode is None:
            raise RuntimeError("No channels configured")

        # Reset instrument and internal timing state
        self._initialize_instrument()
        self._buffer_started = False
        self._buffer_t0_next = None
        self._buffer_global_index = 0

        if self._mode == ReadMode.BUFFERED:
            self._configure_buffered_mode()
        else:
            self._apply_standard_config()
            self._write(":FORM:ELEM READ")

    def _initialize_instrument(self) -> None:
        try:
            self._write(":ABOR")
            time.sleep(0.05)
        except Exception:
            logger.debug("%s init command failed", self._log_prefix)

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
            self._write(f":SENS:{func}:RANG {rng}")
        self._write(f":SENS:{func}:NPLC {cfg['nplc']}")
        self._write(f":SENS:{func}:AZER {cfg['autozero']}")
        self._write(f":SENS:{func}:DIG {cfg['digits']}")

    def _configure_buffered_mode(self) -> None:
        """
        Simple, *finite-batch* buffered mode using the built-in SimpleLoop
        trigger template:

            TRIG:LOAD "SimpleLoop", <sample_count>, <interval>, "<buffer>"

        After each batch, _read_buffered() clears the buffer and re-arms
        with :INIT. We then fix timestamp seams in software.
        """
        if self._sample_count is None:
            raise RuntimeError("Buffer configuration missing")

        cfg = self._config
        sample_count = self._sample_count
        buffer_points = int(cfg.get("buffer_points", sample_count))

        # Avoid insane configurations
        if buffer_points > _MAX_TRACE_POINTS:
            buffer_points = _MAX_TRACE_POINTS
        if buffer_points < sample_count:
            buffer_points = sample_count

        rate = max(self._channel_settings["ch1"].rate_hz, 1e-6)
        interval = 1.0 / rate

        self._apply_standard_config()

        # Trace buffer setup
        self._write(f":TRAC:CLE '{self._buffer_name}'")
        self._write(f":TRAC:POIN {buffer_points},'{self._buffer_name}'")
        self._write(":TRAC:FEED SENS")
        self._write(":TRAC:FEED:CONT NEXT")

        # Use the 'SimpleLoop' trigger model
        self._write(
            f':TRIG:LOAD "SimpleLoop", {sample_count}, {interval}, "{self._buffer_name}"'
        )

        # Start the trigger model (finite: sample_count readings per :INIT)
        self._write(":INIT")

        logger.info(
            "%s Buffered SimpleLoop: rate=%.3f Hz, batch=%d, buffer=%d",
            self._log_prefix,
            rate,
            sample_count,
            buffer_points,
        )

    def read(self) -> Dict[str, SampleChunk]:
        if self._mode == ReadMode.BUFFERED:
            return self._read_buffered()
        return self._read_single()

    def _read_single(self) -> Dict[str, SampleChunk]:
        resp = self._query(":READ?")
        value = self._parse_value(resp)
        chunk = SampleChunk(
            signal_id="",
            t0=time.time(),
            dt=None,
            values=np.array([value], dtype=float),
            mode=ReadMode.SINGLE,
            meta={"mode": "single"},
            rtt_ms=self._latest_rtt_ms(),
        )
        return {"ch1": chunk}

    def _read_buffered(self) -> Dict[str, SampleChunk]:
        """
        Poll the buffer. When at least sample_count readings are present,
        read exactly that many, clear the buffer, re-arm SimpleLoop with
        :INIT, and emit a chunk.

        IMPORTANT: We do *software-side* timebase stitching here so that
        there are no seams between chunks even if there is host/IO latency.
        """
        if self._sample_count is None or self._sample_rate is None:
            return {}

        # How many points are currently stored?
        try:
            resp = self._query(f":TRAC:ACT? '{self._buffer_name}'")
            points = int(float(resp))  # supports formats like "1.00E+01"
        except Exception as exc:
            logger.warning("%s Failed to query TRAC:ACT?: %s", self._log_prefix, exc)
            return {}

        # Not enough data yet to form a full batch
        if points < self._sample_count:
            return {}

        # Read exactly one batch worth of data
        resp = self._query(
            f":TRAC:DATA? 1, {self._sample_count}, '{self._buffer_name}'"
        )
        values = self._parse_list(resp)
        if not values:
            return {}

        # Clear buffer and re-arm SimpleLoop for the next batch
        self._write(f":TRAC:CLE '{self._buffer_name}'")
        self._write(":INIT")

        num = len(values)
        # Sanity clamp: if the instrument returned more than requested, trim
        if num > self._sample_count:
            values = values[: self._sample_count]
            num = self._sample_count

        # Ideal dt from requested rate (not from wall clock)
        dt = 1.0 / self._sample_rate

        # Seamless timestamp stitching:
        #   - First chunk: approximate based on "now"
        #   - Subsequent chunks: start exactly where the previous ended.
        if not self._buffer_started:
            end_time = time.time()
            # Align last sample to "now" and place others backwards
            # t_last = end_time
            # t0 = end_time - (num - 1) * dt
            t0 = end_time - (num - 1) * dt
            self._buffer_started = True
        else:
            # Continue exactly from where we left off
            if self._buffer_t0_next is None:
                # Fallback to "now" if something weird happened
                t0 = time.time()
            else:
                t0 = self._buffer_t0_next

        # Compute t0 for the *next* chunk
        self._buffer_t0_next = t0 + num * dt

        # Global index for this chunk (monotonic across run)
        start_index = self._buffer_global_index
        self._buffer_global_index += num

        chunk = SampleChunk(
            signal_id="",
            t0=t0,
            dt=dt,
            values=np.array(values, dtype=float),
            mode=ReadMode.BUFFERED,
            meta={
                "mode": "buffered_simpleloop",
                "batch_size": self._sample_count,
                "chunk_length": num,
                "first_global_index": start_index,
            },
            rtt_ms=self._latest_rtt_ms(),
        )
        return {"ch1": chunk}

    def stop_acquisition(self) -> None:
        try:
            self._write(":ABOR")
        except Exception:
            logger.debug("%s ABOR failed", self._log_prefix)

        # Reset timing state
        self._buffer_started = False
        self._buffer_t0_next = None
        self._buffer_global_index = 0

    def _parse_value(self, resp: str) -> float:
        try:
            return float(resp.strip().split(",")[0])
        except Exception:
            return float("nan")

    def _parse_list(self, resp: str) -> List[float]:
        parts = [p for p in resp.split(",") if p.strip()]
        values: List[float] = []
        for part in parts:
            try:
                values.append(float(part))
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
