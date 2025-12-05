"""Acquisition engine coordinating drivers, sessions, and message bus."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List

import numpy as np

from src.core.bus.base import AbstractBus
from src.core.models import ReadSettings, SampleBatch, SampleChunk
from src.drivers.base import BaseReadDevice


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
        self._signals_by_device: Dict[str, List[SignalConfig]] = {}
        self._signal_ids: Dict[tuple[str, str], str] = {}

    def attach_device(self, device_id: str, driver: BaseReadDevice) -> None:
        if device_id in self._devices:
            raise ValueError(f"Device {device_id} already attached")
        self._devices[device_id] = driver

    def configure_signals(self, configs: Iterable[SignalConfig]) -> None:
        self._signals_by_device.clear()
        self._signal_ids.clear()

        for cfg in configs:
            driver = self._devices.get(cfg.device_id)
            if driver is None:
                raise ValueError(f"Device {cfg.device_id} not attached")
            self._signals_by_device.setdefault(cfg.device_id, []).append(cfg)
            self._signal_ids[(cfg.device_id, cfg.channel_id)] = cfg.signal_id

        # configure each device once with all its channels
        for device_id, signal_cfgs in self._signals_by_device.items():
            driver = self._devices[device_id]
            channel_settings = {
                cfg.channel_id: cfg.settings
                for cfg in signal_cfgs
            }
            driver.configure_channels(channel_settings)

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
        for device_id, driver in self._devices.items():
            chunks = driver.read()
            for channel_id, chunk in chunks.items():
                signal_id = self._signal_ids.get((device_id, channel_id))
                if signal_id is None:
                    continue
                batch = self._chunk_to_batch(signal_id, chunk)
                self._bus.publish(f"data.{signal_id}", batch)

    def _chunk_to_batch(self, signal_id: str, chunk: SampleChunk) -> SampleBatch:
        values = np.asarray(chunk.values, dtype=float)
        return SampleBatch(
            signal_id=signal_id,
            t0=chunk.t0,
            dt=chunk.dt,
            values=values,
            mode=chunk.mode,
            meta=chunk.meta,
            rtt_ms=chunk.rtt_ms,
        )
