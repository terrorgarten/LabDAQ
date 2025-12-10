"""Plugin worker: subscribes to signals, runs plugins, publishes outputs."""
from __future__ import annotations

import logging
import threading
from collections import deque
from typing import Deque, Dict, List

from src.core.bus.base import AbstractBus, Subscription
from src.core.models import SampleBatch, SampleChunk
from src.plugins.base import BaseSignalPlugin

logger = logging.getLogger(__name__)


class PluginWorker(threading.Thread):
    """Worker thread that runs a single plugin instance.

    Subscribes to input signals, buffers recent batches, and publishes outputs.
    """

    def __init__(
        self,
        plugin: BaseSignalPlugin,
        bus: AbstractBus,
        stop_event: threading.Event,
        buffer_size: int = 20,  # Increased buffer
        batch_interval: float = 0.05,  # Process every 50ms to reduce overhead
    ) -> None:
        super().__init__(daemon=True, name=f"PluginWorker-{plugin.__class__.__name__}")
        self.plugin = plugin
        self.bus = bus
        self.stop_event = stop_event
        self._subscriptions: List[Subscription] = []
        self._batch_interval = batch_interval
        self._buffer_lock = threading.Lock()
        self._buffers: Dict[str, Deque[SampleBatch]] = {
            sig_id: deque(maxlen=buffer_size) for sig_id in plugin.input_signals
        }
        self._pending_process = threading.Event()

    def run(self) -> None:
        logger.info("%s starting for plugin %s", self.name, self.plugin.__class__.__name__)

        import time
        
        # Subscribe to all input signals
        for sig_id in self.plugin.input_signals:
            topic = f"data.{sig_id}"
            sub = self.bus.subscribe(topic, self._handle_batch)
            self._subscriptions.append(sub)
            logger.debug("%s subscribed to %s", self.name, topic)

        # Processing loop with batching to reduce overhead
        next_process = time.time()

        while not self.stop_event.is_set():
            # Wait for batch interval or new data
            now = time.time()
            wait_time = max(0.001, next_process - now)
            self._pending_process.wait(timeout=wait_time)
            self._pending_process.clear()
            
            # Only process if interval has elapsed (batch processing)
            now = time.time()
            if now >= next_process:
                try:
                    self._process_if_ready()
                except Exception as exc:
                    logger.exception("%s plugin processing failed: %s", self.name, exc)
                next_process = now + self._batch_interval

        # Cleanup
        for sub in self._subscriptions:
            try:
                sub.unsubscribe()
            except Exception:
                pass
        logger.info("%s stopped", self.name)
    def _handle_batch(self, topic: str, batch: SampleBatch) -> None:
        """Callback when a subscribed signal publishes data."""
        sig_id = batch.signal_id
        with self._buffer_lock:
            if sig_id in self._buffers:
                self._buffers[sig_id].append(batch)
                self._pending_process.set()

    def _process_if_ready(self) -> None:
        """Process plugin if all inputs have recent data."""
        with self._buffer_lock:
            # Check if all inputs have at least one batch
            if not all(len(buf) > 0 for buf in self._buffers.values()):
                return

            # Get latest batch from each input
            latest_inputs: Dict[str, SampleChunk] = {}
            for sig_id, buf in self._buffers.items():
                batch = buf[-1]  # most recent
                # Convert SampleBatch to SampleChunk for plugin API
                chunk = SampleChunk(
                    signal_id=batch.signal_id,
                    t0=batch.t0,
                    dt=batch.dt,
                    values=batch.values,
                    mode=batch.mode,
                    meta=batch.meta,
                    rtt_ms=batch.rtt_ms,
                )
                latest_inputs[sig_id] = chunk

        # Run plugin (outside lock)
        try:
            output_chunks = self.plugin.process(latest_inputs)
        except Exception as exc:
            logger.error("%s plugin.process() failed: %s", self.name, exc)
            return

        # Publish outputs
        for chunk in output_chunks:
            batch = SampleBatch(
                signal_id=chunk.signal_id,
                t0=chunk.t0,
                dt=chunk.dt,
                values=chunk.values,
                mode=chunk.mode,
                meta=chunk.meta,
                rtt_ms=chunk.rtt_ms,
                kind=chunk.meta.get("kind", "time_series"),
            )
            topic = f"data.{chunk.signal_id}"
            try:
                self.bus.publish(topic, batch)
                logger.debug("%s published %s (%d samples)", self.name, topic, batch.values.size)
            except Exception as exc:
                logger.error("%s failed to publish %s: %s", self.name, topic, exc)

