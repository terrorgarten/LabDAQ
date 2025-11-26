from __future__ import annotations

import time
from typing import Dict, List

import numpy as np

from src.core.models import ReadMode, ReadSettings, SampleChunk
from .base import (
    BaseReadDevice,
    ReadPlan,
)
from .registry import register_driver
from .session.base import InstrumentSession


@register_driver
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

    # ---- Detection --------------------------------------------------------

    @classmethod
    def detect(cls, session: InstrumentSession) -> bool:
        """Detect either from *IDN? or from resource_name containing MOCK_DMM6500."""
        try:
            idn = session.query("*IDN?").upper()
            if "MOCK" in idn and "DMM6500" in idn:
                return True
        except Exception:
            pass
        return "MOCK_DMM6500" in session.resource_name.upper()

    # ---- Channels & plan construction ------------------------------------

    def list_channels(self) -> List[str]:
        return ["ch1"]

    def build_read_plan(self, channel_id: str, settings: ReadSettings) -> ReadPlan:
        if channel_id not in self.list_channels():
            raise ValueError(f"Unknown channel {channel_id} for device {self.id}")

        if settings.rate_hz <= 0:
            raise ValueError("rate_hz must be positive")

        # Normalize batch_size:
        if settings.mode == ReadMode.SINGLE:
            batch_size = 1
        else:
            batch_size = max(1, settings.batch_size)

        normalized = ReadSettings(
            mode=settings.mode,
            rate_hz=settings.rate_hz,
            batch_size=batch_size,
            options=dict(settings.options),
        )

        driver_state: Dict[str, object] = {
            "last_time": self._start_time,
        }

        plan = ReadPlan(
            device_id=self.id,
            channel_id=channel_id,
            settings=normalized,
            driver_state=driver_state,
        )
        self._plans[channel_id] = plan
        return plan

    # ---- Acquisition lifecycle -------------------------------------------

    def start_acquisition(self) -> None:
        """Reset internal time reference; no hardware config needed for mock."""
        self._start_time = time.time()
        for plan in self._plans.values():
            plan.driver_state["last_time"] = self._start_time  # type: ignore[index]

    def stop_acquisition(self) -> None:
        """Nothing to do for mock."""
        pass

    def read_batch(self, plan: ReadPlan) -> SampleChunk:
        """Generate synthetic data based on mode and settings."""
        now = time.time()
        settings = plan.settings

        if settings.mode == ReadMode.SINGLE:
            n = 1
        else:
            n = settings.batch_size

        dt = 1.0 / settings.rate_hz
        # Choose t0 so that the last sample is "now"
        t0 = now - (n - 1) * dt

        times = t0 + dt * np.arange(n)
        freq = 0.05  # 0.05 Hz synthetic signal
        signal = np.sin(2 * np.pi * freq * (times - self._start_time))
        noise = 0.001 * np.random.randn(n)
        values = signal + noise

        plan.driver_state["last_time"] = now

        return SampleChunk(
            signal_id="",  # acquisition engine fills this later
            t0=t0,
            dt=dt if settings.mode == ReadMode.BUFFERED else None,
            values=values.astype(float),
            mode=settings.mode,
            meta={"mode": settings.mode.value},
        )
