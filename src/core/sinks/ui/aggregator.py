from __future__ import annotations

import threading
import time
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
    """Bins data and preserves envelope (min/max) for each bucket.
    
    Vectorized implementation for high performance.
    """

    def apply(
        self,
        timestamps: np.ndarray,
        values: np.ndarray,
        target_points: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        if target_points <= 0 or timestamps.size <= target_points:
            return timestamps, values
        
        # OPTIMIZED: Use numpy operations instead of Python loops
        n_samples = timestamps.size
        bin_size = max(1, n_samples // target_points)
        n_bins = n_samples // bin_size
        
        # Truncate to fit evenly into bins
        truncate = n_bins * bin_size
        ts_binned = timestamps[:truncate].reshape(n_bins, bin_size)
        val_binned = values[:truncate].reshape(n_bins, bin_size)
        
        # Find min/max indices within each bin
        min_indices = np.argmin(val_binned, axis=1)
        max_indices = np.argmax(val_binned, axis=1)
        
        # Extract min/max values and timestamps
        bin_range = np.arange(n_bins)
        min_times = ts_binned[bin_range, min_indices]
        min_values = val_binned[bin_range, min_indices]
        max_times = ts_binned[bin_range, max_indices]
        max_values = val_binned[bin_range, max_indices]
        
        # Interleave min and max (preserves envelope)
        out_times = np.empty(n_bins * 2, dtype=np.float64)
        out_values = np.empty(n_bins * 2, dtype=np.float64)
        out_times[0::2] = min_times
        out_times[1::2] = max_times
        out_values[0::2] = min_values
        out_values[1::2] = max_values
        
        # Limit to target_points
        if out_times.size > target_points:
            out_times = out_times[:target_points]
            out_values = out_values[:target_points]
        
        return out_times, out_values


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

        # RING BUFFER: Pre-allocated fixed-size arrays (like old DAQ system)
        # This eliminates concatenation overhead and enables O(1) writes
        self._timestamps: np.ndarray = np.zeros(max_points, dtype=np.float64)
        self._values: np.ndarray = np.zeros(max_points, dtype=np.float64)
        self._write_idx = 0  # Current write position
        self._size = 0  # Number of valid samples (0 to max_points)

        self._is_scatter = False  # Flag to track if this is scatter data
        self._dirty = False
        self._version = 0
        self._last_snapshot: SeriesSnapshot | None = None

    def ingest(self, batch: SampleBatch) -> None:
        timestamps = self._extract_timestamps(batch)
        if timestamps.size == 0:
            return
        values = np.asarray(batch.values, dtype=float)

        # Detect if this is scatter data (2D) or time series (1D)
        if values.ndim == 2:
            self._is_scatter = True
            # Scatter data: for now, just store latest point (simplified for performance)
            # TODO: Implement proper 2D ring buffer if needed
            if len(timestamps) > 0:
                idx = self._write_idx % self._max_points
                self._timestamps[idx] = timestamps[-1]
                self._values[idx] = 0  # Placeholder - scatter needs special handling
                self._write_idx += 1
                self._size = min(self._size + 1, self._max_points)
        else:
            self._is_scatter = False
            new_values = values.ravel()
            new_timestamps = timestamps.ravel()

            # RING BUFFER WRITE: O(1) per sample, no concatenation!
            # This is the key performance optimization from old DAQ
            for t, v in zip(new_timestamps, new_values):
                idx = self._write_idx % self._max_points
                self._timestamps[idx] = t
                self._values[idx] = v
                self._write_idx += 1
                self._size = min(self._size + 1, self._max_points)

        self._mark_dirty()

    def snapshot(self, reference_time: float | None = None) -> SeriesSnapshot | None:
         if self._size == 0:
             return None

         if not self._dirty and self._last_snapshot is not None:
             return self._last_snapshot

         # RING BUFFER UNWRAP: Return data in chronological order
         if self._size < self._max_points:
             # Buffer not full yet, data is in order from 0 to _size
             timestamps_view = self._timestamps[:self._size].copy()
             values_view = self._values[:self._size].copy()
         else:
             # Buffer wrapped around, need to unwrap
             # Data order: [write_idx...end] + [0...write_idx]
             idx = self._write_idx % self._max_points
             timestamps_view = np.concatenate([self._timestamps[idx:], self._timestamps[:idx]])
             values_view = np.concatenate([self._values[idx:], self._values[:idx]])

         snap = SeriesSnapshot(
             signal_id=self.signal_id,
             timestamps=timestamps_view,
             values=values_view,
             version=self._version,
         )
         self._last_snapshot = snap
         self._dirty = False
         return snap

    def _extract_timestamps(self, batch: SampleBatch) -> np.ndarray:
        values_array = np.asarray(batch.values)
        if values_array.ndim == 2:
            count = values_array.shape[0]
        else:
            count = values_array.size

        if count == 0:
            return np.array([], dtype=float)
        if batch.dt and batch.dt > 0:
            indices = np.arange(count, dtype=float)
            base = float(batch.t0)
            return base + (indices * float(batch.dt))
        # Fall back to stamping all samples with the batch timestamp
        base = float(batch.t0)
        return np.full(count, base, dtype=float)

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
