"""Plugin worker: subscribes to signals, runs plugins, publishes outputs."""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass
from typing import Deque, Dict, List

from src.core.contracts import DataSource, SampleBatch, SampleChunk
from src.core.services.acquisition.runtime.bus import AbstractBus, Subscription
from src.core.services.common.transport import build_data_topic
from src.plugins.base import BaseSignalPlugin

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PluginWorkerStats:
    plugin_id: str
    policy: str
    buffered_batches: int
    max_buffered_batches: int
    total_processed: int
    total_dropped: int
    blocked_puts: int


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
        self._buffer_condition = threading.Condition(self._buffer_lock)
        self._buffer_capacity = max(1, int(buffer_size))
        self._buffers: Dict[str, Deque[SampleBatch]] = {
            sig_id: deque() for sig_id in plugin.input_signals
        }
        self._pending_process = threading.Event()
        self._total_processed = 0
        self._total_dropped = 0
        self._blocked_puts = 0
        self._max_buffered_batches = 0
        self._alignment_tolerance_s = self._resolve_alignment_tolerance()

    def run(self) -> None:
        logger.info(
            "%s starting for plugin %s (policy=%s)",
            self.name,
            self.plugin.__class__.__name__,
            self._policy,
        )

        import time

        # Subscribe to all input signals
        topics = [build_data_topic(sig_id) for sig_id in self.plugin.input_signals]
        sub = self.bus.subscribe(
            topics,
            self._handle_batch,
            queue_size=max(512, len(topics) * 16),
            drop_if_full=False,
            name=self._subscriber_name(),
        )
        self._subscriptions.append(sub)
        logger.debug("%s subscribed to %s", self.name, ", ".join(topics))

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
        with self._buffer_condition:
            if sig_id in self._buffers:
                buf = self._buffers[sig_id]
                if self._policy == "process_all":
                    while len(buf) >= self._buffer_capacity and not self.stop_event.is_set():
                        self._blocked_puts += 1
                        self._buffer_condition.wait(timeout=0.1)
                    if self.stop_event.is_set():
                        return
                elif buf:
                    self._total_dropped += len(buf)
                    buf.clear()
                buf.append(batch)
                buffered_batches = sum(len(item) for item in self._buffers.values())
                if buffered_batches > self._max_buffered_batches:
                    self._max_buffered_batches = buffered_batches
                self._pending_process.set()

    def stats(self) -> PluginWorkerStats:
        with self._buffer_lock:
            buffered_batches = sum(len(item) for item in self._buffers.values())
        return PluginWorkerStats(
            plugin_id=self._plugin_id(),
            policy=self._policy,
            buffered_batches=buffered_batches,
            max_buffered_batches=self._max_buffered_batches,
            total_processed=self._total_processed,
            total_dropped=self._total_dropped,
            blocked_puts=self._blocked_puts,
        )

    def _process_buffered_data(self) -> None:
        """Process buffered data according to the configured policy."""
        if self._policy == "latest_only":
            self._process_latest_only()
        else:  # process_all
            self._process_all()

    def _process_latest_only(self) -> None:
        """Process only the most recent batch from each input (live view mode)."""
        with self._buffer_condition:
            # Check if all inputs have at least one batch
            if not all(len(buf) > 0 for buf in self._buffers.values()):
                return

            # Get latest batch from each input
            latest_inputs: Dict[str, SampleChunk] = {}
            for sig_id, buf in self._buffers.items():
                batch = buf[-1]  # most recent
                latest_inputs[sig_id] = self._batch_to_chunk(batch)
                buf.clear()  # Clear processed data
            self._buffer_condition.notify_all()

        # Run plugin (outside lock)
        self._run_plugin_and_publish(latest_inputs)

    def _process_all(self) -> None:
        """Process all buffered batches (data analysis mode)."""
        if len(self._buffers) <= 1:
            self._process_all_single_input()
            return

        batches_to_process: List[Dict[str, SampleChunk]] = []
        with self._buffer_condition:
            while all(len(buf) > 0 for buf in self._buffers.values()):
                head_batches = {sig_id: buf[0] for sig_id, buf in self._buffers.items()}
                head_times = {
                    sig_id: self._batch_time(batch) for sig_id, batch in head_batches.items()
                }
                min_sig = min(head_times, key=head_times.get)
                max_sig = max(head_times, key=head_times.get)
                min_time = head_times[min_sig]
                max_time = head_times[max_sig]

                if (max_time - min_time) <= self._alignment_tolerance_s:
                    batch_set: Dict[str, SampleChunk] = {}
                    for sig_id, buf in self._buffers.items():
                        batch_set[sig_id] = self._batch_to_chunk(buf.popleft())
                    batches_to_process.append(batch_set)
                    continue

                # Preserve data for durable plugins; wait for slower inputs instead of dropping.
                break
            if batches_to_process:
                self._buffer_condition.notify_all()

        # Process all batches (outside lock)
        for batch_set in batches_to_process:
            self._run_plugin_and_publish(batch_set)

    def _process_all_single_input(self) -> None:
        with self._buffer_condition:
            if not all(len(buf) > 0 for buf in self._buffers.values()):
                return

            batches_to_process: List[Dict[str, SampleChunk]] = []
            for sig_id, buf in self._buffers.items():
                while buf:
                    batches_to_process.append({sig_id: self._batch_to_chunk(buf.popleft())})
            self._buffer_condition.notify_all()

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
            data_source = chunk.data_source
            if data_source.kind == "unknown":
                data_source = DataSource.plugin_output(
                    plugin_id=self._plugin_id(),
                    output_id=chunk.signal_id,
                    upstream_signal_ids=tuple(sorted(inputs.keys())),
                )
            batch = SampleBatch(
                signal_id=chunk.signal_id,
                t0=chunk.t0,
                dt=chunk.dt,
                values=chunk.values,
                mode=chunk.mode,
                meta=chunk.meta,
                rtt_ms=chunk.rtt_ms,
                kind=chunk.meta.get("kind", "time_series"),
                data_source=data_source,
            )
            topic = build_data_topic(chunk.signal_id)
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
            data_source=batch.data_source,
        )

    def _resolve_alignment_tolerance(self) -> float:
        raw = None
        if hasattr(self.plugin, "params") and isinstance(self.plugin.params, dict):
            raw = self.plugin.params.get("match_tolerance_s")
        try:
            if raw is not None:
                return max(0.0, float(raw))
        except (TypeError, ValueError):
            pass
        return max(0.05, self._batch_interval * 4.0)

    @staticmethod
    def _batch_time(batch: SampleBatch) -> float:
        count = (
            int(batch.values.shape[0])
            if getattr(batch.values, "ndim", 1) > 0
            else int(batch.values.size)
        )
        if batch.dt is not None and batch.dt > 0 and count > 1:
            return float(batch.t0) + (float(batch.dt) * float(count - 1) * 0.5)
        return float(batch.t0)

    def _plugin_id(self) -> str:
        config = getattr(self.plugin, "config", {})
        if isinstance(config, dict):
            plugin_id = str(config.get("id", "")).strip()
            if plugin_id:
                return plugin_id
        return self.plugin.__class__.__name__

    def _subscriber_name(self) -> str:
        return f"plugin:{self._plugin_id()}"
