"""Tests for Resistance Temperature Plugin"""
import numpy as np
import pytest
from src.core.models import ReadMode, SampleChunk
from src.plugins.resistance_temp import (
    ResistanceTempPlugin,
    calculate_tvo_temperature,
)


class TestResistanceTempPlugin:
    """Test Resistance Temperature Plugin."""

    def test_plugin_describe(self):
        """Test plugin description."""
        desc = ResistanceTempPlugin.describe()
        assert "description" in desc
        assert "inputs" in desc
        assert len(desc["inputs"]) == 1
        assert desc["inputs"][0]["type"] == "signal"
        assert "outputs" in desc
        assert "params" in desc

        # Check serial number param validity
        param_names = [p["name"] for p in desc["params"]]
        assert "serial_number" in param_names

        serial_param = next(p for p in desc["params"] if p["name"] == "serial_number")
        assert serial_param["type"] == "choice"
        assert len(serial_param["choices"]) > 0

    def test_init_plugin(self):
        """Test plugin initialization."""
        config = {
            "inputs": ["res_signal"],
            "outputs": [{"id": "temp_out"}],
            "params": {"serial_number": 1}
        }
        plugin = ResistanceTempPlugin(config)
        assert plugin.input_signals == ["res_signal"]
        assert plugin.output_signals == ["temp_out"]

    def test_init_plugin_string_serial(self):
        """Test initialization with string serial number (dropdown emulation)."""
        config = {
            "inputs": ["res_signal"],
            "outputs": [{"id": "temp_out"}],
            "params": {"serial_number": "TVO-01"}
        }
        plugin = ResistanceTempPlugin(config)
        # Should parse "01" to int 1
        assert plugin._serial_number == 1

    def test_process_valid_resistance(self):
        """Test processing valid resistance chunk."""
        config = {
            "inputs": ["res_signal"],
            "outputs": [{"id": "temp_out"}],
            "params": {"serial_number": 1}
        }
        plugin = ResistanceTempPlugin(config)

        # Resistance values
        r_vals = np.array([1500.0, 2500.0])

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
        assert len(out_chunk.values) == 2
        assert not np.any(np.isnan(out_chunk.values))

        # Check metadata
        assert out_chunk.meta["plugin"] == "tvo_resistance_temp"
        assert out_chunk.meta["tvo_serial_number"] == 1

    def test_process_missing_input(self):
        """Test processing when input is missing."""
        config = {
            "inputs": ["res_signal"],
            "outputs": [{"id": "temp_out"}],
            "params": {"serial_number": 1}
        }
        plugin = ResistanceTempPlugin(config)
        outputs = plugin.process({})
        assert len(outputs) == 0

    def test_process_invalid_resistance(self):
        """Test processing with invalid resistance (NaN, negative)."""
        config = {
            "inputs": ["res_signal"],
            "outputs": [{"id": "temp_out"}],
            "params": {"serial_number": 1}
        }
        plugin = ResistanceTempPlugin(config)

        r_vals = np.array([-10.0, np.nan])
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

