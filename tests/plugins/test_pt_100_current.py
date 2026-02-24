"""Tests for PT100 current plugin."""

import numpy as np

from src.core.models import ReadMode, SampleChunk
from src.plugins.pt_100_current import Pt100CurrentPlugin


def test_plugin_describe():
    desc = Pt100CurrentPlugin.describe()
    assert "description" in desc
    assert len(desc["inputs"]) == 1
    assert len(desc["outputs"]) == 1
    assert any(p["name"] == "resistance_ohms" for p in desc["params"])


def test_plugin_process_divides_by_resistance():
    config = {
        "inputs": ["pt100_voltage"],
        "outputs": [{"id": "pt100_current"}],
        "params": {"resistance_ohms": 2.0},
    }
    plugin = Pt100CurrentPlugin(config)

    chunk = SampleChunk(
        signal_id="pt100_voltage",
        t0=0.0,
        dt=0.1,
        values=np.array([2.0, 4.0, 0.0]),
        mode=ReadMode.BUFFERED,
        meta={"source": "test"},
    )

    outputs = plugin.process({"pt100_voltage": chunk})
    assert len(outputs) == 1
    out = outputs[0]
    np.testing.assert_allclose(out.values, np.array([1.0, 2.0, 0.0]))
    assert out.signal_id == "pt100_current"
    assert out.meta["derived_from"] == "pt100_voltage"
    assert out.meta["plugin"] == "pt_100_current"
    assert out.meta["resistance_ohms"] == 2.0


def test_plugin_process_missing_input():
    config = {
        "inputs": ["pt100_voltage"],
        "outputs": [{"id": "pt100_current"}],
        "params": {},
    }
    plugin = Pt100CurrentPlugin(config)
    assert plugin.process({}) == []

