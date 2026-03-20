from __future__ import annotations

import time

import numpy as np
from src.core.models import ReadMode, SampleBatch
from src.core.services.live_plot.aggregator import (
    AverageDecimator,
    DataAggregator,
    LTTBDecimator,
    MinMaxDecimator,
    NthPointDecimator,
    RasterDecimator,
)


def _batch(signal_id: str, values: list[float], *, t0: float = 0.0, dt: float = 1.0) -> SampleBatch:
    return SampleBatch(
        signal_id=signal_id,
        t0=t0,
        dt=dt,
        values=np.asarray(values, dtype=float),
        mode=ReadMode.BUFFERED,
        meta={},
    )


def test_aggregator_trims_old_data() -> None:
    now = time.time()
    agg = DataAggregator(["sig"], window_seconds=5.0, max_points=100)
    agg.ingest(_batch("sig", [0, 1, 2, 3], t0=now - 4.0, dt=1.0))
    agg.ingest(_batch("sig", [4, 5, 6], t0=now + 1.0, dt=1.0))
    snapshot = agg.snapshot()
    assert "sig" in snapshot
    series = snapshot["sig"]
    assert np.all(series.timestamps >= series.timestamps[-1] - 5.0)


def test_decimator_minmax_preserves_extrema() -> None:
    decimator = MinMaxDecimator()
    times = np.linspace(0, 10, 100)
    values = np.sin(times)
    decimated_t, decimated_v = decimator.apply(times, values, target_points=10)
    assert decimated_t.size <= 10
    assert decimated_v.size == decimated_t.size
    assert np.isclose(decimated_v.max(), 1.0, atol=0.2)
    assert np.isclose(decimated_v.min(), -1.0, atol=0.2)


def test_decimator_minmax_preserves_order_and_latest_sample() -> None:
    decimator = MinMaxDecimator()
    times = np.arange(3500, dtype=float)
    values = np.sin(times / 11.0) + np.cos(times / 7.0)

    decimated_t, decimated_v = decimator.apply(times, values, target_points=2000)

    assert decimated_t.size <= 2000
    assert decimated_v.size == decimated_t.size
    assert decimated_t[0] == times[0]
    assert decimated_t[-1] == times[-1]
    assert np.all(np.diff(decimated_t) >= 0.0)


def test_aggregator_caps_points() -> None:
    now = time.time()
    agg = DataAggregator(["sig"], window_seconds=100.0, max_points=10)
    agg.ingest(_batch("sig", list(range(100)), t0=now, dt=0.1))
    snapshot = agg.snapshot()["sig"]
    assert snapshot.timestamps.size <= 10
    assert snapshot.values.size == snapshot.timestamps.size


def test_raw_decimator_passthrough() -> None:
    dec = RasterDecimator()
    times = np.array([0.0, 1.0, 2.0], dtype=float)
    vals = np.array([1.0, 2.0, 3.0], dtype=float)
    out_t, out_v = dec.apply(times, vals, target_points=1)
    assert np.array_equal(out_t, times)
    assert np.array_equal(out_v, vals)


def test_lttb_decimator_preserves_shape() -> None:
    """LTTB should preserve visual shape (peaks and valleys)."""
    dec = LTTBDecimator()
    times = np.linspace(0, 10, 1000)
    values = np.sin(times)  # Sine wave with clear peaks
    decimated_t, decimated_v = dec.apply(times, values, target_points=50)
    assert decimated_t.size == 50
    assert decimated_v.size == 50
    # First and last points should be preserved
    assert decimated_t[0] == times[0]
    assert decimated_t[-1] == times[-1]
    # Should capture extrema reasonably well
    assert decimated_v.max() > 0.8  # Sine max ~1.0
    assert decimated_v.min() < -0.8  # Sine min ~-1.0


def test_lttb_decimator_passthrough_small_data() -> None:
    """LTTB should pass through data smaller than target."""
    dec = LTTBDecimator()
    times = np.array([0.0, 1.0, 2.0], dtype=float)
    vals = np.array([1.0, 2.0, 3.0], dtype=float)
    out_t, out_v = dec.apply(times, vals, target_points=10)
    assert np.array_equal(out_t, times)
    assert np.array_equal(out_v, vals)


def test_average_decimator() -> None:
    """Average decimator should compute bucket means."""
    dec = AverageDecimator()
    times = np.arange(100, dtype=float)
    values = np.arange(100, dtype=float)
    out_t, out_v = dec.apply(times, values, target_points=10)
    assert out_t.size == 10
    assert out_v.size == 10
    assert np.isclose(out_v[0], 4.5, atol=0.5)
    assert out_t[-1] == times[-1]
    assert out_v[-1] == values[-1]


def test_nth_point_decimator() -> None:
    """Nth point decimator should keep every Nth point."""
    dec = NthPointDecimator()
    times = np.arange(100, dtype=float)
    values = np.arange(100, dtype=float)
    out_t, out_v = dec.apply(times, values, target_points=10)
    assert out_t.size == 10
    assert out_v.size == 10
    assert out_t[0] == times[0]
    assert out_t[-1] == times[-1]
    assert np.all(np.diff(out_t) >= 0.0)


def test_average_decimator_preserves_latest_and_target_count() -> None:
    dec = AverageDecimator()
    times = np.arange(3501, dtype=float)
    values = np.sin(times / 9.0)

    out_t, out_v = dec.apply(times, values, target_points=1000)

    assert out_t.size == 1000
    assert out_v.size == 1000
    assert out_t[-1] == times[-1]
    assert np.all(np.diff(out_t) >= 0.0)


def test_nth_point_decimator_preserves_latest_and_target_count() -> None:
    dec = NthPointDecimator()
    times = np.arange(3501, dtype=float)
    values = np.sin(times / 13.0)

    out_t, out_v = dec.apply(times, values, target_points=1000)

    assert out_t.size == 1000
    assert out_v.size == 1000
    assert out_t[0] == times[0]
    assert out_t[-1] == times[-1]
    assert np.all(np.diff(out_t) >= 0.0)


def test_lttb_decimator_honors_small_target_counts() -> None:
    dec = LTTBDecimator()
    times = np.arange(100, dtype=float)
    values = np.sin(times / 5.0)

    out_t, out_v = dec.apply(times, values, target_points=2)

    assert np.array_equal(out_t, np.array([times[0], times[-1]]))
    assert np.array_equal(out_v, np.array([values[0], values[-1]]))


def test_aggregator_ingest_nth_subsampling() -> None:
    """Test that ingest_nth correctly subsamples incoming data."""
    now = time.time()
    agg = DataAggregator(
        ["sig"],
        window_seconds=1000.0,
        max_points=1000,
        ingest_nth=10,  # Keep only every 10th point
    )
    # Ingest 100 points
    agg.ingest(_batch("sig", list(range(100)), t0=now, dt=1.0))
    snapshot = agg.snapshot()["sig"]
    # Should have ~10 points (every 10th)
    assert snapshot.timestamps.size == 10


def test_aggregator_display_points_decimation() -> None:
    """Test that display_points decimates at snapshot time."""
    now = time.time()
    agg = DataAggregator(
        ["sig"],
        window_seconds=1000.0,
        max_points=1000,  # Store up to 1000 points
        display_points=50,  # But only return 50 for display
    )
    # Ingest 500 points
    agg.ingest(_batch("sig", list(range(500)), t0=now, dt=1.0))
    snapshot = agg.snapshot()["sig"]
    # Should be decimated to ~50 points for display
    assert snapshot.timestamps.size <= 50


def test_aggregator_display_points_keeps_latest_timestamp() -> None:
    now = time.time()
    agg = DataAggregator(
        ["sig"],
        window_seconds=1000.0,
        max_points=5000,
        display_points=2000,
    )
    agg.ingest(_batch("sig", list(range(3500)), t0=now, dt=1.0))

    snapshot = agg.snapshot()["sig"]

    assert snapshot.timestamps.size <= 2000
    assert snapshot.timestamps[-1] == now + 3499.0


def test_aggregator_window_trim_is_exact_even_with_large_history() -> None:
    now = time.time()
    agg = DataAggregator(
        ["sig"],
        window_seconds=1000.0,
        max_points=200000,
        display_points=2000,
    )
    agg.ingest(_batch("sig", list(range(100000)), t0=now, dt=1.0))

    snapshot = agg.snapshot()["sig"]

    assert snapshot.timestamps.size == 1001
    assert snapshot.timestamps[0] == now + 99999.0 - 1000.0
    assert snapshot.timestamps[-1] == now + 99999.0


def test_aggregator_window_trim_stays_exact_after_ring_wrap() -> None:
    now = time.time()
    agg = DataAggregator(
        ["sig"],
        window_seconds=1000.0,
        max_points=5000,
        display_points=2000,
    )
    agg.ingest(_batch("sig", list(range(15000)), t0=now, dt=1.0))

    snapshot = agg.snapshot()["sig"]

    assert snapshot.timestamps.size == 1001
    assert snapshot.timestamps[0] == now + 14999.0 - 1000.0
    assert snapshot.timestamps[-1] == now + 14999.0


def test_aggregator_long_run_simulation() -> None:
    """Simulate a 24-hour run at 1Hz with ingest subsampling."""
    now = time.time()
    # For a 24h window at 1Hz = 86400 points
    # With ingest_nth=10, we store ~8640 points
    # With display_points=2000, we return ~2000 for plotting
    agg = DataAggregator(
        ["sig"],
        window_seconds=86400.0,  # 24 hours
        max_points=10000,
        ingest_nth=10,
        display_points=2000,
    )

    # Simulate ingesting 1 hour of data at 1Hz (3600 samples)
    batch_values = list(range(3600))
    agg.ingest(_batch("sig", batch_values, t0=now, dt=1.0))

    snapshot = agg.snapshot()["sig"]
    # Should be decimated appropriately
    assert snapshot.timestamps.size <= 2000
    assert snapshot.values.size == snapshot.timestamps.size


def test_aggregator_synthetic_24h_time_scaled() -> None:
    """Simulate a 24h window with time-scaled inputs (1 sample/minute)."""
    now = time.time()
    samples = 24 * 60  # 1 sample per minute
    dt_seconds = 60.0
    agg = DataAggregator(
        ["sig"],
        window_seconds=24 * 60 * 60.0,
        max_points=2000,
        ingest_nth=1,
        display_points=2000,
    )

    values = list(range(samples))
    agg.ingest(_batch("sig", values, t0=now, dt=dt_seconds))
    snapshot = agg.snapshot()["sig"]

    assert snapshot.timestamps.size == samples
    assert snapshot.values.size == snapshot.timestamps.size

    span = snapshot.timestamps[-1] - snapshot.timestamps[0]
    assert span >= (24 * 60 * 60.0) - dt_seconds


def test_aggregator_bounds_decimator_input_on_large_series() -> None:
    class SpyDecimator:
        def __init__(self) -> None:
            self.last_input_size = 0

        def apply(self, timestamps: np.ndarray, values: np.ndarray, target_points: int):
            self.last_input_size = int(timestamps.size)
            if timestamps.size <= target_points:
                return timestamps, values
            idx = np.linspace(0, timestamps.size - 1, target_points, dtype=int)
            return timestamps[idx], values[idx]

    now = time.time()
    spy = SpyDecimator()
    display_points = 1000
    agg = DataAggregator(
        ["sig"],
        window_seconds=86400.0,
        max_points=100000,
        decimator=spy,
        display_points=display_points,
    )
    agg.ingest(_batch("sig", list(range(100000)), t0=now, dt=1.0))
    snapshot = agg.snapshot()["sig"]

    assert snapshot.timestamps.size <= display_points
    assert spy.last_input_size <= display_points * 4 + 2
