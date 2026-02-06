"""Tests for Pt100 Resistance Plugin"""
import numpy as np
import pytest
from src.core.models import ReadMode, SampleChunk
from src.plugins.pt100 import (
    Pt100ResistancePlugin,
    calculate_pt100_temperature,
)


class TestPt100ResistancePlugin:
    """Test Pt100 Resistance Plugin."""

    def test_plugin_describe(self):
        """Test plugin description."""
        desc = Pt100ResistancePlugin.describe()
        assert "description" in desc
        assert "inputs" in desc
        assert len(desc["inputs"]) == 1
        assert desc["inputs"][0]["type"] == "signal"
        assert "outputs" in desc
        assert "params" in desc

    def test_init_plugin(self):
        """Test plugin initialization."""
        config = {
            "inputs": ["res_signal"],
            "outputs": [{"id": "temp_out"}],
            "params": {}
        }
        plugin = Pt100ResistancePlugin(config)
        assert plugin.input_signals == ["res_signal"]
        assert plugin.output_signals == ["temp_out"]

    def test_process_valid_resistance(self):
        """Test processing valid resistance chunk (approx 100 Ohm for ~273K)."""
        config = {
            "inputs": ["res_signal"],
            "outputs": [{"id": "temp_out"}],
            "params": {}
        }
        plugin = Pt100ResistancePlugin(config)

        # 100 Ohm is roughly 0 degC = 273.15 K
        r_vals = np.array([100.0])

        chunk = SampleChunk(
            signal_id="res_signal",
            t0=0.0,
            dt=0.1,
            values=r_vals,
            mode=ReadMode.BUFFERED,
            meta={}
        )

        inputs = {"res_signal": chunk}
        outputs = plugin.process(inputs)

        assert len(outputs) == 1
        out_chunk = outputs[0]
        assert out_chunk.signal_id == "temp_out"

        # Check temperature is close to 273 K for 100 Ohm
        # (Exact value depends on calibration curve used, but should be close)
        val = out_chunk.values[0]
        assert 270.0 < val < 275.0

        # Check metadata
        assert out_chunk.meta["plugin"] == "pt100_resistance"

    def test_process_invalid_resistance(self):
        """Test processing with invalid resistance (too high, too low, NaN)."""
        config = {
            "inputs": ["res_signal"],
            "outputs": [{"id": "temp_out"}],
            "params": {}
        }
        plugin = Pt100ResistancePlugin(config)

        # 0.05 is too low, 600 is too high, NaN is NaN
        r_vals = np.array([0.05, 600.0, np.nan])
        chunk = SampleChunk(
            signal_id="res_signal",
            t0=0.0,
            dt=0.1,
            values=r_vals,
            mode=ReadMode.BUFFERED,
            meta={}
        )

        outputs = plugin.process({"res_signal": chunk})
        assert len(outputs) == 1
        assert np.all(np.isnan(outputs[0].values))


class TestPt100Calculation:
    """Test PT100 calculation function directly."""

    def test_calculation(self):
        # 100 Ohm -> ~273K
        # 20 Ohm -> cryogenic
        r = np.array([100.0, 20.0])
        t = calculate_pt100_temperature(r)

        assert not np.isnan(t[0])
        assert not np.isnan(t[1])
        assert t[0] > t[1]  # Expect higher R -> higher T for PT100

