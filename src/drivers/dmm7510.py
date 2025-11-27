from __future__ import annotations

from typing import Any, Dict, List

import logging
import numpy as np
import time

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

_NPLC_OPTIONS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]
_AUTZERO_OPTIONS = ["ON", "OFF", "ONCE"]


@register_driver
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

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            idn = session.query("*IDN?").upper()
        except Exception:
            return False
        return "KEITHLEY" in idn and "DMM7510" in idn

    def list_channels(self) -> List[str]:
        return ["ch1"]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if set(channel_settings.keys()) != {"ch1"}:
            raise ValueError("DMM7510 currently exposes a single channel 'ch1'")
        settings = channel_settings["ch1"]
        if settings.rate_hz <= 0:
            raise ValueError("rate_hz must be positive")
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
            self._sample_rate = cfg.get("sample_rate", 1000.0)
            self._sample_count = batch_size
        else:
            self._sample_rate = None
            self._sample_count = None

    def _normalize_options(self, settings: ReadSettings) -> Dict[str, Any]:
        opts = dict(settings.options)
        measurement_type = str(opts.get("measurement_type", "DCV")).upper()
        if measurement_type not in _MEASUREMENT_MODES:
            measurement_type = "DCV"
        func = _MEASUREMENT_MODES[measurement_type]
        digitizing_func = "VOLT" if "VOLT" in func else "CURR"
        rng = str(opts.get("range", "AUTO")).upper()
        nplc = float(opts.get("nplc", 1.0))
        if nplc not in _NPLC_OPTIONS:
            nplc = min(_NPLC_OPTIONS, key=lambda x: abs(x - nplc))
        autozero = str(opts.get("autozero", "ON")).upper()
        if autozero not in _AUTZERO_OPTIONS:
            autozero = "ON"
        digits = int(opts.get("digits", 7))
        sample_rate = float(opts.get("sample_rate", settings.rate_hz))
        sample_count = settings.batch_size
        return {
            "func": func,
            "digitizing_func": digitizing_func,
            "range": rng,
            "nplc": nplc,
            "autozero": autozero,
            "digits": digits,
            "sample_rate": sample_rate,
            "sample_count": sample_count,
        }

    def start_acquisition(self) -> None:
        if not self._channel_settings or self._mode is None:
            raise RuntimeError("No channels configured")

        # 1. Initialize logic fixed to remove TSP commands
        self._initialize_instrument()

        if self._mode == ReadMode.BUFFERED:
            self._configure_buffered_mode()
        else:
            self._apply_standard_config()
            self._write(":FORM:ELEM READ")

    def _initialize_instrument(self) -> None:
        # FIX: Removed 'ABORT' and 'SCRIPT:STOP' which cause -113 in SCPI mode
        # Only use standard SCPI abort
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
        cfg = self._config
        sample_count = cfg["sample_count"]
        # Ensure we don't divide by zero
        rate = max(self._channel_settings["ch1"].rate_hz, 1e-6)
        interval = 1.0 / rate

        self._apply_standard_config()

        # Clear buffer
        self._write(f":TRAC:CLE '{self._buffer_name}'")
        self._write(f":TRAC:POIN {sample_count},'{self._buffer_name}'")
        self._write(":TRAC:FEED SENS")
        self._write(":TRAC:FEED:CONT NEXT")

        # FIX: Use the 'SimpleLoop' macro.
        # This is the correct way to set up N samples at T interval on DMM7510.
        # Syntax: :TRIG:LOAD "SimpleLoop", <count>, <delay>, <buffer>
        self._write(f':TRIG:LOAD "SimpleLoop", {sample_count}, {interval}, "{self._buffer_name}"')

        # Start the trigger model
        self._write(":INIT")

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
        # Poll the number of readings actually in the buffer
        try:
            resp = self._query(f":TRAC:ACT? '{self._buffer_name}'")
            points = int(float(resp)) # float cast handles cases like 1.00E+01
        except Exception:
            return {}

        # If buffer isn't full yet (based on batch_size), return empty and wait for next poll
        if points < self._sample_count:
            return {}

        # Buffer is full, read data
        resp = self._query(
            f":TRAC:DATA? 1, {self._sample_count}, '{self._buffer_name}'"
        )
        values = self._parse_list(resp)

        if not values:
            return {}

        # Clear buffer to reset indices
        self._write(f":TRAC:CLE '{self._buffer_name}'")

        # FIX: Re-Arm the trigger model for the NEXT batch
        # The SimpleLoop stops (goes to IDLE) after count is reached.
        # We must restart it to keep measuring.
        self._write(":INIT")

        dt = 1.0 / (self._sample_rate or self._channel_settings["ch1"].rate_hz)
        t0 = time.time() - len(values) * dt

        chunk = SampleChunk(
            signal_id="",
            t0=t0,
            dt=dt,
            values=np.array(values, dtype=float),
            mode=ReadMode.BUFFERED,
            meta={"mode": "buffered"},
        )
        return {"ch1": chunk}

    def stop_acquisition(self) -> None:
        try:
            self._write(":ABOR")
        except Exception:
            logger.debug("%s ABOR failed", self._log_prefix)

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