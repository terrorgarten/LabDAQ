from __future__ import annotations

import csv
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Deque, Optional

from src.core.bus.base import AbstractBus, Subscription
from src.core.models import SampleBatch, SampleChunk

from .base import BaseSink

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CsvSinkStats:
    batches_received: int
    buffered_batches: int
    max_buffered_batches: int
    rows_written: int
    flush_count: int
    fsync_count: int
    write_errors: int
    last_flush_age_s: float | None


class CsvSink(BaseSink):
    """Batching CSV sink that writes a single wide-format file for all signals."""

    def __init__(
        self,
        directory: str,
        filename: str = "labdaq.csv",
        flush_every: int = 50,
        topic_prefix: str = "data.",
        auto_timestamp: bool = False,
        queue_size: int | None = None,
        flush_interval_s: float = 1.0,
        fsync_interval_s: float = 1.0,
        subscriber_name: str = "csv-sink",
    ) -> None:
        self.directory = Path(directory)
        self.flush_every = max(1, flush_every)
        self.topic_prefix = topic_prefix
        self.queue_size = int(queue_size) if queue_size is not None else None
        self.flush_interval_s = max(0.0, float(flush_interval_s))
        self.fsync_interval_s = max(0.0, float(fsync_interval_s))
        self.subscriber_name = str(subscriber_name).strip() or "csv-sink"

        if auto_timestamp:
            from datetime import datetime

            timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            self.filename = f"{timestamp}_{filename}"
        else:
            self.filename = filename

        self._subscription: Optional[Subscription] = None
        self._buffer: Deque[SampleChunk | SampleBatch] = deque()
        self._buffer_lock = threading.Lock()
        self._writer_lock = threading.Lock()
        self._file: Optional[Path] = None
        self._csv_writer: Optional[csv.DictWriter] = None
        self._fh = None
        self._flush_thread: Optional[threading.Thread] = None
        self._flush_stop = threading.Event()
        self._stats_lock = threading.Lock()
        self._batches_received = 0
        self._max_buffered_batches = 0
        self._rows_written = 0
        self._flush_count = 0
        self._fsync_count = 0
        self._write_errors = 0
        self._last_flush_ts = 0.0
        self._last_fsync_ts = 0.0

    def attach(self, bus: AbstractBus) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        file_path = self.directory / self.filename
        self._fh = open(file_path, "a", newline="", encoding="utf-8")
        self._csv_writer = None
        queue_size = self.queue_size or max(4096, self.flush_every * 64)
        self._subscription = bus.subscribe(
            self.topic_prefix,
            self._handle_chunk,
            queue_size=queue_size,
            drop_if_full=False,
            name=self.subscriber_name,
        )
        self._start_flush_thread()
        logger.info("CsvSink subscribed to %s*, writing %s", self.topic_prefix, file_path)

    def detach(self) -> None:
        if self._subscription:
            self._subscription.unsubscribe()
            self._subscription = None
        self._flush_stop.set()
        if self._flush_thread and self._flush_thread.is_alive():
            self._flush_thread.join(timeout=2.0)
        self._flush(force=True)
        if self._fh:
            self._fh.close()
            self._fh = None
        self._csv_writer = None

    def _handle_chunk(self, topic: str, chunk: SampleChunk | SampleBatch) -> None:
        should_flush = False
        with self._buffer_lock:
            self._buffer.append(chunk)
            with self._stats_lock:
                self._batches_received += 1
                if len(self._buffer) > self._max_buffered_batches:
                    self._max_buffered_batches = len(self._buffer)
            if len(self._buffer) >= self.flush_every:
                should_flush = True
        if should_flush:
            self._flush()

    def stats(self) -> CsvSinkStats:
        with self._buffer_lock:
            buffered_batches = len(self._buffer)
        with self._stats_lock:
            last_flush_age = None
            if self._last_flush_ts > 0:
                last_flush_age = max(0.0, time.time() - self._last_flush_ts)
            return CsvSinkStats(
                batches_received=self._batches_received,
                buffered_batches=buffered_batches,
                max_buffered_batches=self._max_buffered_batches,
                rows_written=self._rows_written,
                flush_count=self._flush_count,
                fsync_count=self._fsync_count,
                write_errors=self._write_errors,
                last_flush_age_s=last_flush_age,
            )

    def _flush(self, *, force: bool = False) -> None:
        with self._writer_lock:
            rows: list[SampleChunk | SampleBatch] = []
            with self._buffer_lock:
                while self._buffer:
                    rows.append(self._buffer.popleft())
                if not rows and not force:
                    return
            if not rows:
                return
            if self._csv_writer is None:
                self._csv_writer = self._create_writer()
            try:
                row_count = 0
                for chunk in rows:
                    row_count += self._write_chunk(chunk)
                if self._fh:
                    self._fh.flush()
                now = time.time()
                with self._stats_lock:
                    self._rows_written += row_count
                    self._flush_count += 1
                    self._last_flush_ts = now
                self._maybe_fsync(now, force=force)
            except Exception:
                with self._stats_lock:
                    self._write_errors += 1
                raise

    def _create_writer(self) -> csv.DictWriter:
        assert self._fh is not None
        fieldnames = [
            "timestamp",
            "signal_id",
            "source_kind",
            "source_service",
            "source_component_id",
            "source_channel",
            "source_output_id",
            "source_upstream_signal_ids",
            "mode",
            "dt",
            "value_index",
            "value",
            "value_x",
            "value_y",
            "rtt_ms",
        ]
        writer = csv.DictWriter(self._fh, fieldnames=fieldnames)
        if self._fh.tell() == 0:
            writer.writeheader()
        return writer

    def _write_chunk(self, chunk: SampleChunk | SampleBatch) -> int:
        import numpy as np

        assert self._csv_writer is not None

        values_array = np.asarray(chunk.values)
        is_scatter = values_array.ndim == 2 and values_array.shape[1] >= 3
        source = chunk.data_source
        source_upstream = "|".join(source.upstream_signal_ids)

        rows_written = 0
        if is_scatter:
            for idx, row_data in enumerate(values_array):
                csv_row = {
                    "timestamp": row_data[0],
                    "signal_id": chunk.signal_id,
                    "source_kind": source.kind,
                    "source_service": source.source_service or "",
                    "source_component_id": source.component_id or "",
                    "source_channel": source.channel or "",
                    "source_output_id": source.output_id or "",
                    "source_upstream_signal_ids": source_upstream,
                    "mode": chunk.mode.value,
                    "dt": chunk.dt or "",
                    "value_index": idx,
                    "value": "",
                    "value_x": row_data[1],
                    "value_y": row_data[2],
                    "rtt_ms": chunk.rtt_ms if chunk.rtt_ms is not None else "",
                }
                self._csv_writer.writerow(csv_row)
                rows_written += 1
        else:
            for idx, value in enumerate(chunk.values):
                row = {
                    "timestamp": chunk.t0 + (chunk.dt * idx if chunk.dt else 0.0),
                    "signal_id": chunk.signal_id,
                    "source_kind": source.kind,
                    "source_service": source.source_service or "",
                    "source_component_id": source.component_id or "",
                    "source_channel": source.channel or "",
                    "source_output_id": source.output_id or "",
                    "source_upstream_signal_ids": source_upstream,
                    "mode": chunk.mode.value,
                    "dt": chunk.dt or "",
                    "value_index": idx,
                    "value": value,
                    "value_x": "",
                    "value_y": "",
                    "rtt_ms": chunk.rtt_ms if chunk.rtt_ms is not None else "",
                }
                self._csv_writer.writerow(row)
                rows_written += 1
        return rows_written

    def _start_flush_thread(self) -> None:
        if self.flush_interval_s <= 0:
            return
        if self._flush_thread and self._flush_thread.is_alive():
            return

        def flush_loop() -> None:
            while not self._flush_stop.wait(timeout=self.flush_interval_s):
                try:
                    self._flush(force=False)
                except Exception:
                    logger.exception("CsvSink periodic flush failed")

        self._flush_stop.clear()
        self._flush_thread = threading.Thread(target=flush_loop, daemon=True, name="csv-sink-flush")
        self._flush_thread.start()

    def _maybe_fsync(self, now: float, *, force: bool) -> None:
        if self.fsync_interval_s <= 0 and not force:
            return
        if not force and (now - self._last_fsync_ts) < self.fsync_interval_s:
            return
        if self._fh is None:
            return
        try:
            self._fh.flush()
            fileno = self._fh.fileno()
        except Exception:
            return
        try:
            os.fsync(fileno)
        except OSError:
            logger.warning("CsvSink fsync failed", exc_info=True)
            with self._stats_lock:
                self._write_errors += 1
            return
        with self._stats_lock:
            self._fsync_count += 1
            self._last_fsync_ts = now
