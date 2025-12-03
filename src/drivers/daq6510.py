from __future__ import annotations

import logging
import time
from typing import Any, Dict, List

import numpy as np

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

_AUTZERO_OPTIONS = ["ON", "OFF", "ONCE"]
_NPLC_OPTIONS = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0]


@register_driver
class Daq6510Driver(BaseReadDevice):
    """Driver for Keithley DAQ6510 scanning DMM."""

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._channel_settings: Dict[str, ReadSettings] = {}
        self._config_by_channel: Dict[str, Dict[str, Any]] = {}
        self._mode: ReadMode | None = None
        self._buffer_name = "defbuffer1"
        self._scan_rate: float | None = None
        self._scan_list = ""
        self._cached_channels: List[str] | None = None

    # ---- Detection -----------------------------------------------------

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            idn = session.query("*IDN?").upper()
        except Exception:
            return False
        return "KEITHLEY" in idn and "DAQ6510" in idn

    # ---- Channels ------------------------------------------------------

    def list_channels(self) -> List[str]:
        if self._cached_channels is not None:
            return list(self._cached_channels)
        try:
            resp = self.session.query("ROUT:SCAN:LIST?")
            channels = self._parse_channel_list(resp)
            if channels:
                self._cached_channels = channels
            else:
                self._cached_channels = self._default_channels()
        except Exception as exc:
            logger.warning("Failed to query channel list for %s: %s", self.id, exc)
            self._cached_channels = self._default_channels()
        return list(self._cached_channels)

    def _parse_channel_list(self, resp: str) -> List[str]:
        if not resp:
            return []
        cleaned = resp.strip().lstrip("@(").rstrip(")")
        parts = [p.strip() for p in cleaned.split(",") if p.strip()]
        channels: List[str] = []
        for part in parts:
            if part.isdigit():
                channels.append(part)
        return channels

    def _default_channels(self) -> List[str]:
        return [f"10{i}" for i in range(1, 11)]

    # ---- Configuration -------------------------------------------------

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if not channel_settings:
            raise ValueError("At least one channel must be configured")

        available = set(self.list_channels())
        for channel_id in channel_settings:
            if channel_id not in available:
                raise ValueError(f"Channel {channel_id} not available on {self.id}")

        normalized: Dict[str, ReadSettings] = {}
        configs: Dict[str, Dict[str, Any]] = {}

        for channel_id, settings in channel_settings.items():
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
            configs[channel_id] = self._normalize_options(normalized_settings)

        modes = {s.mode for s in normalized.values()}
        if len(modes) != 1:
            raise ValueError("DAQ6510 cannot mix SINGLE and BUFFERED modes simultaneously")
        self._mode = next(iter(modes))

        if self._mode == ReadMode.BUFFERED:
            rates = {s.rate_hz for s in normalized.values()}
            if len(rates) != 1:
                raise ValueError("All buffered channels must share the same rate_hz")
            self._scan_rate = next(iter(rates))
            self._scan_list = ",".join(normalized.keys())
        else:
            self._scan_rate = None
            self._scan_list = ""

        self._channel_settings = normalized
        self._config_by_channel = configs

    def _normalize_options(self, settings: ReadSettings) -> Dict[str, Any]:
        opts = dict(settings.options)
        measurement_type = str(opts.get("measurement_type", "DCV")).upper()
        if measurement_type not in _MEASUREMENT_MODES:
            measurement_type = "DCV"
        func = _MEASUREMENT_MODES[measurement_type]

        nplc = float(opts.get("nplc", 1.0))
        if nplc not in _NPLC_OPTIONS:
            nplc = min(_NPLC_OPTIONS, key=lambda x: abs(x - nplc))

        autozero = str(opts.get("autozero", "ON")).upper()
        if autozero not in _AUTZERO_OPTIONS:
            autozero = "ON"

        rng = str(opts.get("range", "AUTO")).upper()
        temp = str(opts.get("temperature_type", "TC_K")).upper()

        return {
            "func": func,
            "nplc": nplc,
            "autozero": autozero,
            "range": rng,
            "temperature_type": temp,
        }

    # ---- Lifecycle -----------------------------------------------------

    def start_acquisition(self) -> None:
        if not self._channel_settings or self._mode is None:
            raise RuntimeError("No channels configured")

        self.session.write("*RST")
        self.session.write("*CLS")
        self.session.write(f"TRAC:CLE '{self._buffer_name}'")
        self.session.write("FORM:ELEM READ")

        if self._mode == ReadMode.BUFFERED:
            self._configure_scan_mode()
            self.session.write("INIT")
        else:
            # Polling mode configuration is applied per-read
            pass

    def _configure_scan_mode(self) -> None:
        assert self._scan_rate is not None
        channel_str = f"(@{self._scan_list})"
        self.session.write("ROUT:OPEN:ALL")
        self.session.write(f"ROUT:SCAN:CRE {channel_str}")
        for channel_id, cfg in self._config_by_channel.items():
            self._apply_channel_config(channel_id, cfg)
        interval = 1.0 / self._scan_rate
        batch_size = next(iter(self._channel_settings.values())).batch_size
        self.session.write(f"SAMP:COUN {batch_size}")
        self.session.write(f"TRIG:TIM {interval}")
        self.session.write("TRIG:SOUR TIM")
        self.session.write("ROUT:SCAN:COUN:SCAN 1")

    def _apply_channel_config(self, channel_id: str, cfg: Dict[str, Any]) -> None:
        func = cfg["func"]
        self.session.write(f"SENS:FUNC '{func}', (@{channel_id})")
        if cfg["range"] == "AUTO":
            self.session.write(f"SENS:{func}:RANG:AUTO ON, (@{channel_id})")
        else:
            self.session.write(f"SENS:{func}:RANG {cfg['range']}, (@{channel_id})")
        try:
            self.session.write(f"SENS:{func}:NPLC {cfg['nplc']}")
        except Exception:
            logger.debug("NPLC not supported for %s", func)
        self.session.write(f"SENS:{func}:AZER {cfg['autozero']}")

    def read(self) -> Dict[str, SampleChunk]:
        if not self._channel_settings or self._mode is None:
            raise RuntimeError("No channels configured")
        if self._mode == ReadMode.BUFFERED:
            return self._read_buffered()
        return self._read_polled()

    def _read_polled(self) -> Dict[str, SampleChunk]:
        results: Dict[str, SampleChunk] = {}
        for channel_id, settings in self._channel_settings.items():
            cfg = self._config_by_channel[channel_id]
            self._apply_channel_config(channel_id, cfg)
            try:
                resp = self.session.query(f"MEAS? (@{channel_id})")
            except Exception as exc:
                logger.error("Polling read failed for %s:%s - %s", self.id, channel_id, exc)
                continue
            value = self._parse_single_value(resp)
            results[channel_id] = SampleChunk(
                signal_id="",
                t0=time.time(),
                dt=None,
                values=np.array([value], dtype=float),
                mode=ReadMode.SINGLE,
                meta={"mode": "single"},
                rtt_ms=self._latest_rtt_ms(),
            )
        return results

    def _read_buffered(self) -> Dict[str, SampleChunk]:
        try:
            points = int(self.session.query(f"TRAC:ACT? '{self._buffer_name}'"))
        except Exception as exc:
            logger.error("Failed to query buffer activity on %s: %s", self.id, exc)
            return {}
        if points <= 0:
            return {}
        try:
            raw = self.session.query(
                f"TRAC:DATA? 1, {points}, '{self._buffer_name}', READ, CHAN"
            )
        except Exception as exc:
            logger.error("Failed to fetch buffered data on %s: %s", self.id, exc)
            return {}
        self.session.write(f"TRAC:CLE '{self._buffer_name}'")
        values_by_channel = self._parse_buffer_pairs(raw)
        now = time.time()
        results: Dict[str, SampleChunk] = {}
        for channel_id, values in values_by_channel.items():
            if not values:
                continue
            settings = self._channel_settings[channel_id]
            dt = 1.0 / settings.rate_hz
            t0 = now - (len(values) * dt)
            results[channel_id] = SampleChunk(
                signal_id="",
                t0=t0,
                dt=dt,
                values=np.array(values, dtype=float),
                mode=ReadMode.BUFFERED,
                meta={"mode": "buffered"},
                rtt_ms=self._latest_rtt_ms(),
            )
        return results

    def _parse_buffer_pairs(self, raw: str) -> Dict[str, List[float]]:
        parts = [p.strip() for p in raw.split(',') if p.strip()]
        grouped: Dict[str, List[float]] = {ch: [] for ch in self._channel_settings.keys()}
        for idx in range(0, len(parts), 2):
            try:
                value = float(parts[idx])
            except Exception:
                continue
            if idx + 1 >= len(parts):
                break
            channel = parts[idx + 1]
            channel_id = channel.lstrip('+')
            if channel_id in grouped:
                grouped[channel_id].append(value)
        return grouped

    def stop_acquisition(self) -> None:
        try:
            self.session.write("ABOR")
        except Exception:
            logger.debug("ABOR failed for %s", self.id)

    def _parse_single_value(self, resp: str) -> float:
        try:
            return float(resp.strip().split(",")[0])
        except Exception:
            return float("nan")

