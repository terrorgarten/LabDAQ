from __future__ import annotations

from typing import Any, Dict, List

import numpy as np
import time

from src.core.models import ReadMode, ReadSettings, SampleChunk
from .base import BaseReadDevice
from .registry import register_driver
from .session.base import InstrumentSession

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

# Simplified ranges for validation, derived from your JSON example
_RANGES_BY_FUNCTION: Dict[str, List[str]] = {
    "DCV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "1000.0"],
    "ACV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "DCI": ["AUTO", "10e-6", "100e-6", "1e-3", "10e-3", "100e-3", "1.0", "3.0"],
    "ACI": ["AUTO", "100e-6", "1e-3", "10e-3", "100e-3", "1.0", "3.0"],
    "2WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "4WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000"],
    "FREQ": ["AUTO", "100", "1000", "10000", "100000", "1000000"],
    "TEMP": ["AUTO"],
}

_NPLC_OPTIONS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]

_AUTZERO_OPTIONS = ["ON", "OFF", "ONCE"]


@register_driver
class Dmm6500Driver(BaseReadDevice):
    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._channel_settings: Dict[str, ReadSettings] = {}
        self._config_by_channel: Dict[str, Dict[str, Any]] = {}
        self._rate_hz: float | None = None

    # ---- Detection --------------------------------------------------------

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            idn = session.query("*IDN?").upper()
        except Exception:
            return False
        return "KEITHLEY" in idn and "DMM6500" in idn

    # ---- Channels & plan construction ------------------------------------

    def list_channels(self) -> List[str]:
        return ["ch1"]

    def _normalize_options(self, settings: ReadSettings) -> Dict[str, Any]:
        opts = dict(settings.options)

        measurement_type = str(opts.get("measurement_type", "DCV")).upper()
        if measurement_type not in _MEASUREMENT_MODES:
            measurement_type = "DCV"

        func = _MEASUREMENT_MODES[measurement_type]

        # Range
        ranges = _RANGES_BY_FUNCTION.get(measurement_type, ["AUTO"])
        rng = str(opts.get("range", "AUTO")).upper()
        if rng not in ranges:
            rng = "AUTO"

        # NPLC
        nplc = float(opts.get("nplc", 1.0))
        if nplc not in _NPLC_OPTIONS:
            # clamp to nearest allowed
            nplc = min(_NPLC_OPTIONS, key=lambda x: abs(x - nplc))

        # Autozero
        autozero = str(opts.get("autozero", "ON")).upper()
        if autozero not in _AUTZERO_OPTIONS:
            autozero = "ON"

        # Temperature type (only meaningful for TEMP)
        temp_type = str(opts.get("temperature_type", "TC_K")).upper()

        norm = {
            "measurement_type": measurement_type,
            "func": func,
            "range": rng,
            "nplc": nplc,
            "autozero": autozero,
            "temperature_type": temp_type,
        }
        return norm

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if not channel_settings:
            raise ValueError("At least one channel must be configured")
        if set(channel_settings) != {"ch1"}:
            raise ValueError("DMM6500 currently exposes a single channel 'ch1'")

        normalized: Dict[str, ReadSettings] = {}
        normalized_configs: Dict[str, Dict[str, Any]] = {}

        for channel_id, settings in channel_settings.items():
            if channel_id not in self.list_channels():
                raise ValueError(f"Unknown channel {channel_id}")
            if settings.rate_hz <= 0:
                raise ValueError("rate_hz must be positive")

            batch_size = 1 if settings.mode == ReadMode.SINGLE else max(1, settings.batch_size)
            normalized_settings = ReadSettings(
                mode=settings.mode,
                rate_hz=settings.rate_hz,
                batch_size=batch_size,
                options=dict(settings.options),
            )
            normalized[channel_id] = normalized_settings
            normalized_configs[channel_id] = self._normalize_options(normalized_settings)

        self._channel_settings = normalized
        self._config_by_channel = normalized_configs
        self._rate_hz = normalized["ch1"].rate_hz

    # ---- Acquisition lifecycle -------------------------------------------

    def start_acquisition(self) -> None:
        if "ch1" not in self._channel_settings:
            raise RuntimeError("No channels configured")

        cfg = self._config_by_channel["ch1"]
        settings = self._channel_settings["ch1"]
        func = cfg["func"]
        rng = cfg["range"]
        nplc = cfg["nplc"]
        autozero = cfg["autozero"]

        self.session.write("*RST")
        self.session.write("*CLS")
        self.session.write(f"SENS:FUNC '{func}'")
        if rng == "AUTO":
            self.session.write(f"SENS:{func}:RANG:AUTO ON")
        else:
            self.session.write(f"SENS:{func}:RANG {rng}")
        try:
            self.session.write(f"SENS:{func}:NPLC {nplc}")
        except Exception:
            pass
        self.session.write(f"SENS:{func}:AZER {autozero}")
        self.session.write("FORM:ELEM READ")

        if settings.mode == ReadMode.BUFFERED:
            points = settings.batch_size
            interval = 1.0 / settings.rate_hz
            self.session.write("TRAC:CLE 'defbuffer1'")
            self.session.write(f"TRAC:POIN {points}, 'defbuffer1'")
            self.session.write(f"SAMP:COUN {points}")
            self.session.write(f"TRIG:TIM {interval}")
            self.session.write("TRIG:SOUR TIM")
        else:
            self.session.write("TRAC:CLE 'defbuffer1'")
            self.session.write("TRIG:SOUR IMM")
            self.session.write("SAMP:COUN 1")

        self.session.write("INIT")

    def read(self) -> Dict[str, SampleChunk]:
        if "ch1" not in self._channel_settings:
            raise RuntimeError("No channels configured")

        settings = self._channel_settings["ch1"]

        if settings.mode == ReadMode.SINGLE:
            resp = self.session.query("READ?")
            value = self._parse_single_value(resp)
            chunk = SampleChunk(
                signal_id="",
                t0=time.time(),
                dt=None,
                values=np.array([value], dtype=float),
                mode=ReadMode.SINGLE,
                meta={"mode": "single"},
            )
            return {"ch1": chunk}

        raw = self.session.query("TRAC:DATA?")
        values = self._parse_buffer(raw)
        now = time.time()
        dt = 1.0 / settings.rate_hz if settings.rate_hz else None
        if not values:
            return {"ch1": SampleChunk(
                signal_id="",
                t0=now,
                dt=None,
                values=np.asarray([], dtype=float),
                mode=ReadMode.BUFFERED,
                meta={"mode": "buffered", "empty": True},
            )}
        t0 = now - (len(values) - 1) * dt if dt is not None else now
        chunk = SampleChunk(
            signal_id="",
            t0=t0,
            dt=dt,
            values=np.asarray(values, dtype=float),
            mode=ReadMode.BUFFERED,
            meta={"mode": "buffered"},
        )
        return {"ch1": chunk}

    def stop_acquisition(self) -> None:
        try:
            self.session.write("ABOR")
        except Exception:
            pass

    def _parse_single_value(self, resp: str) -> float:
        try:
            return float(resp.strip().split(",")[0])
        except Exception:
            return float("nan")

    def _parse_buffer(self, raw: str) -> List[float]:
        try:
            return [float(part) for part in raw.split(",") if part.strip()]
        except Exception:
            return []
