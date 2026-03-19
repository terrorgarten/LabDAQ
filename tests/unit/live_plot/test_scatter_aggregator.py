"""Tests for scatter data handling in UI aggregator."""

from __future__ import annotations

import time

import numpy as np
from src.core.models import ReadMode, SampleBatch
from src.core.services.live_plot.aggregator import DataAggregator, MinMaxDecimator


def test_aggregator_handles_scatter_data():
    """Test that aggregator can ingest and snapshot 2D scatter data."""
    agg = DataAggregator(
        signal_ids=["iv_scatter"],
        window_seconds=10.0,
        max_points=100,
        decimator=MinMaxDecimator(),
    )

    # Create scatter data: shape (N, 3) for [timestamp, current, voltage]
    scatter_data = np.array(
        [
            [1.0, 0.1, 0.5],
            [2.0, 0.2, 1.0],
            [3.0, 0.3, 1.5],
        ],
        dtype=float,
    )

    batch = SampleBatch(
        signal_id="iv_scatter",
        t0=time.time(),
        dt=None,
        values=scatter_data,
        mode=ReadMode.SINGLE,
        meta={"kind": "scatter"},
        kind="scatter",
    )

    agg.ingest(batch)
    snapshot = agg.snapshot()

    assert "iv_scatter" in snapshot
    snap = snapshot["iv_scatter"]

    # Values should be 2D array
    assert snap.values.ndim == 2
    assert snap.values.shape == (3, 3)

    # Check data integrity
    np.testing.assert_array_almost_equal(snap.values, scatter_data)


def test_aggregator_handles_mixed_time_series_and_scatter():
    """Test that aggregator can handle both time series and scatter signals."""
    agg = DataAggregator(
        signal_ids=["voltage", "iv_scatter"],
        window_seconds=10.0,
        max_points=100,
        decimator=MinMaxDecimator(),
    )

    # Time series data (1D)
    voltage_batch = SampleBatch(
        signal_id="voltage",
        t0=time.time(),
        dt=0.1,
        values=np.array([1.0, 2.0, 3.0]),
        mode=ReadMode.SINGLE,
        meta={},
        kind="time_series",
    )

    # Scatter data (2D)
    scatter_data = np.array(
        [
            [1.0, 0.1, 0.5],
            [2.0, 0.2, 1.0],
        ],
        dtype=float,
    )

    scatter_batch = SampleBatch(
        signal_id="iv_scatter",
        t0=time.time(),
        dt=None,
        values=scatter_data,
        mode=ReadMode.SINGLE,
        meta={"kind": "scatter"},
        kind="scatter",
    )

    agg.ingest(voltage_batch)
    agg.ingest(scatter_batch)

    snapshot = agg.snapshot()

    # Time series should be 1D
    assert snapshot["voltage"].values.ndim == 1
    assert snapshot["voltage"].values.shape == (3,)

    # Scatter should be 2D
    assert snapshot["iv_scatter"].values.ndim == 2
    assert snapshot["iv_scatter"].values.shape == (2, 3)


def test_scatter_data_trimming():
    """Test that scatter data is properly trimmed when exceeding max_points."""
    agg = DataAggregator(
        signal_ids=["iv_scatter"],
        window_seconds=10.0,
        max_points=5,  # Small limit
        decimator=MinMaxDecimator(),
    )

    # Create 10 scatter points (exceeds max_points)
    scatter_data = np.array(
        [[float(i), float(i) * 0.5, float(i) * 0.1] for i in range(10)], dtype=float
    )

    batch = SampleBatch(
        signal_id="iv_scatter",
        t0=time.time(),
        dt=None,
        values=scatter_data,
        mode=ReadMode.SINGLE,
        meta={"kind": "scatter"},
        kind="scatter",
    )

    agg.ingest(batch)
    snapshot = agg.snapshot()

    # Should keep only the most recent 5 points
    assert snapshot["iv_scatter"].values.shape[0] == 5

    # Should be the last 5 rows
    expected = scatter_data[-5:]
    np.testing.assert_array_almost_equal(snapshot["iv_scatter"].values, expected)
