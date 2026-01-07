from __future__ import annotations

import csv
import logging
import threading
from collections import deque
from pathlib import Path
from typing import Deque, Optional

from src.core.bus.base import AbstractBus, Subscription
from src.core.models import SampleBatch, SampleChunk

from .base import BaseSink

logger = logging.getLogger(__name__)


class CsvSink(BaseSink):
    """Batching CSV sink that writes a single wide-format file for all signals."""

    def __init__(
        self,
        directory: str,
        filename: str = "labdaq.csv",
        flush_every: int = 50,
        topic_prefix: str = "data.",
        auto_timestamp: bool = False,
    ) -> None:
        self.directory = Path(directory)
        self.flush_every = max(1, flush_every)
        self.topic_prefix = topic_prefix
        
        # Apply timestamp prefix if requested
        if auto_timestamp:
            from datetime import datetime
            timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            self.filename = f"{timestamp}_{filename}"
        else:
            self.filename = filename
        
        self._subscription: Optional[Subscription] = None
        self._buffer: Deque[SampleChunk] = deque()
        self._buffer_lock = threading.Lock()
        self._writer_lock = threading.Lock()
        self._file: Optional[Path] = None
        self._csv_writer: Optional[csv.DictWriter] = None
        self._fh = None

    def attach(self, bus: AbstractBus) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        file_path = self.directory / self.filename
        self._fh = open(file_path, "a", newline="", encoding="utf-8")
        self._csv_writer = None  # lazy init when first row arrives
        self._subscription = bus.subscribe(self.topic_prefix, self._handle_chunk)
        logger.info("CsvSink subscribed to %s*, writing %s", self.topic_prefix, file_path)

    def detach(self) -> None:
        if self._subscription:
            self._subscription.unsubscribe()
            self._subscription = None
        self._flush(force=True)
        if self._fh:
            self._fh.close()
            self._fh = None
        self._csv_writer = None

    def _handle_chunk(self, topic: str, chunk: SampleChunk | SampleBatch) -> None:
        should_flush = False
        with self._buffer_lock:
            self._buffer.append(chunk)
            if len(self._buffer) >= self.flush_every:
                should_flush = True
        if should_flush:
            self._flush()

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
            for chunk in rows:
                self._write_chunk(chunk)
            if self._fh:
                self._fh.flush()

    def _create_writer(self) -> csv.DictWriter:
        assert self._fh is not None
        fieldnames = ["timestamp", "signal_id", "mode", "dt", "value_index", "value", "value_x", "value_y", "rtt_ms"]
        writer = csv.DictWriter(self._fh, fieldnames=fieldnames)
        if self._fh.tell() == 0:
            writer.writeheader()
        return writer

    def _write_chunk(self, chunk: SampleChunk | SampleBatch) -> None:
        import numpy as np
        assert self._csv_writer is not None

        # Check if this is scatter data (2D array)
        values_array = np.asarray(chunk.values)
        is_scatter = values_array.ndim == 2 and values_array.shape[1] >= 3

        if is_scatter:
            # Scatter data: each row is [timestamp, x_value, y_value]
            for idx, row_data in enumerate(values_array):
                csv_row = {
                    "timestamp": row_data[0],  # Use timestamp from scatter data
                    "signal_id": chunk.signal_id,
                    "mode": chunk.mode.value,
                    "dt": chunk.dt or "",
                    "value_index": idx,
                    "value": "",  # Leave blank for scatter
                    "value_x": row_data[1],  # X coordinate (e.g., voltage)
                    "value_y": row_data[2],  # Y coordinate (e.g., current)
                    "rtt_ms": chunk.rtt_ms if chunk.rtt_ms is not None else "",
                }
                self._csv_writer.writerow(csv_row)
        else:
            # Time series data: regular 1D values
            for idx, value in enumerate(chunk.values):
                row = {
                    "timestamp": chunk.t0 + (chunk.dt * idx if chunk.dt else 0.0),
                    "signal_id": chunk.signal_id,
                    "mode": chunk.mode.value,
                    "dt": chunk.dt or "",
                    "value_index": idx,
                    "value": value,
                    "value_x": "",  # Blank for time series
                    "value_y": "",  # Blank for time series
                    "rtt_ms": chunk.rtt_ms if chunk.rtt_ms is not None else "",
                }
                self._csv_writer.writerow(row)
