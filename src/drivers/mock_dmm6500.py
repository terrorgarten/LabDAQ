from __future__ import annotations

import hashlib
import logging
import math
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
from .session.exceptions import SessionCommunicationError, SessionError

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
_AUTOZERO_OPTIONS = ["ON", "OFF", "ONCE"]
_WAVEFORMS = [
    "sine",
    "cosine",
    "triangle",
    "square",
    "sawtooth",
    "steps",
    "noise",
    "random_walk",
    "constant",
]
_PERIODIC_WAVEFORMS = {"sine", "cosine", "triangle", "square", "sawtooth", "steps"}

_DEFAULT_GLOBALS: Dict[str, Any] = {
    "line_freq_hz": 60.0,
    "transport_latency_ms": 0.3,
    "transport_jitter_ms": 0.2,
    "offline_enabled": False,
    "offline_period_h": 1.0,
    "offline_duration_s": 60.0,
    "offline_initial_delay_s": 0.0,
    "offline_jitter_s": 0.0,
    "force_offline": False,
    "random_seed": -1,
}

_DEFAULT_SIGNAL_OPTIONS: Dict[str, Any] = {
    "mode": "DCV",
    "range": "AUTO",
    "nplc": 1.0,
    "waveform": "sine",
    "frequency_hz": 0.05,
    "amplitude": 1.0,
    "offset": 0.0,
    "phase_deg": 0.0,
    "noise_rms": 0.002,
    "step_count": 6,
    "duty_cycle": 0.5,
    "walk_step_ratio": 0.02,
    "clip_to_range": True,
}


def _stable_seed(text: str) -> int:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


@register_driver("mock_dmm6500")
class MockDmm6500(BaseReadDevice):
    """Configurable DMM6500-like mock driver for load and resilience testing."""

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._channel_settings: Dict[str, ReadSettings] = {}
        self._config: Dict[str, Any] = dict(_DEFAULT_SIGNAL_OPTIONS)
        self._mode: ReadMode = ReadMode.SINGLE
        self.device_settings: Dict[str, Any] = dict(_DEFAULT_GLOBALS)

        self._rng = np.random.default_rng(_stable_seed(device_id))
        self._acq_start_wall = time.time()
        self._acq_start_monotonic = time.monotonic()
        self._next_sample_ready_at: Dict[str, float] = {"ch1": self._acq_start_monotonic}
        self._random_walk_value = float(self._config["offset"])

        self._offline_next_start_monotonic: float | None = None
        self._offline_until_monotonic: float | None = None

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        """Detect either from *IDN? or from resource name containing MOCK_DMM6500."""
        try:
            idn = session.query("*IDN?").upper()
            if "MOCK" in idn and "DMM6500" in idn:
                return True
        except SessionError:
            pass
        return "MOCK_DMM6500" in session.resource_name.upper()

    @classmethod
    def supports_web_ui(cls) -> bool:
        return True

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        defaults = dict(_DEFAULT_SIGNAL_OPTIONS)
        defaults["mode"] = "DCV"
        defaults["nplc"] = 1.0
        return {
            "channels": ["ch1"],
            "nplc": list(_NPLC_OPTIONS),
            "modes": dict(_MEASUREMENT_MODES),
            "ranges": dict(_RANGES_BY_FUNCTION),
            "waveforms": list(_WAVEFORMS),
            "defaults": defaults,
        }

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        bool_param = DriverParameter
        return DeviceGlobalConfigDefinition(
            parameters=[
                DriverParameter(
                    name="line_freq_hz",
                    label="Line Frequency",
                    type="select",
                    default=60.0,
                    options=[
                        ParameterOption(label="50 Hz", value=50.0),
                        ParameterOption(label="60 Hz", value=60.0),
                    ],
                    description="Used by NPLC timing model (integration = NPLC / line_frequency).",
                ),
                DriverParameter(
                    name="transport_latency_ms",
                    label="Transport Latency",
                    type="float",
                    default=0.3,
                    min=0.0,
                    max=1000.0,
                    step=0.1,
                    unit="ms",
                    description="Base mock bus latency added to every read.",
                ),
                DriverParameter(
                    name="transport_jitter_ms",
                    label="Transport Jitter",
                    type="float",
                    default=0.2,
                    min=0.0,
                    max=1000.0,
                    step=0.1,
                    unit="ms",
                    description="Uniform +- jitter applied to transport latency.",
                ),
                bool_param(
                    name="offline_enabled",
                    label="Enable Periodic Offline",
                    type="bool",
                    default=False,
                    description="If enabled, the mock simulates power-loss windows.",
                ),
                DriverParameter(
                    name="offline_period_h",
                    label="Offline Period",
                    type="float",
                    default=1.0,
                    min=0.0005,
                    max=168.0,
                    step=0.1,
                    unit="h",
                    visible_if={"offline_enabled": True},
                    description="Time between simulated outages.",
                ),
                DriverParameter(
                    name="offline_duration_s",
                    label="Offline Duration",
                    type="float",
                    default=60.0,
                    min=0.1,
                    max=3600.0,
                    step=1.0,
                    unit="s",
                    visible_if={"offline_enabled": True},
                    description="Length of each simulated outage.",
                ),
                DriverParameter(
                    name="offline_initial_delay_s",
                    label="Initial Delay",
                    type="float",
                    default=0.0,
                    min=0.0,
                    max=86400.0,
                    step=1.0,
                    unit="s",
                    visible_if={"offline_enabled": True},
                    description="Delay before the first outage starts.",
                ),
                DriverParameter(
                    name="offline_jitter_s",
                    label="Offline Jitter",
                    type="float",
                    default=0.0,
                    min=0.0,
                    max=3600.0,
                    step=1.0,
                    unit="s",
                    visible_if={"offline_enabled": True},
                    description="Random +- jitter added to each outage period.",
                ),
                bool_param(
                    name="force_offline",
                    label="Force Offline",
                    type="bool",
                    default=False,
                    description="When enabled, all reads fail until disabled.",
                ),
                DriverParameter(
                    name="random_seed",
                    label="Random Seed",
                    type="int",
                    default=-1,
                    min=-1,
                    max=2147483647,
                    step=1,
                    description="Use -1 for deterministic seed from device ID.",
                ),
            ]
        )

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        mode_param = DriverParameter(
            name="mode",
            label="Mode",
            type="select",
            default="DCV",
            options=[ParameterOption(label=mode, value=mode) for mode in _MEASUREMENT_MODES],
            description="Measurement function to mimic from DMM6500.",
        )

        ranges_map = {
            func: [ParameterOption(label=str(rng), value=str(rng)) for rng in ranges]
            for func, ranges in _RANGES_BY_FUNCTION.items()
        }
        range_param = DriverParameter(
            name="range",
            label="Range",
            type="select",
            default="AUTO",
            dependency="mode",
            options_map=ranges_map,
            description="Measurement range; AUTO behaves like autorange.",
        )

        nplc_param = DriverParameter(
            name="nplc",
            label="NPLC",
            type="select",
            default=1.0,
            options=[ParameterOption(label=str(val), value=val) for val in _NPLC_OPTIONS],
            allow_custom=True,
            description="Integration time in power line cycles.",
        )

        waveform_param = DriverParameter(
            name="waveform",
            label="Signal Waveform",
            type="select",
            default="sine",
            options=[
                ParameterOption(label=name.replace("_", " ").title(), value=name)
                for name in _WAVEFORMS
            ],
            description="Synthetic source waveform emitted by the mock.",
        )

        return DeviceSignalConfigDefinition(
            channels=["ch1"],
            parameters=[
                mode_param,
                range_param,
                nplc_param,
                waveform_param,
                DriverParameter(
                    name="frequency_hz",
                    label="Frequency",
                    type="float",
                    default=0.05,
                    min=0.0,
                    max=10000.0,
                    step=0.1,
                    unit="Hz",
                    visible_if={"waveform": sorted(list(_PERIODIC_WAVEFORMS))},
                ),
                DriverParameter(
                    name="amplitude",
                    label="Amplitude",
                    type="float",
                    default=1.0,
                    min=0.0,
                    max=1_000_000.0,
                    step=0.1,
                ),
                DriverParameter(
                    name="offset",
                    label="Offset",
                    type="float",
                    default=0.0,
                    min=-1_000_000.0,
                    max=1_000_000.0,
                    step=0.1,
                ),
                DriverParameter(
                    name="phase_deg",
                    label="Phase",
                    type="float",
                    default=0.0,
                    min=-3600.0,
                    max=3600.0,
                    step=1.0,
                    unit="deg",
                    visible_if={"waveform": sorted(list(_PERIODIC_WAVEFORMS - {"steps"}))},
                ),
                DriverParameter(
                    name="noise_rms",
                    label="Noise RMS",
                    type="float",
                    default=0.002,
                    min=0.0,
                    max=1000.0,
                    step=0.001,
                    description="Gaussian noise. Effective noise reduces with higher NPLC.",
                ),
                DriverParameter(
                    name="step_count",
                    label="Step Count",
                    type="int",
                    default=6,
                    min=2,
                    max=128,
                    visible_if={"waveform": "steps"},
                ),
                DriverParameter(
                    name="duty_cycle",
                    label="Duty Cycle",
                    type="float",
                    default=0.5,
                    min=0.01,
                    max=0.99,
                    step=0.01,
                    visible_if={"waveform": "square"},
                ),
                DriverParameter(
                    name="walk_step_ratio",
                    label="Walk Step Ratio",
                    type="float",
                    default=0.02,
                    min=0.0001,
                    max=2.0,
                    step=0.001,
                    visible_if={"waveform": "random_walk"},
                    description="Random walk sigma as a fraction of amplitude.",
                ),
                DriverParameter(
                    name="clip_to_range",
                    label="Clip To Range",
                    type="bool",
                    default=True,
                    description="Clip generated values to selected range when not AUTO.",
                ),
            ],
        )

    @classmethod
    def validate_global_configuration(cls, settings: Dict[str, Any]) -> None:
        merged = dict(_DEFAULT_GLOBALS)
        merged.update(settings or {})

        line_freq = float(merged["line_freq_hz"])
        if line_freq not in (50.0, 60.0):
            raise ValueError("line_freq_hz must be 50 or 60.")

        if float(merged["transport_latency_ms"]) < 0.0:
            raise ValueError("transport_latency_ms must be >= 0.")
        if float(merged["transport_jitter_ms"]) < 0.0:
            raise ValueError("transport_jitter_ms must be >= 0.")

        if bool(merged.get("offline_enabled", False)):
            if float(merged["offline_period_h"]) <= 0.0:
                raise ValueError("offline_period_h must be > 0 when periodic offline is enabled.")
            if float(merged["offline_duration_s"]) <= 0.0:
                raise ValueError("offline_duration_s must be > 0 when periodic offline is enabled.")
            if float(merged["offline_initial_delay_s"]) < 0.0:
                raise ValueError("offline_initial_delay_s must be >= 0.")
            if float(merged["offline_jitter_s"]) < 0.0:
                raise ValueError("offline_jitter_s must be >= 0.")

        seed = int(merged.get("random_seed", -1))
        if seed < -1:
            raise ValueError("random_seed must be >= -1.")

    @classmethod
    def validate_signal_configuration(
        cls, settings: ReadSettings, channel: str | None = None
    ) -> None:
        super().validate_signal_configuration(settings, channel)

        normalized_channel = str(channel or "").strip().lower()
        if normalized_channel in {"", "1"}:
            normalized_channel = "ch1" if normalized_channel else ""

        if normalized_channel and normalized_channel != "ch1":
            raise ValueError("MockDmm6500 exposes only channel 'ch1'.")

        opts = dict(_DEFAULT_SIGNAL_OPTIONS)
        opts.update(settings.options or {})

        waveform = str(opts["waveform"]).strip().lower()
        if waveform not in _WAVEFORMS:
            raise ValueError(f"Unsupported waveform '{waveform}'.")

        nplc = float(opts.get("nplc", 1.0))
        if nplc <= 0.0:
            raise ValueError("nplc must be > 0.")

        rate_hz = float(settings.rate_hz)
        if rate_hz <= 0.0:
            raise ValueError("rate_hz must be > 0.")

        if float(opts.get("frequency_hz", 0.0)) < 0.0:
            raise ValueError("frequency_hz must be >= 0.")
        if float(opts.get("amplitude", 0.0)) < 0.0:
            raise ValueError("amplitude must be >= 0.")
        if float(opts.get("noise_rms", 0.0)) < 0.0:
            raise ValueError("noise_rms must be >= 0.")

        step_count = int(opts.get("step_count", 6))
        if step_count < 2:
            raise ValueError("step_count must be >= 2.")

        duty = float(opts.get("duty_cycle", 0.5))
        if duty <= 0.0 or duty >= 1.0:
            raise ValueError("duty_cycle must be between 0 and 1.")

    def list_channels(self) -> List[str]:
        return ["ch1"]

    def configure_device(self, settings: Dict[str, Any]) -> None:
        merged = dict(_DEFAULT_GLOBALS)
        merged.update(settings or {})
        self.validate_global_configuration(merged)

        seed = int(merged.get("random_seed", -1))
        if seed < 0:
            seed = _stable_seed(self.id)
        merged["random_seed"] = seed

        self.device_settings = merged
        self._rng = np.random.default_rng(seed)
        self._schedule_offline(reset=True)

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if not channel_settings:
            raise ValueError("No channels configured.")
        if len(channel_settings) != 1:
            raise ValueError(
                "MockDmm6500 supports only one configured signal mapped to channel 'ch1'."
            )

        signal_key, settings = next(iter(channel_settings.items()))
        channel_raw = settings.options.get("channel", signal_key)
        channel = str(channel_raw).strip().lower()
        if channel == "1":
            channel = "ch1"
        if channel != "ch1":
            raise ValueError(
                f"MockDmm6500 supports only channel 'ch1' (got '{channel_raw}' for signal '{signal_key}')."
            )

        mode = resolve_mode(settings.mode)
        batch = 1 if mode == ReadMode.SINGLE else max(1, int(settings.batch_size))
        normalized = ReadSettings(
            mode=mode,
            rate_hz=float(settings.rate_hz),
            batch_size=batch,
            options=dict(settings.options or {}),
        )

        cfg = self._normalize_options(normalized)
        self.validate_signal_configuration(normalized, "ch1")
        self._validate_rate(normalized, cfg["nplc"])

        self._channel_settings = {"ch1": normalized}
        self._config = cfg
        self._mode = mode
        self._random_walk_value = float(cfg["offset"])

    def _normalize_options(self, settings: ReadSettings) -> Dict[str, Any]:
        cfg = normalize_dmm_options(
            settings,
            _MEASUREMENT_MODES,
            _RANGES_BY_FUNCTION,
            _NPLC_OPTIONS,
            _AUTOZERO_OPTIONS,
        )

        opts = dict(_DEFAULT_SIGNAL_OPTIONS)
        opts.update(settings.options or {})

        waveform = str(opts.get("waveform", "sine")).strip().lower()
        if waveform not in _WAVEFORMS:
            waveform = "sine"

        cfg.update(
            {
                "waveform": waveform,
                "frequency_hz": max(0.0, float(opts.get("frequency_hz", 0.05))),
                "amplitude": max(0.0, float(opts.get("amplitude", 1.0))),
                "offset": float(opts.get("offset", 0.0)),
                "phase_deg": float(opts.get("phase_deg", 0.0)),
                "noise_rms": max(0.0, float(opts.get("noise_rms", 0.002))),
                "step_count": max(2, int(opts.get("step_count", 6))),
                "duty_cycle": min(0.99, max(0.01, float(opts.get("duty_cycle", 0.5)))),
                "walk_step_ratio": max(0.0001, float(opts.get("walk_step_ratio", 0.02))),
                "clip_to_range": bool(opts.get("clip_to_range", True)),
            }
        )
        return cfg

    def _validate_rate(self, settings: ReadSettings, nplc: float) -> None:
        rate_hz = float(settings.rate_hz)
        max_rate = self._max_rate_hz(nplc, settings.mode)
        if settings.mode == ReadMode.BUFFERED and rate_hz > max_rate:
            raise ValueError(
                f"Requested buffered rate {rate_hz:.3f} Hz exceeds max {max_rate:.3f} Hz for NPLC={nplc}."
            )
        if settings.mode == ReadMode.SINGLE and rate_hz > max_rate:
            logger.warning(
                "MockDmm6500 %s: requested single-shot rate %.3f Hz exceeds achievable %.3f Hz at NPLC=%.3f.",
                self.id,
                rate_hz,
                max_rate,
                nplc,
            )

    def start_acquisition(self) -> None:
        if "ch1" not in self._channel_settings:
            raise RuntimeError("No channels configured.")
        self._acq_start_wall = time.time()
        self._acq_start_monotonic = time.monotonic()
        self._next_sample_ready_at["ch1"] = self._acq_start_monotonic
        self._random_walk_value = float(self._config.get("offset", 0.0))
        self._schedule_offline(reset=False)

    def stop_acquisition(self) -> None:
        return

    def read(self) -> Dict[str, SampleChunk]:
        self._raise_if_offline()

        settings = self._channel_settings["ch1"]
        cfg = self._config
        n = 1 if settings.mode == ReadMode.SINGLE else max(1, int(settings.batch_size))

        nplc = float(cfg["nplc"])
        sample_period_s = self._sample_period_s(settings.rate_hz, nplc, settings.mode)

        now_mono = time.monotonic()
        previous_ready = float(self._next_sample_ready_at.get("ch1", now_mono))
        base = max(previous_ready, now_mono)
        ready_times = base + sample_period_s * np.arange(1, n + 1, dtype=float)
        self._next_sample_ready_at["ch1"] = float(ready_times[-1])

        transfer_latency_s = self._transport_latency_s()
        wake_at = float(ready_times[-1]) + transfer_latency_s
        remaining = wake_at - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)

        wall_times = self._wall_from_monotonic(ready_times)
        values = self._generate_values(wall_times, cfg).astype(float)
        values = self._apply_range_clip(values, cfg)

        rtt_ms = self._latest_rtt_ms()
        if rtt_ms is None:
            rtt_ms = transfer_latency_s * 1000.0

        chunk = SampleChunk(
            signal_id="",
            t0=float(wall_times[0]),
            dt=float(sample_period_s) if settings.mode == ReadMode.BUFFERED else None,
            values=values,
            mode=settings.mode,
            meta={
                "mode": settings.mode.value,
                "measurement_type": cfg["measurement_type"],
                "waveform": cfg["waveform"],
                "nplc": cfg["nplc"],
                "range": cfg["range"],
            },
            rtt_ms=float(rtt_ms),
        )
        return {"ch1": chunk}

    def _max_rate_hz(self, nplc: float, mode: ReadMode) -> float:
        measurement_time = (float(nplc) / float(self.device_settings["line_freq_hz"])) + (
            0.0002 if mode == ReadMode.BUFFERED else 0.0005
        )
        return 1.0 / max(1e-9, measurement_time)

    def _sample_period_s(self, rate_hz: float, nplc: float, mode: ReadMode) -> float:
        requested_period = 1.0 / max(rate_hz, 1e-9)
        measurement_period = 1.0 / self._max_rate_hz(nplc, mode)
        return max(requested_period, measurement_period)

    def _wall_from_monotonic(self, monotonic_values: np.ndarray) -> np.ndarray:
        offset = self._acq_start_wall - self._acq_start_monotonic
        return monotonic_values + offset

    def _phase(self, t_rel: np.ndarray, freq_hz: float, phase_deg: float) -> np.ndarray:
        phase = (t_rel * max(freq_hz, 0.0)) + (phase_deg / 360.0)
        return np.mod(phase, 1.0)

    def _generate_values(self, wall_times: np.ndarray, cfg: Dict[str, Any]) -> np.ndarray:
        t_rel = wall_times - self._acq_start_wall
        waveform = str(cfg["waveform"])
        freq = float(cfg["frequency_hz"])
        amp = float(cfg["amplitude"])
        offset = float(cfg["offset"])
        phase_deg = float(cfg["phase_deg"])
        duty = float(cfg["duty_cycle"])

        phase = self._phase(t_rel, freq, phase_deg)

        if waveform == "sine":
            values = offset + amp * np.sin(2.0 * np.pi * phase)
        elif waveform == "cosine":
            values = offset + amp * np.cos(2.0 * np.pi * phase)
        elif waveform == "triangle":
            wave = 2.0 * np.abs(2.0 * phase - 1.0) - 1.0
            values = offset + amp * wave
        elif waveform == "square":
            wave = np.where(phase < duty, 1.0, -1.0)
            values = offset + amp * wave
        elif waveform == "sawtooth":
            wave = 2.0 * phase - 1.0
            values = offset + amp * wave
        elif waveform == "steps":
            steps = max(2, int(cfg["step_count"]))
            idx = np.floor(phase * steps).astype(int)
            idx = np.clip(idx, 0, steps - 1)
            levels = np.linspace(-1.0, 1.0, steps)
            values = offset + amp * levels[idx]
        elif waveform == "noise":
            sigma = max(1e-12, amp)
            values = offset + self._rng.normal(loc=0.0, scale=sigma, size=t_rel.size)
        elif waveform == "random_walk":
            sigma = max(1e-12, amp * float(cfg["walk_step_ratio"]))
            increments = self._rng.normal(loc=0.0, scale=sigma, size=t_rel.size)
            values = self._random_walk_value + np.cumsum(increments)
            self._random_walk_value = float(values[-1])
        else:
            values = np.full_like(t_rel, fill_value=offset + amp, dtype=float)

        noise_rms = float(cfg.get("noise_rms", 0.0))
        if noise_rms > 0.0:
            nplc = max(1e-9, float(cfg.get("nplc", 1.0)))
            effective_noise = noise_rms / math.sqrt(nplc)
            values = values + self._rng.normal(loc=0.0, scale=effective_noise, size=t_rel.size)

        return values

    def _apply_range_clip(self, values: np.ndarray, cfg: Dict[str, Any]) -> np.ndarray:
        if not bool(cfg.get("clip_to_range", True)):
            return values
        rng = str(cfg.get("range", "AUTO")).upper()
        if rng == "AUTO":
            return values
        try:
            bound = abs(float(rng))
        except Exception:
            return values
        if bound <= 0.0:
            return values
        return np.clip(values, -bound, bound)

    def _transport_latency_s(self) -> float:
        base = max(0.0, float(self.device_settings.get("transport_latency_ms", 0.0))) / 1000.0
        jitter = max(0.0, float(self.device_settings.get("transport_jitter_ms", 0.0))) / 1000.0
        if jitter <= 0.0:
            return base
        return max(0.0, base + float(self._rng.uniform(-jitter, jitter)))

    def _schedule_offline(self, *, reset: bool) -> None:
        if bool(self.device_settings.get("offline_enabled", False)) is False:
            self._offline_next_start_monotonic = None
            self._offline_until_monotonic = None
            return

        now = time.monotonic()
        if reset or self._offline_next_start_monotonic is None:
            initial_delay = max(
                0.0, float(self.device_settings.get("offline_initial_delay_s", 0.0))
            )
            initial_delay += self._offline_jitter_seconds()
            self._offline_next_start_monotonic = max(now, now + initial_delay)
            self._offline_until_monotonic = None

    def _offline_period_seconds(self) -> float:
        hours = max(0.0005, float(self.device_settings.get("offline_period_h", 1.0)))
        return hours * 3600.0

    def _offline_duration_seconds(self) -> float:
        return max(0.1, float(self.device_settings.get("offline_duration_s", 60.0)))

    def _offline_jitter_seconds(self) -> float:
        jitter = max(0.0, float(self.device_settings.get("offline_jitter_s", 0.0)))
        if jitter <= 0.0:
            return 0.0
        return float(self._rng.uniform(-jitter, jitter))

    def _raise_if_offline(self) -> None:
        if bool(self.device_settings.get("force_offline", False)):
            raise SessionCommunicationError(f"{self.id}: forced offline by configuration.")

        if not bool(self.device_settings.get("offline_enabled", False)):
            return

        self._schedule_offline(reset=False)
        now = time.monotonic()

        if self._offline_until_monotonic is not None and now < self._offline_until_monotonic:
            remaining = self._offline_until_monotonic - now
            raise SessionCommunicationError(
                f"{self.id}: simulated offline, recovering in {remaining:.2f}s."
            )

        if self._offline_until_monotonic is not None and now >= self._offline_until_monotonic:
            self._offline_until_monotonic = None

        while (
            self._offline_next_start_monotonic is not None
            and now >= self._offline_next_start_monotonic
        ):
            outage_end = self._offline_next_start_monotonic + self._offline_duration_seconds()
            next_start = (
                self._offline_next_start_monotonic
                + self._offline_period_seconds()
                + self._offline_jitter_seconds()
            )
            self._offline_next_start_monotonic = max(next_start, outage_end)

            if now < outage_end:
                self._offline_until_monotonic = outage_end
                remaining = outage_end - now
                raise SessionCommunicationError(
                    f"{self.id}: simulated offline, recovering in {remaining:.2f}s."
                )
