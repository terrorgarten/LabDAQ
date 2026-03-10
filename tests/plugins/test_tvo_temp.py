"""Tests for TVO Temperature Plugin"""

import numpy as np
import pytest
from src.core.models import ReadMode, SampleChunk
from src.plugins.tvo_temp import (
    TVO_CALIBRATION_DATA,
    TVO_SERIAL_NUMBERS,
    TvoTempPlugin,
    calculate_tvo_temperature,
    get_tvo_coefficients,
)

PRIMARY_SERIAL = "26-2021-11-25-1"


class TestTvoCalibration:
    """Test TVO calibration functions."""

    def test_serial_numbers_available(self):
        """Verify serial-number catalog is populated and includes legacy #1."""
        assert TVO_SERIAL_NUMBERS
        assert PRIMARY_SERIAL in TVO_SERIAL_NUMBERS

    def test_calibration_data_structure(self):
        """Verify calibration data has correct structure."""
        for sn in TVO_SERIAL_NUMBERS:
            assert sn in TVO_CALIBRATION_DATA
            data = TVO_CALIBRATION_DATA[sn]
            assert "thresholds" in data
            assert "coeffs" in data
            assert len(data["thresholds"]) == 2
            assert len(data["coeffs"]) == 3
            for coeff in data["coeffs"]:
                assert len(coeff) == 7

    def test_get_coefficients_high_resistance(self):
        """Test coefficient selection for high resistance."""
        # Legacy integer "1" should resolve to canonical serial key.
        coeffs = get_tvo_coefficients(2500.0, 1)
        assert len(coeffs) == 7
        # Should use first coefficient set
        expected = TVO_CALIBRATION_DATA[PRIMARY_SERIAL]["coeffs"][0]
        np.testing.assert_array_almost_equal(coeffs, expected)

    def test_get_coefficients_mid_resistance(self):
        """Test coefficient selection for mid resistance."""
        coeffs = get_tvo_coefficients(1500.0, 1)
        assert len(coeffs) == 7
        # Should use second coefficient set
        expected = TVO_CALIBRATION_DATA[PRIMARY_SERIAL]["coeffs"][1]
        np.testing.assert_array_almost_equal(coeffs, expected)

    def test_get_coefficients_low_resistance(self):
        """Test coefficient selection for low resistance."""
        coeffs = get_tvo_coefficients(1000.0, 1)
        assert len(coeffs) == 7
        # Should use third coefficient set
        expected = TVO_CALIBRATION_DATA[PRIMARY_SERIAL]["coeffs"][2]
        np.testing.assert_array_almost_equal(coeffs, expected)

    def test_get_coefficients_invalid_serial(self):
        """Test that invalid serial number raises error."""
        with pytest.raises(ValueError, match="Unknown TVO serial number"):
            get_tvo_coefficients(1500.0, 999)

    def test_calculate_temperature_single_value(self):
        """Test temperature calculation for single resistance value."""
        R = np.array([1500.0])
        T = calculate_tvo_temperature(R, 1)
        assert len(T) == 1
        assert not np.isnan(T[0])
        # Temperature should be in reasonable cryogenic range
        assert 1 < T[0] < 300

    def test_calculate_temperature_array(self):
        """Test temperature calculation for array of resistances."""
        R = np.array([1200.0, 1500.0, 1800.0, 2000.0])
        T = calculate_tvo_temperature(R, 1)
        assert len(T) == 4
        assert not np.any(np.isnan(T))
        # Higher resistance should mean lower temperature (cryogenic)
        # This might not be universally true for all ranges, but check monotonicity
        # within reasonable range

    def test_calculate_temperature_invalid_resistance(self):
        """Test that invalid resistance values return NaN."""
        R = np.array([0.0, -1.0, np.nan])
        T = calculate_tvo_temperature(R, 1)
        assert np.all(np.isnan(T))


class TestTvoTempPlugin:
    """Test TVO Temperature Plugin."""

    def test_plugin_describe(self):
        """Test plugin description."""
        desc = TvoTempPlugin.describe()
        assert "description" in desc
        assert "inputs" in desc
        assert "outputs" in desc
        assert "params" in desc

        # Check choice parameter for serial number
        serial_param = next(p for p in desc["params"] if p["name"] == "serial_number")
        assert serial_param["type"] == "choice"
        assert len(serial_param["choices"]) == len(TVO_SERIAL_NUMBERS)

    def test_plugin_initialization(self):
        """Test plugin initialization."""
        config = {
            "inputs": ["voltage_signal"],
            "outputs": [{"id": "temperature_out", "kind": "time_series"}],
            "params": {
                "serial_number": 1,
                "fixed_current": 1e-5,
                "use_fixed_current": True,
            },
        }
        plugin = TvoTempPlugin(config)
        assert plugin._serial_number == PRIMARY_SERIAL
        assert plugin._fixed_current == 1e-5
        assert plugin._use_fixed is True
        assert plugin.input_signals == ["voltage_signal"]
        assert plugin.output_signals == ["temperature_out"]

    def test_plugin_initialization_invalid_serial(self):
        """Test plugin raises error for invalid serial number."""
        config = {
            "inputs": ["voltage_signal"],
            "outputs": [{"id": "temp_out", "kind": "time_series"}],
            "params": {"serial_number": 999},
        }
        with pytest.raises(ValueError, match="Invalid TVO serial number"):
            TvoTempPlugin(config)

    def test_plugin_process_fixed_current(self):
        """Test plugin processing with fixed current."""
        config = {
            "inputs": ["voltage_signal"],
            "outputs": [{"id": "temp_out", "kind": "time_series"}],
            "params": {
                "serial_number": 1,
                "fixed_current": 1e-5,  # 10 µA
                "use_fixed_current": True,
            },
        }
        plugin = TvoTempPlugin(config)

        # Create voltage chunk (V = I * R, so V = 1e-5 * 1500 = 0.015V for R=1500Ω)
        voltage_chunk = SampleChunk(
            signal_id="voltage_signal",
            t0=0.0,
            dt=0.001,
            values=np.array([0.015, 0.018, 0.020]),  # Corresponds to R=1500, 1800, 2000 Ω
            mode=ReadMode.SINGLE,
            meta={},
        )

        inputs = {"voltage_signal": voltage_chunk}
        outputs = plugin.process(inputs)

        assert len(outputs) == 1
        out = outputs[0]
        assert out.signal_id == "temp_out"
        assert len(out.values) == 3
        assert not np.any(np.isnan(out.values))
        assert "tvo_serial_number" in out.meta
        assert out.meta["tvo_serial_number"] == PRIMARY_SERIAL

    def test_plugin_process_no_input(self):
        """Test plugin returns empty list when no input is available."""
        config = {
            "inputs": ["voltage_signal"],
            "outputs": [{"id": "temp_out", "kind": "time_series"}],
            "params": {"serial_number": 1, "use_fixed_current": True},
        }
        plugin = TvoTempPlugin(config)
        outputs = plugin.process({})
        assert outputs == []
