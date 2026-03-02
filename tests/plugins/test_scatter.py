"""Tests for voltage-current scatter plugin timestamp alignment."""

from __future__ import annotations

import numpy as np

from src.core.models import ReadMode, SampleChunk
from src.plugins.scatter import VoltageCurrentScatterPlugin


def _chunk(signal_id: str, t0: float, dt: float | None, values: list[float]) -> SampleChunk:
    return SampleChunk(
        signal_id=signal_id,
        t0=t0,
        dt=dt,
        values=np.asarray(values, dtype=float),
        mode=ReadMode.BUFFERED if dt else ReadMode.SINGLE,
        meta={"source": "test"},
    )


def test_scatter_plugin_matches_asynchronous_samples_nearest_time():
    plugin = VoltageCurrentScatterPlugin(
        {
            "inputs": ["v_sig", "i_sig"],
            "outputs": [{"id": "iv_scatter"}],
            "params": {"match_tolerance_s": 0.03},
        }
    )

    v_chunk = _chunk("v_sig", t0=10.0, dt=0.1, values=[1.0, 2.0, 3.0])
    i_chunk = _chunk("i_sig", t0=10.02, dt=0.1, values=[0.1, 0.2, 0.3])

    outputs = plugin.process({"v_sig": v_chunk, "i_sig": i_chunk})

    assert len(outputs) == 1
    out = outputs[0]
    assert out.values.shape == (3, 3)
    assert out.meta["columns"] == ["timestamp", "current", "voltage"]

    # Scatter format is [timestamp, current, voltage].
    np.testing.assert_allclose(out.values[:, 1], np.array([0.1, 0.2, 0.3]))
    np.testing.assert_allclose(out.values[:, 2], np.array([1.0, 2.0, 3.0]))
    assert np.all(np.diff(out.values[:, 0]) >= 0.0)


def test_scatter_plugin_buffers_across_calls_until_other_signal_arrives():
    plugin = VoltageCurrentScatterPlugin(
        {
            "inputs": ["v_sig", "i_sig"],
            "outputs": [{"id": "iv_scatter"}],
            "params": {"match_tolerance_s": 0.03},
        }
    )

    v_chunk = _chunk("v_sig", t0=1.0, dt=0.1, values=[5.0, 6.0])
    i_chunk = _chunk("i_sig", t0=1.02, dt=0.1, values=[0.5, 0.6])

    assert plugin.process({"v_sig": v_chunk}) == []
    outputs = plugin.process({"i_sig": i_chunk})

    assert len(outputs) == 1
    out = outputs[0]
    assert out.values.shape == (2, 3)
    np.testing.assert_allclose(out.values[:, 1], np.array([0.5, 0.6]))
    np.testing.assert_allclose(out.values[:, 2], np.array([5.0, 6.0]))


def test_scatter_plugin_enforces_one_to_one_pairing():
    plugin = VoltageCurrentScatterPlugin(
        {
            "inputs": ["v_sig", "i_sig"],
            "outputs": [{"id": "iv_scatter"}],
            "params": {"match_tolerance_s": 0.02},
        }
    )

    # Three voltage points can all see one current point inside tolerance.
    # One-to-one matching must emit only one pair.
    v_chunk = _chunk("v_sig", t0=0.0, dt=0.01, values=[10.0, 20.0, 30.0])
    i_chunk = _chunk("i_sig", t0=0.015, dt=None, values=[1.5])

    outputs = plugin.process({"v_sig": v_chunk, "i_sig": i_chunk})

    assert len(outputs) == 1
    out = outputs[0]
    assert out.values.shape == (1, 3)
    np.testing.assert_allclose(out.values[0, 1], 1.5)  # X axis current
    np.testing.assert_allclose(out.values[0, 2], 20.0)  # Y axis voltage
