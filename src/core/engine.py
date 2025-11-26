"""Acquisition engine coordinating drivers, sessions, and message bus."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable

import numpy as np

from src.core.bus.base import AbstractBus
from src.core.models import ReadSettings, SampleBatch, SampleChunk
from src.drivers.base import BaseReadDevice, ReadPlan


@dataclass
class SignalConfig:
    signal_id: str
    device_id: str
    channel_id: str
    settings: ReadSettings


class AcquisitionEngine:
    """Coordinate drivers, run read loop, and publish SampleBatch events."""

    def __init__(self, bus: AbstractBus):
        self._bus = bus
        self._devices: Dict[str, BaseReadDevice] = {}
        self._plans_by_signal: Dict[str, ReadPlan] = {}
        self._signal_ids: Dict[tuple[str, str], str] = {}

    def attach_device(self, device_id: str, driver: BaseReadDevice) -> None:
        if device_id in self._devices:
            raise ValueError(f"Device {device_id} already attached")
        self._devices[device_id] = driver

    def configure_signals(self, configs: Iterable[SignalConfig]) -> None:
        for cfg in configs:
            driver = self._devices.get(cfg.device_id)
            if driver is None:
                raise ValueError(f"Device {cfg.device_id} not attached")
            plan = driver.build_read_plan(cfg.channel_id, cfg.settings)
            self._plans_by_signal[cfg.signal_id] = plan
            self._signal_ids[(cfg.device_id, cfg.channel_id)] = cfg.signal_id

    def start(self) -> None:
        for driver in self._devices.values():
            driver.start_acquisition()

    def stop(self) -> None:
        for driver in self._devices.values():
            driver.stop_acquisition()

    def shutdown(self) -> None:
        for driver in self._devices.values():
            driver.shutdown()

    def poll_once(self) -> None:
        for signal_id, plan in self._plans_by_signal.items():
            driver = self._devices.get(plan.device_id)
            if driver is None:
                continue
            chunk = driver.read_batch(plan)
            batch = self._chunk_to_batch(signal_id, chunk)
            self._bus.publish(f"data.{signal_id}", batch)

    def _chunk_to_batch(self, signal_id: str, chunk: SampleChunk) -> SampleBatch:
        values = np.asarray(chunk.values, dtype=float)
        return SampleBatch(
            signal_id=signal_id,
            t0=chunk.t0,
            dt=chunk.dt,
            values=values,
            meta=chunk.meta,
        )
