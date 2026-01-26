from __future__ import annotations

import time
from typing import Dict, List

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk
from src.drivers.schema import DeviceGlobalConfigDefinition, DeviceSignalConfigDefinition

from .base import BaseReadDevice
from .registry import register_driver
from .session.base import InstrumentSession
from .session.exceptions import SessionError


@register_driver("mock_dmm6500")
class MockDmm6500(BaseReadDevice):
    """Mock Keithley DMM6500-like device.

    - Single logical channel "ch1".
    - Generates deterministic-ish sine + noise data.
    - Supports both SINGLE and BUFFERED modes.

    SINGLE mode:
      - build_read_plan sets batch_size to 1.
      - read_batch issues a single "measurement" and returns 1-sample SampleChunk.

    BUFFERED mode:
      - build_read_plan uses batch_size as requested.
      - read_batch returns batch_size samples per call.
    """

    def __init__(self, device_id: str, session: InstrumentSession):
        super().__init__(device_id, session)
        self._start_time = time.time()
        self._last_time = self._start_time
        self._channel_settings: Dict[str, ReadSettings] = {}

    # ---- Detection --------------------------------------------------------

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        """Detect either from *IDN? or from resource_name containing MOCK_DMM6500."""
        try:
            idn = session.query("*IDN?").upper()
            if "MOCK" in idn and "DMM6500" in idn:
                return True
        except SessionError:
            # Non-fatal: fall back to resource name heuristic.
            pass
        return "MOCK_DMM6500" in session.resource_name.upper()

    @classmethod
    def supports_web_ui(cls) -> bool:
        """Mock DMM6500 supports web interface via HTTP."""
        return True

    @classmethod
    def get_global_config_definition(cls) -> DeviceGlobalConfigDefinition:
        return DeviceGlobalConfigDefinition(parameters=[])

    @classmethod
    def get_signal_config_definition(cls) -> DeviceSignalConfigDefinition:
        return DeviceSignalConfigDefinition(channels=["ch1"], parameters=[])

    # ---- Channels & plan construction ------------------------------------

    def list_channels(self) -> List[str]:
        return ["ch1"]

    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        if set(channel_settings) - {"ch1"}:
            raise ValueError("MockDmm6500 exposes only channel 'ch1'")
        if not channel_settings:
            raise ValueError("At least one channel must be configured")

        normalized: Dict[str, ReadSettings] = {}
        for channel_id, settings in channel_settings.items():
            if channel_id not in self.list_channels():
                raise ValueError(f"Unknown channel {channel_id}")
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

    # ---- Acquisition lifecycle -------------------------------------------

    def start_acquisition(self) -> None:
        """Reset internal time reference; no hardware config needed for mock."""
        self._start_time = time.time()
        self._last_time = self._start_time

    def stop_acquisition(self) -> None:
        """Nothing to do for mock."""
        pass

    def read(self) -> Dict[str, SampleChunk]:
        chunks: Dict[str, SampleChunk] = {}
        now = time.time()
        for channel_id, settings in self._channel_settings.items():
            chunk = self._generate_chunk(now, settings)
            chunk.rtt_ms = self._latest_rtt_ms()
            chunks[channel_id] = chunk
        self._last_time = now
        return chunks

    def _generate_chunk(self, now: float, settings: ReadSettings) -> SampleChunk:
        if settings.mode == ReadMode.SINGLE:
            n = 1
        else:
            n = settings.batch_size

        dt = 1.0 / settings.rate_hz
        t0 = now - (n - 1) * dt
        times = t0 + dt * np.arange(n)
        freq = 0.05
        signal = np.sin(2 * np.pi * freq * (times - self._start_time))
        noise = 0.001 * np.random.randn(n)
        values = (signal + noise).astype(float)

        return SampleChunk(
            signal_id="",
            t0=t0,
            dt=dt if settings.mode == ReadMode.BUFFERED else None,
            values=values,
            mode=settings.mode,
            meta={"mode": settings.mode.value},
            rtt_ms=self._latest_rtt_ms(),
        )
