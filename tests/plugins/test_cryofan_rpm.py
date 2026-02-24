"""Tests for Cryofan RPM Plugin."""

import numpy as np

from src.core.models import ReadMode, SampleChunk
from src.plugins.cryofan_rpm import CryofanRpmPlugin


def test_plugin_describe():
    desc = CryofanRpmPlugin.describe()
    assert "description" in desc
    assert len(desc["inputs"]) == 1
    assert len(desc["outputs"]) == 1
    assert any(p["name"] == "scale" for p in desc["params"])


def test_plugin_process_scales_values():
    config = {
        "inputs": ["cryo_voltage"],
        "outputs": [{"id": "cryo_rpm"}],
        "params": {"scale": 5500.0},
    }
    plugin = CryofanRpmPlugin(config)

    chunk = SampleChunk(
        signal_id="cryo_voltage",
        t0=1.0,
        dt=0.1,
        values=np.array([1.0, 2.0, 0.0]),
        mode=ReadMode.BUFFERED,
        meta={"source": "test"},
    )

    outputs = plugin.process({"cryo_voltage": chunk})
    assert len(outputs) == 1
    out = outputs[0]
    np.testing.assert_allclose(out.values, np.array([5500.0, 11000.0, 0.0]))
    assert out.signal_id == "cryo_rpm"
    assert out.meta["derived_from"] == "cryo_voltage"
    assert out.meta["plugin"] == "cryofan_rpm"
    assert out.meta["scale"] == 5500.0


def test_plugin_process_missing_input():
    config = {
        "inputs": ["cryo_voltage"],
        "outputs": [{"id": "cryo_rpm"}],
        "params": {},
    }
    plugin = CryofanRpmPlugin(config)
    assert plugin.process({}) == []

