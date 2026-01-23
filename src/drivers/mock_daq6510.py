from __future__ import annotations

import math
import time
from typing import Dict, List

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk
from src.drivers.schema import DeviceSignalConfigDefinition, DeviceGlobalConfigDefinition

from .base import BaseReadDevice
from .registry import register_driver
from .session.base import InstrumentSession

_FAKE_CHANNELS = ["101", "102", "103"]


@register_driver("mock_daq6510")
class MockDaq6510(BaseReadDevice):
    """Multi-channel mock for DAQ6510-like scanners."""

    def __init__(self, device_id: str, session: InstrumentSession, *, scan_capable: bool = True):
        super().__init__(device_id, session)
        self._scan_capable = scan_capable
        self._channel_settings: Dict[str, ReadSettings] = {}
        self._start_time = time.time()

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        try:
            idn = session.query("*IDN?").upper()
        except Exception:
            return False
        return "MOCK" in idn and "DAQ6510" in idn

    @classmethod
    def supports_web_ui(cls) -> bool:
        """Mock DAQ6510 supports web interface via HTTP."""
        return True

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        return DeviceGlobalConfigDefinition(parameters=[])

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        return DeviceSignalConfigDefinition(channels=list(_FAKE_CHANNELS), parameters=[])

    def list_channels(self) -> List[str]:
        return list(_FAKE_CHANNELS)

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if not channel_settings:
            raise ValueError("At least one channel must be configured")
        for channel_id in channel_settings:
            if channel_id not in self.list_channels():
                raise ValueError(f"Unknown channel {channel_id}")

        normalized: Dict[str, ReadSettings] = {}
        for channel_id, settings in channel_settings.items():
            if settings.rate_hz <= 0:
                raise ValueError("rate_hz must be positive")
            batch = 1 if settings.mode == ReadMode.SINGLE else max(1, settings.batch_size)
            normalized[channel_id] = ReadSettings(
                mode=settings.mode,
                rate_hz=settings.rate_hz,
                batch_size=batch,
                options=dict(settings.options),
            )

        self._channel_settings = normalized

    def start_acquisition(self) -> None:
        self._start_time = time.time()

    def stop_acquisition(self) -> None:
        pass

    def read(self) -> Dict[str, SampleChunk]:
        now = time.time()
        if self._scan_capable:
            return self._read_scan_mode(now)
        return {ch: self._single_chunk(ch, now, settings)
                for ch, settings in self._channel_settings.items()}

    def _read_scan_mode(self, now: float) -> Dict[str, SampleChunk]:
        chunks: Dict[str, SampleChunk] = {}
        for idx, (channel_id, settings) in enumerate(self._channel_settings.items()):
            phase = idx * math.pi / 4
            chunk = self._buffered_chunk(channel_id, now, settings, phase)
            chunks[channel_id] = chunk
        return chunks

    def _single_chunk(self, channel_id: str, now: float, settings: ReadSettings) -> SampleChunk:
        value = math.sin(now + hash(channel_id) % 10)
        return SampleChunk(
            signal_id="",
            t0=now,
            dt=None,
            values=np.array([value], dtype=float),
            mode=ReadMode.SINGLE,
            meta={"mode": "single"},
            rtt_ms=self._latest_rtt_ms(),
        )

    def _buffered_chunk(self, channel_id: str, now: float, settings: ReadSettings, phase: float) -> SampleChunk:
        n = settings.batch_size
        dt = 1.0 / settings.rate_hz
        t0 = now - (n - 1) * dt
        times = t0 + dt * np.arange(n)
        signal = np.sin(2 * np.pi * 0.5 * (times - self._start_time) + phase)
        values = signal.astype(float)
        return SampleChunk(
            signal_id="",
            t0=t0,
            dt=dt,
            values=values,
            mode=ReadMode.BUFFERED,
            meta={"mode": "buffered", "channel": channel_id},
            rtt_ms=self._latest_rtt_ms(),
        )
