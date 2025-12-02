from __future__ import annotations

from typing import Any, Dict, List
import logging
import numpy as np
import time
import math

from src.core.models import ReadMode, ReadSettings, SampleChunk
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

# Optional simple range validation – you can drop or extend this if you like.
_RANGES_BY_FUNCTION: Dict[str, List[str]] = {
    "DCV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "1000.0"],
    "ACV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "DCI": ["AUTO", "10E-6", "100E-6", "1E-3", "10E-3", "100E-3", "1.0", "3.0"],
    "ACI": ["AUTO", "100E-6", "1E-3", "10E-3", "100E-3", "1.0", "3.0"],
    "2WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "4WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000"],
    "FREQ": ["AUTO", "100", "1000", "10000", "100000", "1000000"],
    "TEMP": ["AUTO"],
}

_NPLC_OPTIONS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]
_AUTZERO_OPTIONS = ["ON", "OFF", "ONCE"]

# Conservative cap for TRAC:POIN (6500 can do much more, but this keeps us safe)
_MAX_TRACE_POINTS = 27000


@register_driver
class Dmm6500Driver(BaseReadDevice):
    """
    Driver for Keithley DMM6500 (single-channel abstraction).

    Buffered mode semantics are the same as the working DMM7510 driver:

      - use a finite SimpleLoop trigger model
      - acquire exactly `batch_size` samples into defbuffer1
      - when the buffer is full, read them all, clear buffer, and re-INIT
      - repeat indefinitely

    This gives contiguous indices 0..batch_size-1 per chunk with no
    intra-chunk gaps. The only "jitter" is between chunks, which your
    acquisition stack already handles.
    """

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._channel_settings: Dict[str, ReadSettings] = {}
        self._config: Dict[str, Any] = {}
        self._mode: ReadMode | None = None

        self._sample_rate: float | None = None
        self._sample_count: int | None = None

        self._log_prefix = f"[{self.id}]"
        self._buffer_name = "defbuffer1"

    # -------------------------------------------------------------------------
    # Detection
    # -------------------------------------------------------------------------

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            idn = session.query("*IDN?").upper()
        except Exception:
            return False
        return "KEITHLEY" in idn and "DMM6500" in idn

    # -------------------------------------------------------------------------
    # Channels & configuration
    # -------------------------------------------------------------------------

    def list_channels(self) -> List[str]:
        # We expose a single logical channel
        return ["ch1"]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if set(channel_settings.keys()) != {"ch1"}:
            raise ValueError("DMM6500 currently exposes a single channel 'ch1'")

        settings = channel_settings["ch1"]
        if settings.rate_hz <= 0:
            raise ValueError("rate_hz must be positive")

        # Normalize batch size: at least 1, exactly what user requested
        batch_size = 1 if settings.mode == ReadMode.SINGLE else max(1, settings.batch_size)

        normalized = ReadSettings(
            mode=settings.mode,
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
        else:
            self._sample_rate = None
            self._sample_count = None

    def _normalize_options(self, settings: ReadSettings) -> Dict[str, Any]:
        opts = dict(settings.options)

        # Measurement type → SCPI function
        measurement_type = str(opts.get("measurement_type", "DCV")).upper()
        if measurement_type not in _MEASUREMENT_MODES:
            measurement_type = "DCV"
        func = _MEASUREMENT_MODES[measurement_type]

        # Range validation against the simple range table above
        ranges = _RANGES_BY_FUNCTION.get(measurement_type, ["AUTO"])
        rng = str(opts.get("range", "AUTO")).upper()
        # Normalize numeric ranges to canonical strings used in the table
        if rng != "AUTO":
            try:
                # normalize like "10", "10.0", etc.
                rng_val = float(rng)
                # find closest match by value
                numeric_options = [float(r) for r in ranges if r != "AUTO"]
                closest = min(numeric_options, key=lambda x: abs(x - rng_val)) if numeric_options else None
                rng = str(closest) if closest is not None else "AUTO"
            except Exception:
                rng = "AUTO"
        if rng not in ranges:
            rng = "AUTO"

        # NPLC (snap to closest supported value)
        nplc = float(opts.get("nplc", 1.0))
        if nplc not in _NPLC_OPTIONS:
            nplc = min(_NPLC_OPTIONS, key=lambda x: abs(x - nplc))

        # Autozero
        autozero = str(opts.get("autozero", "ON")).upper()
        if autozero not in _AUTZERO_OPTIONS:
            autozero = "ON"

        # Resolution digits: 6.5-digit class, so 6 or 7 is sensible.
        digits = int(opts.get("digits", 6))

        # Sample rate (Hz) used both for timestamps and SimpleLoop delay
        sample_rate = float(opts.get("sample_rate", settings.rate_hz))
        if sample_rate <= 0:
            sample_rate = settings.rate_hz

        sample_count = settings.batch_size

        # Optionally allow override for buffer_points (keep finite per batch)
        buffer_points_opt = opts.get("buffer_points")
        if buffer_points_opt is not None:
            buffer_points = max(sample_count, int(buffer_points_opt))
        else:
            buffer_points = sample_count

        if buffer_points > _MAX_TRACE_POINTS:
            buffer_points = _MAX_TRACE_POINTS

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
        }

    # -------------------------------------------------------------------------
    # Acquisition lifecycle
    # -------------------------------------------------------------------------

    def start_acquisition(self) -> None:
        if not self._channel_settings or self._mode is None:
            raise RuntimeError("No channels configured")

        # Reset instrument + clear status
        self._initialize_instrument()

        if self._mode == ReadMode.BUFFERED:
            self._configure_buffered_mode()
        else:
            # Single-shot mode
            self._apply_standard_config()
            self._write(":FORM:ELEM READ")

    def _initialize_instrument(self) -> None:
        # Pure SCPI abort; do not send TSP commands here.
        try:
            self._write(":ABOR")
            time.sleep(0.05)
        except Exception:
            logger.debug("%s init ABOR failed", self._log_prefix)

        self._write("*RST")
        self._write("*CLS")
        # Allow reset to settle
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

        # Guard NPLC in case some functions don't support it
        try:
            self._write(f":SENS:{func}:NPLC {cfg['nplc']}")
        except Exception:
            logger.debug("%s NPLC not supported for func %s", self._log_prefix, func)

        self._write(f":SENS:{func}:AZER {cfg['autozero']}")
        try:
            self._write(f":SENS:{func}:DIG {cfg['digits']}")
        except Exception:
            # DIG is not critical; DMM6500 may ignore or not support it for some funcs
            logger.debug("%s DIG not supported for func %s", self._log_prefix, func)

    def _configure_buffered_mode(self) -> None:
        """
        Configure a finite SimpleLoop trigger model that fills defbuffer1 with
        exactly `sample_count` readings at the requested rate, then stops.

        Pattern mirrors the working DMM7510 implementation:

          - TRAC:CLE / TRAC:POIN / TRAC:FEED SENS / TRAC:FEED:CONT NEXT
          - TRIG:LOAD \"SimpleLoop\", sample_count, interval, \"defbuffer1\"
          - INIT

        After each batch, read() will:
          - read TRAC:DATA? 1,sample_count
          - TRAC:CLE
          - INIT  (re-arm same trigger model)
        """
        cfg = self._config
        sample_count = int(cfg["sample_count"])
        buffer_points = int(cfg["buffer_points"])

        if sample_count <= 0:
            raise ValueError("sample_count must be positive in buffered mode")

        if buffer_points < sample_count:
            buffer_points = sample_count

        if buffer_points > _MAX_TRACE_POINTS:
            raise ValueError(
                f"Requested buffer_points {buffer_points} exceeds DMM6500 limit of {_MAX_TRACE_POINTS} points"
            )

        # Guard against silly rates
        rate = max(self._channel_settings["ch1"].rate_hz, 1e-6)
        interval = 1.0 / rate

        self._apply_standard_config()

        # Configure trace buffer
        self._write(f":TRAC:CLE '{self._buffer_name}'")
        self._write(f":TRAC:POIN {buffer_points},'{self._buffer_name}'")
        self._write(":TRAC:FEED SENS")
        self._write(":TRAC:FEED:CONT NEXT")

        # SimpleLoop trigger model
        # DMM6500 SCPI examples show TRIG:LOAD \"SimpleLoop\", N, delay is supported.
        self._write(
            f':TRIG:LOAD "SimpleLoop", {sample_count}, {interval}, "{self._buffer_name}"'
        )

        # Start the trigger model
        self._write(":INIT")

    # -------------------------------------------------------------------------
    # Read API
    # -------------------------------------------------------------------------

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
        )
        return {"ch1": chunk}

    def _read_buffered(self) -> Dict[str, SampleChunk]:
        """
        Poll the active point count in defbuffer1. When at least sample_count
        readings are available, pull exactly that many, clear the buffer, and
        re-INIT the SimpleLoop model.

        This yields clean, fixed-length chunks and avoids the 99→0 index "seam"
        you saw when using a continuously growing buffer.
        """
        if self._sample_count is None:
            return {}

        # How many readings currently in defbuffer1?
        try:
            resp = self._query(f":TRAC:ACT? '{self._buffer_name}'")
            points = int(float(resp))  # handles "1.00E+01" style
        except Exception:
            return {}

        if points < self._sample_count:
            # Not enough yet for a full batch
            return {}

        # Fetch exactly sample_count values from the front of the buffer
        resp = self._query(
            f":TRAC:DATA? 1, {self._sample_count}, '{self._buffer_name}'"
        )
        values = self._parse_list(resp)
        if not values:
            return {}

        # Clear buffer for next batch
        self._write(f":TRAC:CLE '{self._buffer_name}'")

        # Re-arm the SimpleLoop trigger model (it stops after the count)
        self._write(":INIT")

        # Timestamping: assume uniform spacing at configured rate
        dt = 1.0 / (self._sample_rate or self._channel_settings["ch1"].rate_hz)
        # Align t0 so that last sample is very close to "now"
        t0 = time.time() - len(values) * dt

        chunk = SampleChunk(
            signal_id="",
            t0=t0,
            dt=dt,
            values=np.array(values, dtype=float),
            mode=ReadMode.BUFFERED,
            meta={"mode": "buffered_simple_loop"},
        )
        return {"ch1": chunk}

    def stop_acquisition(self) -> None:
        try:
            self._write(":ABOR")
        except Exception:
            logger.debug("%s ABOR failed", self._log_prefix)

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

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
        logger.info("%s << %s", self._log_prefix, resp)
        return resp
