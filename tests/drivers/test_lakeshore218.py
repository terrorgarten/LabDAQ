from __future__ import annotations

import pytest
from typing import Dict, Any

from src.core.models import ReadMode, ReadSettings, SampleChunk
from src.drivers.lakeshore218 import Lakeshore218Driver
from src.drivers.session.base import InstrumentSession

class MockLakeshoreSession(InstrumentSession):
    def __init__(self, resource_name: str = "GPIB0::12::INSTR"):
        super().__init__()
        self._resource_name = resource_name
        self.writes: list[str] = []
        self.queries: list[str] = []
         # Map commands to canned responses
        self.responses: Dict[str, str] = {
            "*IDN?": "LSCI,MODEL218,123456,1.0",
            "KRDG? 1": "295.12",
            "CRDG? 1": "22.12",
            "SRDG? 1": "1023.4",
            "KRDG? 2": "4.2",
            "KRDG? 5": "300.0",
        }

    @property
    def resource_name(self) -> str:
        return self._resource_name

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)

    def read(self) -> str:
        return ""

    def query(self, cmd: str) -> str:
        self.queries.append(cmd)

        # Handle QIDN? or *IDN?
        if cmd.strip().upper() in ["QIDN?", "*IDN?"]:
            return self.responses["*IDN?"]

        return self.responses.get(cmd, "0.0")

    def query_binary_values(self, cmd: str, **kwargs) -> list[float]:
        self.queries.append(cmd)
        return []

    def close(self) -> None:
        pass


@pytest.fixture
def mock_session():
    return MockLakeshoreSession()


def test_driver_detection(mock_session):
    assert Lakeshore218Driver.detect(mock_session)

    mock_session.responses["*IDN?"] = "KEITHLEY INSTRUMENTS,MODEL 2400"
    assert not Lakeshore218Driver.detect(mock_session)


def test_channel_validation_group_a_ok(mock_session):
    driver = Lakeshore218Driver("ls218", mock_session)

    settings = {
        "1": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "2.5V Diode"}),
        "2": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "2.5V Diode"}),
        "3": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "2.5V Diode"}),
    }

    driver.configure_channels(settings)
    assert "1" in driver._channel_settings
    assert "2" in driver._channel_settings


def test_channel_validation_group_mix_fail(mock_session):
    driver = Lakeshore218Driver("ls218", mock_session)

    settings = {
        "1": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "2.5V Diode"}),
        "2": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "250 Ohm Plat"}), # Conflict in Group A
    }

    with pytest.raises(ValueError, match="Hardware Constraint"):
        driver.configure_channels(settings)


def test_channel_validation_cross_group_ok(mock_session):
    driver = Lakeshore218Driver("ls218", mock_session)

    # Group A (1) uses Diode, Group B (5) uses Plat - this is allowed
    settings = {
        "1": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "2.5V Diode"}),
        "5": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "250 Ohm Plat"}),
    }

    driver.configure_channels(settings)
    assert driver._channel_settings["1"].options["sensor_code"] == 0  # 2.5V Diode
    assert driver._channel_settings["5"].options["sensor_code"] == 2  # 250 Ohm Plat


def test_acquisition_start(mock_session):
    driver = Lakeshore218Driver("ls218", mock_session)
    settings = {
        "1": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "2.5V Diode"}),
        "5": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "250 Ohm Plat"}),
    }
    driver.configure_channels(settings)

    driver.start_acquisition()

    # Check commands sent
    assert "INTYPE A, 0" in mock_session.writes  # Group A 2.5V Diode
    assert "INTYPE B, 2" in mock_session.writes  # Group B 250 Ohm Plat
    assert "INPUT 1, 1" in mock_session.writes   # Enable 1
    assert "INPUT 5, 1" in mock_session.writes   # Enable 5
    assert "INPUT 2, 0" in mock_session.writes   # Disable others


def test_read_polling(mock_session):
    driver = Lakeshore218Driver("ls218", mock_session)
    settings = {
        "1": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "2.5V Diode", "units": "K"}),
        "2": ReadSettings(ReadMode.SINGLE, 1.0, 1, {"sensor_type": "2.5V Diode", "units": "C"}),
    }
    driver.configure_channels(settings)

    # Pre-populate responses
    mock_session.responses["KRDG? 1"] = "295.12"
    mock_session.responses["CRDG? 2"] = "-270.5" # 2.5K approx

    chunks = driver.read()

    assert "1" in chunks
    assert chunks["1"].values[0] == 295.12
    assert chunks["1"].meta["units"] == "K"

    assert "2" in chunks
    assert chunks["2"].values[0] == -270.5
    assert chunks["2"].meta["units"] == "C"


