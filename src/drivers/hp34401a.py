from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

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
    "CONT": "CONT",
    "DIOD": "DIOD",
}

_RANGES_BY_FUNCTION: Dict[str, List[str]] = {
    "DCV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "1000.0"],
    "ACV": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "DCI": ["AUTO", "0.01", "0.1", "1.0", "3.0"],
    "ACI": ["AUTO", "1.0", "3.0"],
    "2WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "4WRES": ["AUTO", "100", "1000", "10000", "100000", "1000000", "10000000", "100000000"],
    "FREQ": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "PER": ["AUTO", "0.1", "1.0", "10.0", "100.0", "750.0"],
    "CONT": ["AUTO"],
    "DIOD": ["AUTO"],
}

_NPLC_OPTIONS = [0.02, 0.2, 1.0, 10.0, 100.0]
_AUTOZERO_OPTIONS = ["ON", "OFF", "ONCE"]
_APERTURE_OPTIONS = [0.001, 0.01, 0.1, 1.0]

_MAX_RATES_BY_NPLC = {
    0.02: 1000.0,
    0.2: 300.0,
    1.0: 60.0,
    10.0: 6.0,
    100.0: 0.6,
}


def _resolve_mode(mode: Any) -> ReadMode:
    if isinstance(mode, ReadMode):
        return mode
    s = str(mode).lower().strip()
    return ReadMode.BUFFERED if "buf" in s else ReadMode.SINGLE


@register_driver("hp34401a")
@register_driver("agilent34401a")
@register_driver("34401a")
class Hp34401A(BaseReadDevice):
    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id=device_id, session=session)
        self._log_prefix = f"[{self.id}]"
        self._channel_settings: Dict[str, ReadSettings] = {}
        self._config: Dict[str, Any] = {}
        self._mode: ReadMode = ReadMode.SINGLE
        self._sample_rate: Optional[float] = None
        self._sample_count: Optional[int] = None
        self._next_t0: Optional[float] = None

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            idn = session.query("*IDN?").strip()
            return "34401A" in idn.upper()
        except Exception:
            return False

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        return {
            "channels": ["ch1"],
            "nplc": _NPLC_OPTIONS,
            "modes": _MEASUREMENT_MODES,
            "ranges": _RANGES_BY_FUNCTION,
            "defaults": {
                "mode": "DCV",
                "range": "AUTO",
                "nplc": 1.0,
                "autozero": "ON",
                "aperture_s": 0.1,
            },
        }

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        return DeviceGlobalConfigDefinition(parameters=[])

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        mode_param = DriverParameter(
            name="mode",
            label="Mode",
            type="select",
            default="DCV",
            options=[ParameterOption(label=k, value=k) for k in _MEASUREMENT_MODES.keys()],
        )

        range_options_map: Dict[str, List[ParameterOption]] = {
            m: [ParameterOption(label=r, value=r) for r in rs]
            for m, rs in _RANGES_BY_FUNCTION.items()
        }
        range_param = DriverParameter(
            name="range",
            label="Range",
            type="select",
            default="AUTO",
            dependency="mode",
            options_map=range_options_map,
        )

        nplc_param = DriverParameter(
            name="nplc",
            label="NPLC",
            type="float",
            default=1.0,
            options=[ParameterOption(label=str(n), value=n) for n in _NPLC_OPTIONS],
            allow_custom=True,
        )

        autozero_param = DriverParameter(
            name="autozero",
            label="Autozero",
            type="select",
            default="ON",
            dependency="mode",
            options_map={
                "DCV": [ParameterOption(label=v, value=v) for v in _AUTOZERO_OPTIONS],
                "DCI": [ParameterOption(label=v, value=v) for v in _AUTOZERO_OPTIONS],
                "2WRES": [ParameterOption(label=v, value=v) for v in _AUTOZERO_OPTIONS],
                "4WRES": [ParameterOption(label=v, value=v) for v in _AUTOZERO_OPTIONS],
            },
        )

        aperture_param = DriverParameter(
            name="aperture_s",
            label="Aperture (s)",
            type="float",
            default=0.1,
            dependency="mode",
            options_map={
                "FREQ": [ParameterOption(label=str(v), value=v) for v in _APERTURE_OPTIONS],
                "PER": [ParameterOption(label=str(v), value=v) for v in _APERTURE_OPTIONS],
            },
            allow_custom=True,
        )

        return DeviceSignalConfigDefinition(
            channels=["ch1"],
            parameters=[mode_param, range_param, nplc_param, autozero_param, aperture_param],
        )

    def list_channels(self) -> List[str]:
        return ["ch1"]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if len(channel_settings) != 1:
            raise ValueError("HP34401A driver exposes a single channel 'ch1'")

        signal_key, settings = next(iter(channel_settings.items()))
        channel_raw = settings.options.get("channel", signal_key)
        channel = str(channel_raw).strip().lower()
        if channel == "1":
            channel = "ch1"
        if channel != "ch1":
            raise ValueError("HP34401A driver exposes a single channel 'ch1'")
        if settings.rate_hz <= 0:
            raise ValueError("rate_hz must be positive")

        self.validate_signal_configuration(settings, "ch1")

        mode = _resolve_mode(settings.mode)
        batch_size = 1 if mode == ReadMode.SINGLE else max(1, int(settings.batch_size))

        normalized = ReadSettings(
            mode=mode,
            rate_hz=float(settings.rate_hz),
            batch_size=batch_size,
            options=dict(settings.options),
        )
        cfg = self._normalize_options(normalized)

        self._channel_settings = {"ch1": normalized}
        self._configured_channels = {"ch1": normalized}
        self._config = cfg
        self._mode = mode
        self._next_t0 = None

        if mode == ReadMode.BUFFERED:
            self._sample_rate = float(cfg.get("sample_rate", normalized.rate_hz))
            self._sample_count = batch_size
            self._validate_rate(
                self._sample_rate, cfg["mode"], cfg.get("nplc"), cfg.get("autozero")
            )
        else:
            self._sample_rate = None
            self._sample_count = None
            self._validate_rate(
                normalized.rate_hz, cfg["mode"], cfg.get("nplc"), cfg.get("autozero")
            )

    def start_acquisition(self) -> None:
        if "ch1" not in self._channel_settings:
            raise RuntimeError("No channels configured")

        self._configure_instrument(self._config)

    def read(self) -> Dict[str, SampleChunk]:
        if self._mode == ReadMode.BUFFERED:
            return self._read_buffered()
        return self._read_single()

    def stop_acquisition(self) -> None:
        try:
            self._write(":ABOR")
        except Exception:
            pass
        try:
            self.session.clear()
        except Exception:
            pass
        try:
            self._write(":TRIG:COUN 1")
            self._write(":SAMP:COUN 1")
            self._write(":TRIG:DEL:AUTO ON")
        except Exception:
            pass

    def _write(self, cmd: str) -> None:
        self.session.write(cmd)

    def _query(self, cmd: str) -> str:
        return self.session.query(cmd)

    def _normalize_options(self, settings: ReadSettings) -> Dict[str, Any]:
        opts = dict(settings.options or {})

        mode = str(opts.get("mode", "DCV")).upper()
        if mode not in _MEASUREMENT_MODES:
            raise ValueError(f"Invalid mode: {mode}")

        rng = opts.get("range", "AUTO")
        rng_str = str(rng).upper() if isinstance(rng, str) else str(rng)
        if rng_str.upper() == "AUTO":
            range_val: Any = "AUTO"
        else:
            try:
                range_val = float(rng)
            except (TypeError, ValueError):
                raise ValueError(f"Invalid range value: {rng}") from None

        nplc = opts.get("nplc", 1.0)
        try:
            nplc_val = float(nplc)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid NPLC: {nplc}") from None

        autozero = str(opts.get("autozero", "ON")).upper()
        aperture_s = opts.get("aperture_s", 0.1)
        try:
            aperture_val = float(aperture_s)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid aperture_s: {aperture_s}") from None

        cfg: Dict[str, Any] = {
            "mode": mode,
            "func": _MEASUREMENT_MODES[mode],
            "range": range_val if range_val == "AUTO" else float(range_val),
            "nplc": nplc_val,
            "autozero": autozero,
            "aperture_s": aperture_val,
        }

        if settings.mode == ReadMode.BUFFERED:
            cfg["sample_rate"] = float(settings.rate_hz)

        return cfg

    def _configure_instrument(self, cfg: Dict[str, Any]) -> None:
        try:
            self._write(":ABOR")
        except Exception:
            pass

        try:
            self._write("*CLS")
        except Exception:
            pass

        try:
            self._write(":SYST:REM")
        except Exception:
            pass

        func = cfg["func"]
        mode = cfg["mode"]
        self._write(f':SENS:FUNC "{func}"')

        self._configure_range(mode, cfg.get("range", "AUTO"))
        self._configure_nplc(mode, cfg.get("nplc", 1.0))
        self._configure_autozero(mode, cfg.get("autozero", "ON"))
        self._configure_aperture(mode, cfg.get("aperture_s", 0.1))

        self._write(":TRIG:SOUR IMM")
        self._write(":TRIG:COUN 1")

        if self._mode == ReadMode.BUFFERED:
            rate = float(cfg.get("sample_rate", 1.0))
            count = int(self._sample_count or 1)
            delay = self._compute_trigger_delay(
                mode, cfg.get("nplc", 1.0), cfg.get("autozero", "ON"), rate
            )
            self._write(f":SAMP:COUN {count}")
            if delay > 0.0:
                self._write(":TRIG:DEL:AUTO OFF")
                self._write(f":TRIG:DEL {delay:.9f}")
            else:
                self._write(":TRIG:DEL:AUTO ON")
        else:
            self._write(":SAMP:COUN 1")
            self._write(":TRIG:DEL:AUTO ON")

    def _configure_range(self, mode: str, rng: Any) -> None:
        base, auto_cmd, range_cmd = self._range_command_triplet(mode)
        if rng == "AUTO" or (isinstance(rng, str) and rng.upper() == "AUTO"):
            self._write(f"{auto_cmd} ON")
            return
        self._write(f"{auto_cmd} OFF")
        self._write(f"{range_cmd} {float(rng)}")

    def _configure_nplc(self, mode: str, nplc: float) -> None:
        if mode in ("DCV", "DCI", "2WRES", "4WRES"):
            cmd = {
                "DCV": ":SENS:VOLT:DC:NPLC",
                "DCI": ":SENS:CURR:DC:NPLC",
                "2WRES": ":SENS:RES:NPLC",
                "4WRES": ":SENS:FRES:NPLC",
            }[mode]
            self._write(f"{cmd} {float(nplc)}")

    def _configure_autozero(self, mode: str, autozero: str) -> None:
        if mode in ("DCV", "DCI", "2WRES", "4WRES"):
            az = str(autozero).upper()
            if az not in _AUTOZERO_OPTIONS:
                return
            self._write(f":SENS:ZERO:AUTO {az}")

    def _configure_aperture(self, mode: str, aperture_s: float) -> None:
        if mode == "FREQ":
            self._write(f":SENS:FREQ:APER {float(aperture_s)}")
        elif mode == "PER":
            self._write(f":SENS:PER:APER {float(aperture_s)}")

    def _read_single(self) -> Dict[str, SampleChunk]:
        t0 = time.time()
        resp = self._query(":READ?")
        v = self._parse_single_value(resp)
        chunk = SampleChunk(
            signal_id="",
            t0=t0,
            dt=None,
            values=np.array([v], dtype=float),
            mode=ReadMode.SINGLE,
            meta={"mode": "single", "meas_mode": self._config.get("mode")},
            rtt_ms=self._latest_rtt_ms(),
        )
        return {"ch1": chunk}

    def _read_buffered(self) -> Dict[str, SampleChunk]:
        if self._sample_rate is None or self._sample_count is None:
            return {}

        dt = 1.0 / float(self._sample_rate)
        resp = self._query(":READ?")
        values = self._parse_multi_values(resp)
        if values.size == 0:
            return {}

        end_t = time.time()
        if self._next_t0 is None:
            t0 = end_t - dt * (len(values) - 1)
        else:
            t0 = self._next_t0
        self._next_t0 = t0 + dt * len(values)

        chunk = SampleChunk(
            signal_id="",
            t0=t0,
            dt=dt,
            values=values,
            mode=ReadMode.BUFFERED,
            meta={
                "mode": "buffered",
                "meas_mode": self._config.get("mode"),
                "sample_rate_hz": float(self._sample_rate),
                "requested_count": int(self._sample_count),
                "returned_count": int(values.size),
            },
            rtt_ms=self._latest_rtt_ms(),
        )
        return {"ch1": chunk}

    def _parse_single_value(self, resp: str) -> float:
        s = resp.strip()
        if not s:
            return float("nan")
        try:
            return float(s)
        except ValueError:
            parts = [p for p in s.replace("\r", "").replace("\n", "").split(",") if p.strip()]
            return float(parts[0]) if parts else float("nan")

    def _parse_multi_values(self, resp: str) -> np.ndarray:
        s = resp.strip().replace("\r", "").replace("\n", "")
        if not s:
            return np.array([], dtype=float)
        parts = [p for p in s.split(",") if p.strip()]
        out = []
        for p in parts:
            try:
                out.append(float(p))
            except ValueError:
                pass
        return np.array(out, dtype=float)

    def _range_command_triplet(self, mode: str) -> Tuple[str, str, str]:
        if mode == "DCV":
            return ("VOLT:DC", ":SENS:VOLT:DC:RANG:AUTO", ":SENS:VOLT:DC:RANG")
        if mode == "ACV":
            return ("VOLT:AC", ":SENS:VOLT:AC:RANG:AUTO", ":SENS:VOLT:AC:RANG")
        if mode == "DCI":
            return ("CURR:DC", ":SENS:CURR:DC:RANG:AUTO", ":SENS:CURR:DC:RANG")
        if mode == "ACI":
            return ("CURR:AC", ":SENS:CURR:AC:RANG:AUTO", ":SENS:CURR:AC:RANG")
        if mode == "2WRES":
            return ("RES", ":SENS:RES:RANG:AUTO", ":SENS:RES:RANG")
        if mode == "4WRES":
            return ("FRES", ":SENS:FRES:RANG:AUTO", ":SENS:FRES:RANG")
        if mode == "FREQ":
            return ("FREQ", ":SENS:FREQ:VOLT:RANG:AUTO", ":SENS:FREQ:VOLT:RANG")
        if mode == "PER":
            return ("PER", ":SENS:PER:VOLT:RANG:AUTO", ":SENS:PER:VOLT:RANG")
        return ("", ":SENS:VOLT:DC:RANG:AUTO", ":SENS:VOLT:DC:RANG")

    def _estimate_measure_time_s(self, mode: str, nplc: float, autozero: str) -> float:
        if mode in ("DCV", "DCI", "2WRES", "4WRES"):
            line_freq = 60.0
            base = float(nplc) / line_freq
            overhead = 0.001
            if str(autozero).upper() == "ON":
                overhead += 0.002
            return max(0.0, base + overhead)
        return 0.001

    def _compute_trigger_delay(
        self, mode: str, nplc: float, autozero: str, rate_hz: float
    ) -> float:
        if rate_hz <= 0:
            return 0.0
        period = 1.0 / float(rate_hz)
        meas = self._estimate_measure_time_s(mode, float(nplc), str(autozero))
        d = period - meas
        return d if d > 0 else 0.0

    def _validate_rate(
        self, rate_hz: float, mode: str, nplc: Optional[float], autozero: Optional[str]
    ) -> None:
        if rate_hz <= 0:
            raise ValueError("rate_hz must be positive")

        if mode in ("DCV", "DCI", "2WRES", "4WRES") and nplc is not None:
            key = self._nearest_nplc_key(float(nplc))
            max_rate = _MAX_RATES_BY_NPLC.get(key, 60.0)
            if (autozero or "ON").upper() == "ON":
                max_rate = max_rate / 2.0
            if rate_hz > max_rate * 1.05:
                raise ValueError(
                    f"Requested rate {rate_hz:.3f} Hz exceeds supported max ~{max_rate:.3f} Hz for NPLC={key}"
                )

        if rate_hz > 1000.0 * 1.1:
            raise ValueError("Requested rate exceeds 34401A practical maximum (1000 readings/s)")

    def _nearest_nplc_key(self, nplc: float) -> float:
        best = _NPLC_OPTIONS[0]
        best_err = abs(nplc - best)
        for k in _NPLC_OPTIONS[1:]:
            e = abs(nplc - k)
            if e < best_err:
                best, best_err = k, e
        return best
