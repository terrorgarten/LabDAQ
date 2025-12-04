from __future__ import annotations

import logging
import threading
import time
from typing import Dict, Iterable, List, Tuple

from src.core.bus.base import AbstractBus
from src.core.models import SampleChunk, SampleBatch
from src.drivers.base import BaseReadDevice
from src.plugins.base import BaseSignalPlugin, PluginChain

SignalMapping = Tuple[str, str, PluginChain]  # (signal_id, channel_id, plugin chain)

logger = logging.getLogger(__name__)


class DeviceWorker(threading.Thread):
    def __init__(
        self,
        device: BaseReadDevice,
        signal_mappings: Iterable[SignalMapping],
        bus: AbstractBus,
        stop_event: threading.Event,
        poll_interval: float = 0.001,
    ) -> None:
        super().__init__(daemon=True)
        self.device = device
        self.signal_mappings = list(signal_mappings)
        self.bus = bus
        self.stop_event = stop_event
        self.poll_interval = poll_interval
        self._last_publish = 0.0

    def run(self) -> None:
        logger.info("Worker starting for device %s", self.device.id)
        try:
            self.device.start_acquisition()
        except Exception as exc:
            logger.exception("Failed to start acquisition for %s: %s", self.device.id, exc)
            return
        try:
            while not self.stop_event.is_set():
                try:
                    start = time.time()
                    chunks = self.device.read()
                    elapsed = time.time() - start
                    if chunks:
                        self._publish(chunks)
                    sleep_for = max(0.0, self.poll_interval - elapsed)
                    if chunks:
                        time.sleep(max(sleep_for, 0.0))
                    else:
                        time.sleep(min(self.poll_interval, 0.01))
                except Exception as exc:
                    logger.exception("Read loop error for %s: %s", self.device.id, exc)
                    time.sleep(0.1)
                    continue
        finally:
            try:
                self.device.stop_acquisition()
            except Exception:
                logger.exception("Failed to stop acquisition for %s", self.device.id)
            try:
                self.device.shutdown()
            except Exception:
                logger.exception("Failed to shutdown device %s", self.device.id)
            logger.info("Worker stopped for device %s", self.device.id)

    def _publish(self, chunks: Dict[str, SampleChunk]) -> None:
        for signal_id, channel_id, plugin_chain in self.signal_mappings:
            chunk = chunks.get(channel_id)
            if chunk is None or chunk.values.size == 0:
                continue
            chunk.signal_id = signal_id
            try:
                processed = plugin_chain.process(chunk)
                batch = self._chunk_to_batch(signal_id, processed)
                self.bus.publish(f"data.{signal_id}", batch)
            except Exception as exc:
                logger.exception("Plugin/bus failure for %s: %s", signal_id, exc)

    def _chunk_to_batch(self, signal_id: str, chunk: SampleChunk) -> SampleBatch:
        return SampleBatch(
            signal_id=signal_id,
            t0=chunk.t0,
            dt=chunk.dt,
            values=chunk.values,
            mode=chunk.mode,
            meta=chunk.meta,
            rtt_ms=chunk.rtt_ms,
        )
