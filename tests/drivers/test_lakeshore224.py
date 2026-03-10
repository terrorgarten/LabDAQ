"""
Tests for LakeShore Model 224 Temperature Monitor Driver.
"""

import pytest
from src.core.models import ReadMode, ReadSettings
from src.drivers.lakeshore224 import (
    _DIODE_RANGES,
    _PLATINUM_RTD_RANGES,
    INPUT_INDEX,
    INPUT_ORDER,
    Lakeshore224Driver,
)


class MockSession:
    """Mock instrument session for testing."""

    def __init__(self):
        self.resource_name = "TCPIP::192.168.1.100::7777::SOCKET"
        self.read_termination = None
        self.write_termination = None
        self._written = []
        self._query_responses = {}
        self.last_rtt_ms = 1.0

    def write(self, cmd: str) -> None:
        self._written.append(cmd)

    def query(self, cmd: str) -> str:
        # Check for exact match first
        if cmd in self._query_responses:
            return self._query_responses[cmd]
        # Check for pattern match
        for pattern, response in self._query_responses.items():
            if cmd.startswith(pattern.rstrip("?")):
                return response
        return ""

    def read(self) -> str:
        return ""

    def query_binary_values(self, cmd: str, **kwargs):
        return []

    def close(self) -> None:
        pass

    def set_response(self, cmd: str, response: str) -> None:
        self._query_responses[cmd] = response

    def get_written(self) -> list:
        return self._written.copy()

    def clear_written(self) -> None:
        self._written.clear()


@pytest.fixture
def mock_session():
    """Create a mock session with default responses."""
    session = MockSession()
    # Default IDN response
    session.set_response("*IDN?", "LSCI,MODEL224,1234567,1.0")
    return session


@pytest.fixture
def driver(mock_session):
    """Create a driver instance with mock session."""
    drv = Lakeshore224Driver("test_224", mock_session)
    drv.configure_device({"verify_input_programming": False})
    return drv


class TestDriverDetection:
    """Tests for driver detection."""

    def test_detect_model224(self, mock_session):
        """Should detect MODEL224 in IDN response."""
        mock_session.set_response("*IDN?", "LSCI,MODEL224,1234567,1.0")
        assert Lakeshore224Driver.detect(mock_session) is True

    def test_detect_not_model224(self, mock_session):
        """Should not detect other models."""
        mock_session.set_response("*IDN?", "LSCI,MODEL218,1234567,1.0")
        assert Lakeshore224Driver.detect(mock_session) is False

    def test_detect_exception(self, mock_session):
        """Should return False on exception."""
        mock_session._query_responses.clear()  # Force error
        assert Lakeshore224Driver.detect(mock_session) is False


class TestChannelNaming:
    """Tests for channel/input naming."""

    def test_input_order(self):
        """Verify correct input order."""
        expected = ["A", "B", "C1", "C2", "C3", "C4", "C5", "D1", "D2", "D3", "D4", "D5"]
        assert INPUT_ORDER == expected

    def test_input_index_mapping(self):
        """Verify input index mapping."""
        assert INPUT_INDEX["A"] == 0
        assert INPUT_INDEX["B"] == 1
        assert INPUT_INDEX["C1"] == 2
        assert INPUT_INDEX["C5"] == 6
        assert INPUT_INDEX["D1"] == 7
        assert INPUT_INDEX["D5"] == 11

    def test_list_channels(self, driver):
        """Driver should list all 12 channels."""
        channels = driver.list_channels()
        assert len(channels) == 12
        assert channels == INPUT_ORDER


class TestConfigDefinitions:
    """Tests for configuration definitions."""

    def test_global_config_definition(self):
        """Global config should have expected parameters."""
        config = Lakeshore224Driver.get_global_config_definition()
        param_names = [p.name for p in config.parameters]

        assert "read_strategy" in param_names
        assert "bulk_threshold" in param_names
        assert "curve_policy" in param_names
        assert "missing_curve_policy" in param_names
        assert "disable_unused_inputs" in param_names
        assert "verify_input_programming" in param_names
        assert "status_enabled" in param_names
        assert "min_inter_command_delay_s" in param_names

    def test_signal_config_definition(self):
        """Signal config should have expected parameters."""
        config = Lakeshore224Driver.get_signal_config_definition()

        # Check channels
        assert config.channels == INPUT_ORDER

        # Check parameters
        param_names = [p.name for p in config.parameters]
        assert "sensor_type" in param_names
        assert "preferred_units" in param_names
        assert "autorange" in param_names
        assert "range" in param_names
        assert "compensation" in param_names
        assert "diode_current" in param_names
        assert "filter_on" in param_names
        assert "filter_points" in param_names
        assert "filter_window" in param_names
        assert "readout" in param_names
        assert "use_existing_curve" in param_names
        assert "curve_number" in param_names

    def test_range_dependency_on_sensor_type(self):
        """Range options should depend on sensor type."""
        config = Lakeshore224Driver.get_signal_config_definition()
        range_param = config.get_parameter("range")

        assert range_param is not None
        assert range_param.dependency == "sensor_type"
        assert range_param.options_map is not None

        # Check diode options
        diode_options = range_param.options_map.get("Diode", [])
        assert len(diode_options) == len(_DIODE_RANGES)

        # Check RTD options
        rtd_options = range_param.options_map.get("PTC RTD (Platinum)", [])
        assert len(rtd_options) == len(_PLATINUM_RTD_RANGES)


class TestConfiguration:
    """Tests for channel configuration."""

    def test_configure_single_channel(self, driver, mock_session):
        """Configure a single channel for sensor units readout."""
        channel_settings = {
            "temp_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "sensor_type": "Diode",
                    "readout": "sensor_units",
                },
            )
        }

        driver.configure_channels(channel_settings)

        assert "A" in driver._used_inputs
        assert "temp_A" in driver._signals
        assert driver._signals["temp_A"].input_name == "A"
        assert driver._signals["temp_A"].readout == "sensor_units"

    def test_configure_multiple_channels(self, driver, mock_session):
        """Configure multiple channels."""
        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "readout": "sensor_units"},
            ),
            "sig_C1": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "C1", "readout": "temperature_K", "use_existing_curve": True},
            ),
            "sig_D5": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "D5", "readout": "temperature_C", "use_existing_curve": True},
            ),
        }

        driver.configure_channels(channel_settings)

        assert len(driver._used_inputs) == 3
        assert {"A", "C1", "D5"} == driver._used_inputs

    def test_configure_multiple_signals_same_input(self, driver, mock_session):
        """Multiple signals can reference same physical input."""
        channel_settings = {
            "temp_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "readout": "temperature_K", "use_existing_curve": True},
            ),
            "raw_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "readout": "sensor_units"},
            ),
        }

        driver.configure_channels(channel_settings)

        assert len(driver._used_inputs) == 1
        assert "A" in driver._used_inputs
        assert len(driver._signals) == 2

    def test_invalid_channel_raises(self, driver):
        """Invalid channel should raise ValueError."""
        channel_settings = {
            "invalid": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "X1", "readout": "sensor_units"},
            )
        }

        with pytest.raises(ValueError, match="Invalid input"):
            driver.configure_channels(channel_settings)

    def test_inconsistent_sensor_type_raises(self, driver):
        """Inconsistent sensor type for same input should raise."""
        channel_settings = {
            "sig1": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "sensor_type": "Diode", "readout": "sensor_units"},
            ),
            "sig2": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "sensor_type": "Platinum RTD", "readout": "sensor_units"},
            ),
        }

        with pytest.raises(ValueError, match="Inconsistent"):
            driver.configure_channels(channel_settings)

    def test_device_level_sensor_type_used_when_signal_option_missing(self, driver):
        """Input sensor type should come from device-level options when signal has no sensor_type."""
        driver.configure_device(
            {"input_a_sensor_type": "NTC RTD (Cernox)", "verify_input_programming": False}
        )
        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "readout": "sensor_units"},
            ),
        }

        driver.configure_channels(channel_settings)

        assert driver._input_configs["A"].sensor_type == "NTC RTD (Cernox)"

    def test_signal_sensor_type_overrides_device_level(self, driver):
        """Per-signal sensor_type remains a backward-compatible override."""
        driver.configure_device(
            {"input_a_sensor_type": "NTC RTD (Cernox)", "verify_input_programming": False}
        )
        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "sensor_type": "PTC RTD (Platinum)",
                    "readout": "sensor_units",
                },
            ),
        }

        driver.configure_channels(channel_settings)

        assert driver._input_configs["A"].sensor_type == "PTC RTD (Platinum)"

    def test_sensor_type_aliases_are_normalized(self, driver):
        """Global and per-signal aliases should normalize to canonical Model 224 names."""
        driver.configure_device(
            {"input_a_sensor_type": "Cernox", "verify_input_programming": False}
        )
        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "sensor_type": "PT", "readout": "sensor_units"},
            ),
        }

        driver.configure_channels(channel_settings)

        assert driver._input_configs["A"].sensor_type == "PTC RTD (Platinum)"
        assert driver._input_configs["A"].sensor_type_code == 2

    def test_inconsistent_preferred_units_raises(self, driver):
        channel_settings = {
            "sig1": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "preferred_units": "Kelvin", "readout": "sensor_units"},
            ),
            "sig2": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "preferred_units": "Sensor", "readout": "temperature_K"},
            ),
        }
        with pytest.raises(ValueError, match="Inconsistent preferred_units"):
            driver.configure_channels(channel_settings)

    def test_inconsistent_filter_settings_raise(self, driver):
        channel_settings = {
            "sig1": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "filter_on": True,
                    "filter_points": 8,
                    "readout": "sensor_units",
                },
            ),
            "sig2": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "filter_on": True,
                    "filter_points": 16,
                    "readout": "temperature_K",
                },
            ),
        }
        with pytest.raises(ValueError, match="Inconsistent filter_points"):
            driver.configure_channels(channel_settings)


class TestAcquisition:
    """Tests for acquisition lifecycle."""

    def test_start_acquisition_writes_intype(self, driver, mock_session):
        """start_acquisition should write INTYPE for each used input."""
        # Setup INCRV? responses
        mock_session.set_response("INCRV? A", "0")

        channel_settings = {
            "temp_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "sensor_type": "Diode",
                    "autorange": True,
                    "readout": "sensor_units",
                },
            )
        }

        driver.configure_channels(channel_settings)
        mock_session.clear_written()
        driver.start_acquisition()

        written = mock_session.get_written()
        # Should write INTYPE for input A
        intype_cmds = [c for c in written if c.startswith("INTYPE")]
        assert len(intype_cmds) >= 1
        assert any(cmd.startswith("INTYPE A") for cmd in intype_cmds)

    def test_start_acquisition_sets_curves_when_policy_set(self, driver, mock_session):
        """Should set INCRV when curve_policy='set'."""
        mock_session.set_response("INCRV? A", "25")
        mock_session.set_response("CRVHDR? 25", "User Curve,SN123,3,325.0,1")

        driver.configure_device({"curve_policy": "set", "verify_input_programming": False})

        channel_settings = {
            "temp_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "readout": "temperature_K",
                    "use_existing_curve": False,
                    "curve_number": 25,
                },
            )
        }

        driver.configure_channels(channel_settings)
        mock_session.clear_written()
        driver.start_acquisition()

        written = mock_session.get_written()
        incrv_cmds = [c for c in written if c.startswith("INCRV ") and "?" not in c]
        assert len(incrv_cmds) == 1
        assert "INCRV A,25" in incrv_cmds[0]

    def test_start_acquisition_uses_preferred_units_in_intype(self, driver, mock_session):
        """INTYPE write should use per-signal preferred_units code."""
        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "readout": "sensor_units",
                    "preferred_units": "Sensor",
                },
            ),
        }
        driver.configure_channels(channel_settings)
        mock_session.clear_written()

        driver.start_acquisition()
        intype_cmds = [c for c in mock_session.get_written() if c.startswith("INTYPE A,")]
        assert intype_cmds
        assert intype_cmds[0].endswith(",3")

    def test_start_acquisition_sets_diode_current_after_intype(self, driver, mock_session):
        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "sensor_type": "Diode",
                    "diode_current": "1 mA",
                    "readout": "sensor_units",
                },
            ),
        }
        driver.configure_channels(channel_settings)
        mock_session.clear_written()

        driver.start_acquisition()
        written = mock_session.get_written()
        intype_index = next(i for i, cmd in enumerate(written) if cmd.startswith("INTYPE A,"))
        diocur_index = next(i for i, cmd in enumerate(written) if cmd.startswith("DIOCUR A,"))
        assert diocur_index > intype_index
        assert written[diocur_index] == "DIOCUR A,1"

    def test_start_acquisition_writes_filter_from_signal_settings(self, driver, mock_session):
        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "sensor_type": "PTC RTD (Platinum)",
                    "filter_on": True,
                    "filter_points": 12,
                    "filter_window": 7,
                    "readout": "sensor_units",
                },
            ),
        }
        driver.configure_channels(channel_settings)
        mock_session.clear_written()

        driver.start_acquisition()
        assert "FILTER A,1,12,7" in mock_session.get_written()

    def test_start_acquisition_verify_intype_raises_on_mismatch(self, driver, mock_session):
        driver.configure_device({"verify_input_programming": True})
        mock_session.set_response("INTYPE? A", "1,0,0,0,1")
        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={
                    "channel": "A",
                    "sensor_type": "PTC RTD (Platinum)",
                    "preferred_units": "Kelvin",
                    "readout": "sensor_units",
                },
            )
        }
        driver.configure_channels(channel_settings)
        with pytest.raises(ValueError, match="INTYPE verify failed"):
            driver.start_acquisition()


class TestReading:
    """Tests for reading values."""

    def test_bulk_read_parses_12_values(self, driver, mock_session):
        """Bulk read should parse 12 comma-separated values."""
        # Setup bulk response (12 values for A, B, C1-C5, D1-D5)
        bulk_response = ",".join([f"{i * 10.0:.3f}" for i in range(12)])
        mock_session.set_response("SRDG? 0", bulk_response)
        mock_session.set_response("INCRV? A", "0")
        mock_session.set_response("INCRV? D5", "0")

        driver.configure_device({"read_strategy": "force_bulk", "verify_input_programming": False})

        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "readout": "sensor_units"},
            ),
            "sig_D5": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "D5", "readout": "sensor_units"},
            ),
        }

        driver.configure_channels(channel_settings)
        driver.start_acquisition()

        results = driver.read()

        assert "sig_A" in results
        assert "sig_D5" in results

        # A is index 0 -> value 0.0
        assert results["sig_A"].values[0] == pytest.approx(0.0)
        # D5 is index 11 -> value 110.0
        assert results["sig_D5"].values[0] == pytest.approx(110.0)

    def test_individual_read(self, driver, mock_session):
        """Individual reads should query specific inputs."""
        mock_session.set_response("SRDG? A", "123.456")
        mock_session.set_response("INCRV? A", "0")

        driver.configure_device(
            {"read_strategy": "force_individual", "verify_input_programming": False}
        )

        channel_settings = {
            "sig_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "readout": "sensor_units"},
            ),
        }

        driver.configure_channels(channel_settings)
        driver.start_acquisition()

        results = driver.read()

        assert "sig_A" in results
        assert results["sig_A"].values[0] == pytest.approx(123.456)

    def test_dual_readout_same_input(self, driver, mock_session):
        """Two signals on same input with different readouts."""
        mock_session.set_response("SRDG? 0", ",".join([f"{i:.3f}" for i in range(12)]))
        mock_session.set_response("KRDG? 0", ",".join([f"{10 + i:.3f}" for i in range(12)]))
        mock_session.set_response("INCRV? A", "1")
        mock_session.set_response("CRVHDR? 1", "DT-670,SN123,3,325,1")

        driver.configure_device(
            {
                "read_strategy": "force_bulk",
                "curve_policy": "ignore",
                "verify_input_programming": False,
            }
        )

        channel_settings = {
            "raw_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "readout": "sensor_units"},
            ),
            "temp_A": ReadSettings(
                mode=ReadMode.SINGLE,
                rate_hz=1.0,
                batch_size=1,
                options={"channel": "A", "readout": "temperature_K", "use_existing_curve": True},
            ),
        }

        driver.configure_channels(channel_settings)
        driver.start_acquisition()

        results = driver.read()

        assert "raw_A" in results
        assert "temp_A" in results

        # SRDG for A (index 0) = 0.0
        assert results["raw_A"].values[0] == pytest.approx(0.0)
        # KRDG for A (index 0) = 10.0
        assert results["temp_A"].values[0] == pytest.approx(10.0)


class TestCapabilities:
    """Tests for capability reporting."""

    def test_get_capabilities(self):
        """Should return expected capabilities."""
        caps = Lakeshore224Driver.get_capabilities()

        assert caps["channels"] == INPUT_ORDER
        assert "Diode" in caps["sensor_types"]
        assert "PTC RTD (Platinum)" in caps["sensor_types"]
        assert "NTC RTD (Cernox)" in caps["sensor_types"]
        assert "temperature_K" in caps["readouts"]
        assert "temperature_C" in caps["readouts"]
        assert "sensor_units" in caps["readouts"]

    def test_supports_web_ui(self):
        """Should support web UI."""
        assert Lakeshore224Driver.supports_web_ui() is True


class TestPacing:
    """Tests for rate limiting."""

    def test_pacing_default(self, driver):
        """Default pacing should be set."""
        assert driver._pacing.min_inter_command_delay_s == 0.05

    def test_pacing_configurable(self, driver, mock_session):
        """Pacing should be configurable."""
        driver.configure_device(
            {"min_inter_command_delay_s": 0.1, "verify_input_programming": False}
        )
        assert driver._pacing.min_inter_command_delay_s == 0.1


class TestStatusPolling:
    """Tests for status polling."""

    def test_status_decode_rdgst(self, driver):
        """RDGST decoding should work correctly."""
        # Test invalid reading bit (0)
        status = driver._decode_rdgst(1)
        assert status["invalid_reading"] is True

        # Test temp underrange (bit 4 = 16)
        status = driver._decode_rdgst(16)
        assert status["temp_underrange"] is True

        # Test temp overrange (bit 5 = 32)
        status = driver._decode_rdgst(32)
        assert status["temp_overrange"] is True

        # Test combined bits
        status = driver._decode_rdgst(33)  # 1 + 32
        assert status["invalid_reading"] is True
        assert status["temp_overrange"] is True


class TestCurveCatalog:
    """Tests for curve catalog functionality."""

    def test_refresh_curve_catalog(self, driver, mock_session):
        """Should query and parse curve headers."""
        mock_session.set_response("CRVHDR? 21", "User Curve 21,SN001,3,325.0,1")
        mock_session.set_response("CRVHDR? 22", "User Curve 22,SN002,3,325.0,1")
        mock_session.set_response("CRVHDR? 23", ",,,0,0")  # Empty curve

        catalog = driver.refresh_curve_catalog(slots=[21, 22, 23])

        assert 21 in catalog
        assert catalog[21]["name"] == "User Curve 21"
        assert catalog[21]["serial"] == "SN001"

        assert 22 in catalog
        assert catalog[22]["name"] == "User Curve 22"

        # Empty curve should not be in catalog
        assert 23 not in catalog
