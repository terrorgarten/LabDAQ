from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, Protocol

import numpy as np

from src.core.models import SampleBatch


@dataclass(frozen=True)
class SeriesSnapshot:
    """Lightweight structure returned to the UI layer for plotting."""

    signal_id: str
    timestamps: np.ndarray
    values: np.ndarray
    version: int


class Decimator(Protocol):
    def apply(self, timestamps: np.ndarray, values: np.ndarray, target_points: int) -> tuple[np.ndarray, np.ndarray]:
        ...


class MinMaxDecimator:
    """Bins data and preserves envelope (min/max) for each bucket."""

    def apply(
        self,
        timestamps: np.ndarray,
        values: np.ndarray,
        target_points: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        if target_points <= 0 or timestamps.size <= target_points:
            return timestamps, values
        bin_size = max(1, timestamps.size // target_points)
        out_times: list[float] = []
        out_values: list[float] = []
        for start in range(0, timestamps.size, bin_size):
            end = min(start + bin_size, timestamps.size)
            slice_times = timestamps[start:end]
            slice_values = values[start:end]
            if slice_values.size == 0:
                continue
            local_min_idx = int(np.argmin(slice_values))
            local_max_idx = int(np.argmax(slice_values))
            out_times.append(float(slice_times[local_min_idx]))
            out_values.append(float(slice_values[local_min_idx]))
            if local_max_idx != local_min_idx:
                out_times.append(float(slice_times[local_max_idx]))
                out_values.append(float(slice_values[local_max_idx]))
        trimmed = min(len(out_times), target_points)
        return (
            np.asarray(out_times[:trimmed], dtype=float),
            np.asarray(out_values[:trimmed], dtype=float),
        )


class RasterDecimator:
    """Pass-through decimator that leaves data untouched (raw mode)."""

    def apply(
        self,
        timestamps: np.ndarray,
        values: np.ndarray,
        target_points: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        return timestamps, values


DecimatorFactory = Callable[[], Decimator]
DECIMATOR_REGISTRY: dict[str, DecimatorFactory] = {
    "minmax": MinMaxDecimator,
    "raw": RasterDecimator,
}


def create_decimator(name: str) -> Decimator:
    try:
        factory = DECIMATOR_REGISTRY[name]
    except KeyError as exc:
        raise ValueError(f"Unsupported decimation mode: {name}") from exc
    return factory()


class SignalSeries:
    def __init__(self, signal_id: str, window_seconds: float, max_points: int, decimator: Decimator) -> None:
        self.signal_id = signal_id
        self._window_seconds = window_seconds
        self._max_points = max_points
        self._decimator = decimator
        self._timestamps: deque[float] = deque()
        self._values: deque[float] = deque()
        self._dirty = False
        self._version = 0
        self._last_snapshot: SeriesSnapshot | None = None

    def ingest(self, batch: SampleBatch) -> None:
        timestamps = self._extract_timestamps(batch)
        if timestamps.size == 0:
            return
        values = np.asarray(batch.values, dtype=float)
        if values.size > self._max_points:
            timestamps, values = self._decimator.apply(timestamps, values, self._max_points)
        for t, v in zip(timestamps, values, strict=False):
            self._timestamps.append(float(t))
            self._values.append(float(v))
        self._trim()
        self._mark_dirty()

    def snapshot(self, reference_time: float | None = None) -> SeriesSnapshot | None:
         if not self._timestamps:
             return None
         self._trim(reference_time)
         if not self._timestamps:
             self._last_snapshot = None
             self._dirty = False
             return None
         if not self._dirty and self._last_snapshot is not None:
             return self._last_snapshot
         snap = SeriesSnapshot(
             signal_id=self.signal_id,
             timestamps=np.asarray(self._timestamps, dtype=np.float64),
             values=np.asarray(self._values, dtype=np.float64),
             version=self._version,
         )
         self._last_snapshot = snap
         self._dirty = False
         return snap

    def _extract_timestamps(self, batch: SampleBatch) -> np.ndarray:
        count = batch.values.size
        if count == 0:
            return np.array([], dtype=float)
        if batch.dt and batch.dt > 0:
            indices = np.arange(count, dtype=float)
            base = float(batch.t0)
            return base + (indices * float(batch.dt))
        # Fall back to stamping all samples with the batch timestamp
        base = float(batch.t0)
        return np.full(count, base, dtype=float)

    def _trim(self, reference_time: float | None = None) -> None:
        if not self._timestamps:
            return
        if reference_time is None:
            reference_time = self._timestamps[-1]
        cutoff = reference_time - self._window_seconds
        trimmed = False
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.popleft()
            self._values.popleft()
            trimmed = True
        while len(self._timestamps) > self._max_points:
            self._timestamps.popleft()
            self._values.popleft()
            trimmed = True
        if trimmed:
            self._mark_dirty()

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._version += 1


class DataAggregator:
    """Thread-safe in-memory store of UI-ready signal series."""

    def __init__(
        self,
        signal_ids: Iterable[str],
        window_seconds: float,
        max_points: int,
        decimator: Decimator | None = None,
    ) -> None:
        decimator_obj = decimator or create_decimator("minmax")
        self._series: Dict[str, SignalSeries] = {
            signal_id: SignalSeries(signal_id, window_seconds, max_points, decimator_obj)
            for signal_id in signal_ids
        }
        self._lock = threading.Lock()

    def ingest(self, batch: SampleBatch) -> None:
        series = self._series.get(batch.signal_id)
        if not series:
            return
        with self._lock:
            series.ingest(batch)

    def snapshot(self) -> Dict[str, SeriesSnapshot]:
        now = time.time()
        with self._lock:
            result: Dict[str, SeriesSnapshot] = {}
            for signal_id, series in self._series.items():
                snap = series.snapshot(now)
                if snap:
                    result[signal_id] = snap
            return result
