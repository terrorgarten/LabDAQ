"""
Tests for Keysight 34970A/34972A Driver

Tests cover:
- Driver registration and detection
- Card/slot topology discovery
- Channel enumeration (including current channels on 34901A)
- SCPI command generation
- Scan memory parsing
"""

from __future__ import annotations

import pytest
from src.core.models import ReadMode, ReadSettings
from src.drivers.keysight34970a import (
    _CARD_DEFINITIONS,
    Keysight34970ADriver,
)
from src.drivers.registry import get_driver_class, iter_registered_drivers
from src.drivers.session.base import InstrumentSession


class MockSession(InstrumentSession):
    """Mock session for testing."""

    def __init__(
        self,
        resource_name: str = "TCPIP::192.168.1.10::INSTR",
        idn: str = "KEYSIGHT TECHNOLOGIES,34972A,12345,1.0",
        installed_cards: dict[int, str] | None = None,
    ):
        super().__init__()
        self._resource_name = resource_name
        self._idn = idn
        self._installed_cards = installed_cards or {
            100: "34901A",  # 22 channels
            200: "34902A",  # 16 channels
            300: None,
        }
        self.writes: list[str] = []
        self.queries: list[str] = []
        self._data_points = 0

    @property
    def resource_name(self) -> str:
        return self._resource_name

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)

    def read(self) -> str:
        return ""

    def query(self, cmd: str) -> str:
        self.queries.append(cmd)
        upper = cmd.upper().strip()

        if upper == "*IDN?":
            return self._idn

        if "SYST:CTYP?" in upper:
            slot = int(cmd.split()[-1])
            card = self._installed_cards.get(slot)
            return f"KEYSIGHT,{card},0,1" if card else "0"

        if "SYST:ERR?" in upper:
            return "+0,No error"

        if "DATA:POIN?" in upper:
            return str(self._data_points)

        if "MEAS:" in upper:
            return "1.2345"

        return "0"

    def query_binary_values(self, cmd, **kwargs):
        return []

    def close(self):
        pass


class TestDriverRegistration:
    """Test driver registration."""

    def test_driver_registered(self):
        drivers = iter_registered_drivers()
        assert any(d is Keysight34970ADriver for d in drivers)

    def test_all_hints_registered(self):
        assert get_driver_class("keysight34970a") is Keysight34970ADriver
        assert get_driver_class("keysight34972a") is Keysight34970ADriver
        assert get_driver_class("agilent34970a") is Keysight34970ADriver


class TestDriverDetection:
    """Test instrument detection."""

    def test_detect_keysight(self):
        sess = MockSession(idn="KEYSIGHT TECHNOLOGIES,34972A,123,1.0")
        assert Keysight34970ADriver.detect(sess)

    def test_detect_agilent(self):
        sess = MockSession(idn="AGILENT TECHNOLOGIES,34970A,123,1.0")
        assert Keysight34970ADriver.detect(sess)

    def test_no_detect_other(self):
        sess = MockSession(idn="KEITHLEY INSTRUMENTS,DAQ6510,123,1.0")
        assert not Keysight34970ADriver.detect(sess)


class TestCapabilities:
    """Test capabilities for UI."""

    def test_channels_populated(self):
        caps = Keysight34970ADriver.get_capabilities()
        channels = caps["channels"]

        # Should have channels for all 3 slots
        assert "101" in channels  # Slot 1
        assert "201" in channels  # Slot 2
        assert "301" in channels  # Slot 3

        # Should cover up to channel 42 (34908A has 40, 34901A has 22)
        assert "142" in channels
        assert "242" in channels
        assert "342" in channels

    def test_modes_defined(self):
        caps = Keysight34970ADriver.get_capabilities()
        modes = caps["modes"]

        assert "DCV" in modes
        assert "ACV" in modes
        assert "DCI" in modes
        assert "TEMP" in modes
        assert "4WRES" in modes

    def test_nplc_options(self):
        caps = Keysight34970ADriver.get_capabilities()
        nplc = caps["nplc"]

        assert 0.02 in nplc
        assert 1 in nplc
        assert 200 in nplc


class TestCardDefinitions:
    """Test card capability definitions."""

    def test_34901a_channels(self):
        """34901A has 22 channels (20 mux + 2 current)."""
        card = _CARD_DEFINITIONS["34901A"]
        assert card.channel_count == 22
        assert card.scannable is True
        assert 21 in card.current_channels
        assert 22 in card.current_channels

    def test_34901a_four_wire(self):
        """34901A 4-wire pairs: n with n+10."""
        card = _CARD_DEFINITIONS["34901A"]
        assert card.four_wire_pairs[1] == 11
        assert card.four_wire_pairs[10] == 20

    def test_34902a_channels(self):
        """34902A has 16 channels."""
        card = _CARD_DEFINITIONS["34902A"]
        assert card.channel_count == 16
        assert card.max_scan_rate_hz == 250.0

    def test_34902a_four_wire_rtd(self):
        """34902A 4-wire RTD pairs: n with n+8."""
        card = _CARD_DEFINITIONS["34902A"]
        assert card.four_wire_pairs[1] == 9
        assert card.four_wire_pairs[8] == 16

    def test_34907a_channels(self):
        """34907A has 3 channels (2 DIO + 1 totalizer)."""
        card = _CARD_DEFINITIONS["34907A"]
        assert card.channel_count == 3
        assert card.is_digital is True

    def test_34908a_channels(self):
        """34908A has 40 channels."""
        card = _CARD_DEFINITIONS["34908A"]
        assert card.channel_count == 40
        assert len(card.four_wire_pairs) == 0

    def test_non_scannable_modules(self):
        """Actuator and matrix modules are not scannable."""
        assert not _CARD_DEFINITIONS["34903A"].scannable
        assert not _CARD_DEFINITIONS["34904A"].scannable


class TestTopologyDiscovery:
    """Test slot/card discovery."""

    def test_discover_cards(self):
        """Discover installed cards."""
        sess = MockSession(
            installed_cards={
                100: "34901A",
                200: "34902A",
                300: None,
            }
        )
        driver = Keysight34970ADriver("dev1", sess)
        channels = driver.list_channels()

        # 34901A: 22 channels, 34902A: 16 channels
        assert len(channels) == 38

        # Check specific channels
        assert "101" in channels
        assert "122" in channels  # Current channel on 34901A
        assert "201" in channels
        assert "216" in channels
        assert "301" not in channels  # Slot 3 empty

    def test_non_scannable_not_exposed(self):
        """Non-scannable modules don't expose channels."""
        sess = MockSession(
            installed_cards={
                100: "34903A",  # Actuator
                200: "34901A",
                300: None,
            }
        )
        driver = Keysight34970ADriver("dev1", sess)
        channels = driver.list_channels()

        assert "101" not in channels
        assert "201" in channels
        assert "222" in channels


class TestChannelParsing:
    """Test channel specification parsing."""

    def test_single_channel(self):
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)

        channels = driver._parse_channel_spec("105")
        assert channels == ["105"]

    def test_range_inclusive(self):
        """SCPI ranges are inclusive on both ends."""
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)

        channels = driver._parse_channel_spec("101:105")
        assert channels == ["101", "102", "103", "104", "105"]

    def test_mixed_format(self):
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)

        channels = driver._parse_channel_spec("101:103,201,301:302")
        assert "101" in channels
        assert "103" in channels
        assert "201" in channels
        assert "302" in channels

    def test_format_compresses_ranges(self):
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)

        result = driver._format_channel_list(["101", "102", "103", "105", "201", "202"])
        assert result == "(@101:103,105,201:202)"


class TestConfiguration:
    """Test channel configuration."""

    def test_configure_channel(self):
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)
        driver.list_channels()

        settings = ReadSettings(
            mode=ReadMode.SINGLE,
            rate_hz=1.0,
            batch_size=1,
            options={"mode": "DCV", "range": "10", "nplc": 1},
        )
        driver.configure_channels({"101": settings})

        assert "101" in driver._channel_configs
        config = driver._channel_configs["101"]
        assert config.scpi_function == "VOLT:DC"
        assert config.range_value == "10"

    def test_current_on_invalid_channel_rejected(self):
        """Current measurement only on channels 21-22."""
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)
        driver.list_channels()

        settings = ReadSettings(
            mode=ReadMode.SINGLE,
            rate_hz=1.0,
            batch_size=1,
            options={"mode": "DCI"},
        )

        with pytest.raises(ValueError, match="current"):
            driver.configure_channels({"101": settings})

    def test_current_on_valid_channel(self):
        """Current measurement works on channels 21-22."""
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)
        driver.list_channels()

        settings = ReadSettings(
            mode=ReadMode.SINGLE,
            rate_hz=1.0,
            batch_size=1,
            options={"mode": "DCI"},
        )
        driver.configure_channels({"121": settings})

        assert "121" in driver._channel_configs
        assert driver._channel_configs["121"].scpi_function == "CURR:DC"


class TestSCPICommands:
    """Test SCPI command generation."""

    def test_nplc_uses_sense_subsystem(self):
        """NPLC commands use SENSe subsystem."""
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)
        driver.list_channels()

        settings = ReadSettings(
            mode=ReadMode.BUFFERED,
            rate_hz=1.0,
            batch_size=1,
            options={"mode": "DCV", "nplc": 10},
        )
        driver.configure_channels({"101": settings})
        driver.start_acquisition()

        # Check that SENS:VOLT:DC:NPLC was written
        assert any("SENS:VOLT:DC:NPLC" in w for w in sess.writes)

    def test_channel_delay_full_command(self):
        """Channel delay uses full command name."""
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)
        driver.list_channels()

        settings = ReadSettings(
            mode=ReadMode.SINGLE,
            rate_hz=1.0,
            batch_size=1,
            options={"mode": "DCV", "delay_auto": True},
        )
        driver.configure_channels({"101": settings})
        driver.start_acquisition()

        # Check full DELAY command (not DEL)
        assert any("ROUT:CHAN:DELAY:AUTO" in w for w in sess.writes)

    def test_scan_format_commands(self):
        """Scan configures reading format correctly."""
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)
        driver.list_channels()

        settings = ReadSettings(
            mode=ReadMode.BUFFERED,
            rate_hz=10.0,
            batch_size=10,
            options={"mode": "DCV"},
        )
        driver.configure_channels({"101": settings, "102": settings})
        driver.start_acquisition()

        assert any("FORM:READ:CHAN ON" in w for w in sess.writes)
        assert any("FORM:READ:TIME ON" in w for w in sess.writes)
        assert any("FORM:READ:TIME:TYPE REL" in w for w in sess.writes)
        assert any("TRIG:SOUR TIM" in w for w in sess.writes)
        assert any("INIT" in w for w in sess.writes)


class TestAcquisition:
    """Test acquisition lifecycle."""

    def test_single_mode_read(self):
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)
        driver.list_channels()

        settings = ReadSettings(
            mode=ReadMode.SINGLE,
            rate_hz=1.0,
            batch_size=1,
            options={"mode": "DCV"},
        )
        driver.configure_channels({"101": settings})
        driver.start_acquisition()

        results = driver.read()
        assert "101" in results
        assert len(results["101"].values) == 1

    def test_stop_acquisition(self):
        sess = MockSession()
        driver = Keysight34970ADriver("dev1", sess)
        driver.list_channels()

        settings = ReadSettings(
            mode=ReadMode.BUFFERED,
            rate_hz=1.0,
            batch_size=1,
            options={},
        )
        driver.configure_channels({"101": settings})
        driver.start_acquisition()

        sess.writes.clear()
        driver.stop_acquisition()

        assert any("ABOR" in w for w in sess.writes)
