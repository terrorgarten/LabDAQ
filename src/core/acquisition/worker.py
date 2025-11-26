from __future__ import annotations

import threading
import time
from typing import Dict, Iterable, List, Tuple

from src.core.bus.base import AbstractBus
from src.core.models import SampleChunk
from src.drivers.base import BaseReadDevice
from src.plugins.base import BaseSignalPlugin, PluginChain

SignalMapping = Tuple[str, str, PluginChain]  # (signal_id, channel_id, plugin chain)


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

    def run(self) -> None:
        self.device.start_acquisition()
        try:
            while not self.stop_event.is_set():
                chunks = self.device.read()
                self._publish(chunks)
                time.sleep(self.poll_interval)
        finally:
            self.device.stop_acquisition()
            self.device.shutdown()

    def _publish(self, chunks: Dict[str, SampleChunk]) -> None:
        for signal_id, channel_id, plugin_chain in self.signal_mappings:
            chunk = chunks.get(channel_id)
            if chunk is None or chunk.values.size == 0:
                continue
            chunk.signal_id = signal_id
            processed = plugin_chain.process(chunk)
            self.bus.publish(f"data.{signal_id}", processed)

