from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, Protocol

import numpy as np

from src.core.contracts import SampleBatch


@dataclass(frozen=True)
class SeriesSnapshot:
    """Lightweight structure returned to the UI layer for plotting."""

    signal_id: str
    timestamps: np.ndarray
    values: np.ndarray
    version: int


class Decimator(Protocol):
    def apply(
        self, timestamps: np.ndarray, values: np.ndarray, target_points: int
    ) -> tuple[np.ndarray, np.ndarray]: ...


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


class NthPointDecimator:
    """Simple decimator that keeps every Nth point."""

    def apply(
        self,
        timestamps: np.ndarray,
        values: np.ndarray,
        target_points: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        if target_points <= 0 or timestamps.size <= target_points:
            return timestamps, values
        step = max(1, timestamps.size // target_points)
        return timestamps[::step], values[::step]


class AverageDecimator:
    """Decimator that averages values within each bucket."""

    def apply(
        self,
        timestamps: np.ndarray,
        values: np.ndarray,
        target_points: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        if target_points <= 0 or timestamps.size <= target_points:
            return timestamps, values

        n_samples = timestamps.size
        bin_size = max(1, n_samples // target_points)
        n_bins = n_samples // bin_size
        truncate = n_bins * bin_size

        ts_binned = timestamps[:truncate].reshape(n_bins, bin_size)
        val_binned = values[:truncate].reshape(n_bins, bin_size)

        out_times = ts_binned.mean(axis=1)
        out_values = val_binned.mean(axis=1)

        return out_times, out_values


class LTTBDecimator:
    """Largest Triangle Three Buckets - optimal visual decimation algorithm.

    Preserves visual appearance by keeping points that form the largest triangles
    with their neighbors. Best for smooth visual representation of large datasets.
    Reference: https://skemman.is/bitstream/1946/15343/3/SS_MSthesis.pdf
    """

    def apply(
        self,
        timestamps: np.ndarray,
        values: np.ndarray,
        target_points: int,
    ) -> tuple[np.ndarray, np.ndarray]:
        if target_points <= 2 or timestamps.size <= target_points:
            return timestamps, values

        n = timestamps.size
        if n > target_points * 10:
            pre_target = min(n, target_points * 4)
            dec_t, dec_v = MinMaxDecimator().apply(timestamps, values, pre_target)
            if dec_t.size >= 2:
                dec_t[0] = timestamps[0]
                dec_v[0] = values[0]
                dec_t[-1] = timestamps[-1]
                dec_v[-1] = values[-1]
            timestamps, values = dec_t, dec_v
            n = timestamps.size

        out_times = np.zeros(target_points, dtype=np.float64)
        out_values = np.zeros(target_points, dtype=np.float64)

        # Always include first and last point
        out_times[0] = timestamps[0]
        out_values[0] = values[0]
        out_times[-1] = timestamps[-1]
        out_values[-1] = values[-1]

        # Bucket size (excluding first and last)
        bucket_size = (n - 2) / (target_points - 2)

        a_idx = 0  # Index of point in bucket A (previous bucket's selected point)

        for i in range(target_points - 2):
            # Bucket B: current bucket (find best point)
            b_start = int((i + 1) * bucket_size) + 1
            b_end = min(int((i + 2) * bucket_size) + 1, n - 1)

            # Bucket C: next bucket (calculate average)
            c_start = int((i + 2) * bucket_size) + 1
            c_end = min(int((i + 3) * bucket_size) + 1, n)
            if c_start >= n:
                c_start = n - 1
            if c_end > n:
                c_end = n

            # Average of bucket C
            avg_t = np.mean(timestamps[c_start:c_end])
            avg_v = np.mean(values[c_start:c_end])

            # Find point in bucket B that forms largest triangle
            max_area = -1.0
            best_idx = b_start

            a_t = timestamps[a_idx]
            a_v = values[a_idx]

            for j in range(b_start, b_end):
                # Triangle area calculation (simplified - just proportional)
                area = abs(
                    (a_t - avg_t) * (values[j] - a_v) - (a_t - timestamps[j]) * (avg_v - a_v)
                )
                if area > max_area:
                    max_area = area
                    best_idx = j

            out_times[i + 1] = timestamps[best_idx]
            out_values[i + 1] = values[best_idx]
            a_idx = best_idx

        return out_times, out_values


DecimatorFactory = Callable[[], Decimator]
DECIMATOR_REGISTRY: dict[str, DecimatorFactory] = {
    "minmax": MinMaxDecimator,
    "raw": RasterDecimator,
    "lttb": LTTBDecimator,
    "average": AverageDecimator,
    "nth": NthPointDecimator,
}


def create_decimator(name: str) -> Decimator:
    try:
        factory = DECIMATOR_REGISTRY[name]
    except KeyError as exc:
        raise ValueError(f"Unsupported decimation mode: {name}") from exc
    return factory()


class SignalSeries:
    def __init__(
        self,
        signal_id: str,
        window_seconds: float,
        max_points: int,
        decimator: Decimator,
        ingest_nth: int = 1,
        display_points: int | None = None,
    ) -> None:
        self.signal_id = signal_id
        self._window_seconds = window_seconds
        self._max_points = max_points
        self._decimator = decimator
        self._ingest_nth = max(1, ingest_nth)  # Subsample every Nth point on ingest
        self._display_points = display_points or max_points  # Points to return in snapshot
        self._ingest_counter = 0  # Track position for Nth-point subsampling

        # RING BUFFER: Pre-allocated fixed-size arrays (like old DAQ system)
        # This eliminates concatenation overhead and enables O(1) writes
        self._timestamps: np.ndarray = np.zeros(max_points, dtype=np.float64)
        self._values: np.ndarray = np.zeros(max_points, dtype=np.float64)
        self._scatter_values: np.ndarray | None = None
        self._scatter_cols: int | None = None
        self._write_idx = 0  # Current write position
        self._size = 0  # Number of valid samples (0 to max_points)

        self._is_scatter = False  # Flag to track if this is scatter data
        self._dirty = False
        self._version = 0
        self._last_snapshot: SeriesSnapshot | None = None

    def ingest(self, batch: SampleBatch) -> None:
        values = np.asarray(batch.values, dtype=float)

        is_scatter = batch.kind == "scatter" or values.ndim == 2
        if is_scatter:
            if values.ndim != 2:
                # Malformed scatter payload; ignore.
                return

            self._is_scatter = True
            cols = int(values.shape[1])
            if self._scatter_values is None or self._scatter_cols != cols:
                self._scatter_cols = cols
                self._scatter_values = np.zeros((self._max_points, cols), dtype=np.float64)
                self._timestamps = np.zeros(self._max_points, dtype=np.float64)
                self._write_idx = 0
                self._size = 0

            # Prefer first column as timestamp for scatter payloads shaped like [t, x, y, ...]
            timestamps = values[:, 0].astype(np.float64, copy=False)
            if timestamps.size == 0:
                return

            for row_ts, row in zip(timestamps, values, strict=False):
                # Apply ingest-time subsampling
                self._ingest_counter += 1
                if self._ingest_counter % self._ingest_nth != 0:
                    continue

                idx = self._write_idx % self._max_points
                self._timestamps[idx] = float(row_ts)
                self._scatter_values[idx, :] = row
                self._write_idx += 1
                self._size = min(self._size + 1, self._max_points)
        else:
            self._is_scatter = False
            timestamps = self._extract_timestamps(batch)
            if timestamps.size == 0:
                return
            new_values = values.ravel()
            new_timestamps = timestamps.ravel()

            # RING BUFFER WRITE with ingest-time subsampling
            for t, v in zip(new_timestamps, new_values, strict=False):
                # Apply ingest-time subsampling
                self._ingest_counter += 1
                if self._ingest_counter % self._ingest_nth != 0:
                    continue

                idx = self._write_idx % self._max_points
                self._timestamps[idx] = t
                self._values[idx] = v
                self._write_idx += 1
                self._size = min(self._size + 1, self._max_points)

        self._mark_dirty()

    def _sample_ring_indices(self, limit: int | None = None) -> np.ndarray:
        """Return chronological ring indices, optionally downsampled to `limit`."""
        size = self._size
        if size <= 0:
            return np.array([], dtype=np.int64)

        if self._size < self._max_points:
            start = 0
        else:
            start = self._write_idx % self._max_points

        if limit is None or limit <= 0 or size <= limit:
            offsets = np.arange(size, dtype=np.int64)
        else:
            step = max(1, size // limit)
            offsets = np.arange(0, size, step, dtype=np.int64)
            # Preserve tail fidelity for window cutoff and trend continuity.
            if offsets.size == 0 or offsets[-1] != size - 1:
                offsets = np.append(offsets, size - 1)

        return (start + offsets) % self._max_points

    def snapshot(self, reference_time: float | None = None) -> SeriesSnapshot | None:
        if self._size == 0:
            return None

        if not self._dirty and self._last_snapshot is not None:
            return self._last_snapshot

        # Bound per-refresh extraction cost for very large rings in display-decimated mode.
        # We keep a coarse chronological sample, then run the configured decimator as final pass.
        should_pre_sample = (
            not self._is_scatter
            and self._display_points > 0
            and self._size > (self._display_points * 6)
        )

        if should_pre_sample:
            pre_limit = max(self._display_points * 4, self._display_points + 2)
            ring_indices = self._sample_ring_indices(limit=pre_limit)
        else:
            ring_indices = self._sample_ring_indices(limit=None)

        timestamps_view = self._timestamps[ring_indices].copy()
        if self._is_scatter and self._scatter_values is not None:
            values_view: np.ndarray = self._scatter_values[ring_indices, :].copy()
        else:
            values_view = self._values[ring_indices].copy()

        # Window trimming (use last sample as reference for deterministic behavior)
        if timestamps_view.size and self._window_seconds > 0:
            cutoff = float(timestamps_view[-1]) - float(self._window_seconds)
            keep = timestamps_view >= cutoff
            timestamps_view = timestamps_view[keep]
            values_view = values_view[keep]

        # Apply decimation for display if we have more points than display_points
        # Only decimate non-scatter 1D data
        if (
            not self._is_scatter
            and timestamps_view.size > self._display_points
            and values_view.ndim == 1
        ):
            timestamps_view, values_view = self._decimator.apply(
                timestamps_view, values_view, self._display_points
            )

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
        ingest_nth: int = 1,
        display_points: int | None = None,
    ) -> None:
        decimator_obj = decimator or create_decimator("minmax")
        self._series: Dict[str, SignalSeries] = {
            signal_id: SignalSeries(
                signal_id,
                window_seconds,
                max_points,
                decimator_obj,
                ingest_nth=ingest_nth,
                display_points=display_points,
            )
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
