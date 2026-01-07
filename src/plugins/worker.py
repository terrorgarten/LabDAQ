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

    Processing Policy:
    - "latest_only": Process only the most recent batch (for live view/UI)
    - "process_all": Process all buffered batches (for data analysis/logging)
    """

    def __init__(
        self,
        plugin: BaseSignalPlugin,
        bus: AbstractBus,
        stop_event: threading.Event,
        buffer_size: int = 50,
        batch_interval: float = 0.05,  # Process every 50ms to reduce overhead
        policy: str = "process_all",  # "latest_only" or "process_all"
    ) -> None:
        super().__init__(daemon=True, name=f"PluginWorker-{plugin.__class__.__name__}")
        self.plugin = plugin
        self.bus = bus
        self.stop_event = stop_event
        self._subscriptions: List[Subscription] = []
        self._batch_interval = batch_interval
        self._policy = policy
        self._buffer_lock = threading.Lock()
        self._buffers: Dict[str, Deque[SampleBatch]] = {
            sig_id: deque(maxlen=buffer_size) for sig_id in plugin.input_signals
        }
        self._pending_process = threading.Event()
        self._total_processed = 0
        self._total_dropped = 0

    def run(self) -> None:
        logger.info(
            "%s starting for plugin %s (policy=%s)",
            self.name,
            self.plugin.__class__.__name__,
            self._policy,
        )

        import time
        
        # Subscribe to all input signals
        for sig_id in self.plugin.input_signals:
            topic = f"data.{sig_id}"
            sub = self.bus.subscribe(topic, self._handle_batch)
            self._subscriptions.append(sub)
            logger.debug("%s subscribed to %s", self.name, topic)

        # Processing loop with batching to reduce overhead
        next_process = time.perf_counter()

        while not self.stop_event.is_set():
            # Wait for batch interval or new data
            now = time.perf_counter()
            wait_time = max(0.001, next_process - now)
            self._pending_process.wait(timeout=wait_time)
            self._pending_process.clear()
            
            # Only process if interval has elapsed (batch processing)
            now = time.perf_counter()
            if now >= next_process:
                try:
                    self._process_buffered_data()
                except Exception as exc:
                    logger.exception(
                        "%s plugin processing failed (plugin=%s, policy=%s): %s",
                        self.name,
                        self.plugin.__class__.__name__,
                        self._policy,
                        exc,
                    )
                next_process = now + self._batch_interval

        # Cleanup
        for sub in self._subscriptions:
            try:
                sub.unsubscribe()
            except Exception as exc:
                logger.debug("%s failed to unsubscribe cleanly: %s", self.name, exc)

        logger.info(
            "%s stopped (processed=%d, dropped=%d)",
            self.name,
            self._total_processed,
            self._total_dropped,
        )

    def _handle_batch(self, topic: str, batch: SampleBatch) -> None:
        """Callback when a subscribed signal publishes data."""
        sig_id = batch.signal_id
        with self._buffer_lock:
            if sig_id in self._buffers:
                buf = self._buffers[sig_id]
                # Track if we're dropping data due to full buffer
                if len(buf) == buf.maxlen and self._policy == "process_all":
                    self._total_dropped += 1
                    if self._total_dropped % 100 == 0:
                        logger.warning(
                            "%s buffer full, dropped %d batches (increase buffer_size or process faster)",
                            self.name,
                            self._total_dropped,
                        )
                buf.append(batch)
                self._pending_process.set()

    def _process_buffered_data(self) -> None:
        """Process buffered data according to the configured policy."""
        if self._policy == "latest_only":
            self._process_latest_only()
        else:  # process_all
            self._process_all()

    def _process_latest_only(self) -> None:
        """Process only the most recent batch from each input (live view mode)."""
        with self._buffer_lock:
            # Check if all inputs have at least one batch
            if not all(len(buf) > 0 for buf in self._buffers.values()):
                return

            # Get latest batch from each input
            latest_inputs: Dict[str, SampleChunk] = {}
            for sig_id, buf in self._buffers.items():
                batch = buf[-1]  # most recent
                latest_inputs[sig_id] = self._batch_to_chunk(batch)
                buf.clear()  # Clear processed data

        # Run plugin (outside lock)
        self._run_plugin_and_publish(latest_inputs)

    def _process_all(self) -> None:
        """Process all buffered batches (data analysis mode)."""
        # Get snapshot of all buffers
        with self._buffer_lock:
            # Check if all inputs have at least one batch
            if not all(len(buf) > 0 for buf in self._buffers.values()):
                return

            # Find the minimum buffer length (limiting factor)
            min_len = min(len(buf) for buf in self._buffers.values())
            if min_len == 0:
                return

            # Extract batches to process (align by batch index, not timestamp)
            # This ensures we process the same logical "batch number" from each input
            batches_to_process: List[Dict[str, SampleChunk]] = []
            for i in range(min_len):
                batch_set: Dict[str, SampleChunk] = {}
                for sig_id, buf in self._buffers.items():
                    batch = buf[i]
                    batch_set[sig_id] = self._batch_to_chunk(batch)
                batches_to_process.append(batch_set)

            # Clear processed batches
            for buf in self._buffers.values():
                for _ in range(min_len):
                    buf.popleft()

        # Process all batches (outside lock)
        for batch_set in batches_to_process:
            self._run_plugin_and_publish(batch_set)

    def _run_plugin_and_publish(self, inputs: Dict[str, SampleChunk]) -> None:
        """Run the plugin on inputs and publish outputs."""
        try:
            output_chunks = self.plugin.process(inputs)
            self._total_processed += 1
        except Exception as exc:
            logger.exception(
                "%s plugin.process() failed (plugin=%s, inputs=%s): %s",
                self.name,
                self.plugin.__class__.__name__,
                sorted(inputs.keys()),
                exc,
            )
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
            except RuntimeError as exc:
                logger.debug("%s publish skipped (bus closed) for %s: %s", self.name, topic, exc)
            except Exception as exc:
                logger.exception("%s failed to publish %s: %s", self.name, topic, exc)

    def _batch_to_chunk(self, batch: SampleBatch) -> SampleChunk:
        """Convert SampleBatch to SampleChunk for plugin API."""
        return SampleChunk(
            signal_id=batch.signal_id,
            t0=batch.t0,
            dt=batch.dt,
            values=batch.values,
            mode=batch.mode,
            meta=batch.meta,
            rtt_ms=batch.rtt_ms,
        )

