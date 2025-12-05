from __future__ import annotations

import numpy as np
import time

from src.core.models import ReadMode, SampleBatch
from src.core.sinks.ui.aggregator import DataAggregator, MinMaxDecimator, RasterDecimator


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
