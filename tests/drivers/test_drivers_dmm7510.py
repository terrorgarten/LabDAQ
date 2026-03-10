from __future__ import annotations

import numpy as np
import pytest
from src.core.models import ReadMode, ReadSettings
from src.drivers.dmm7510 import Dmm7510Driver
from src.drivers.session.base import InstrumentSession


class MockSession(InstrumentSession):
    def __init__(self):
        super().__init__()
        self.writes: list[str] = []
        self.queries: list[str] = []
        self.responses: dict[str, list[str]] = {}

    @property
    def resource_name(self) -> str:
        return "MOCK_DMM7510"

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)

    def read(self) -> str:
        return self.query("READ?")

    def query(self, cmd: str) -> str:
        self.queries.append(cmd)
        cmd_u = cmd.strip().upper()
        if cmd_u == "*IDN?":
            return "KEITHLEY,DMM7510,123,1.0"
        resp_list = self.responses.get(cmd_u)
        if resp_list:
            return resp_list.pop(0)
        return "0"

    def query_binary_values(self, cmd: str, **kwargs):  # pragma: no cover
        raise NotImplementedError

    def close(self) -> None:
        pass


@pytest.fixture
def session() -> MockSession:
    return MockSession()


def test_detect(session: MockSession) -> None:
    assert Dmm7510Driver.detect(session)


def test_configure_single(session: MockSession) -> None:
    driver = Dmm7510Driver("dev1", session)
    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=10.0,
        batch_size=1,
        options={"measurement_type": "DCV"},
    )
    driver.configure_channels({"ch1": settings})
    driver.start_acquisition()
    assert ":SENS:FUNC 'VOLT:DC'" in session.writes


def test_configure_single_accepts_signal_id_key(session: MockSession) -> None:
    driver = Dmm7510Driver("dev1", session)
    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=10.0,
        batch_size=1,
        options={"measurement_type": "DCV", "channel": "ch1"},
    )
    driver.configure_channels({"sig_voltage": settings})
    assert "ch1" in driver._channel_settings


def test_read_single(session: MockSession) -> None:
    driver = Dmm7510Driver("dev1", session)
    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=10.0,
        batch_size=1,
        options={},
    )
    session.responses[":READ?"] = ["1.23"]
    driver.configure_channels({"ch1": settings})
    driver.start_acquisition()
    chunk = driver.read()["ch1"]
    assert chunk.mode is ReadMode.SINGLE
    assert np.isclose(chunk.values[0], 1.23)


def test_buffered_config_and_read(session: MockSession) -> None:
    driver = Dmm7510Driver("dev1", session)
    settings = ReadSettings(
        mode=ReadMode.BUFFERED,
        rate_hz=2000.0,
        batch_size=4,
        options={"sample_rate": 2000.0, "sample_count": 4},
    )
    session.responses[":TRAC:ACT? 'DEFBUFFER1'"] = ["4"]
    session.responses[":TRAC:DATA? 1, 4, 'DEFBUFFER1'"] = ["1,2,3,4"]
    driver.configure_channels({"ch1": settings})
    driver.start_acquisition()
    chunk = driver.read()["ch1"]
    assert chunk.mode is ReadMode.BUFFERED
    assert chunk.values.shape == (4,)
    assert chunk.dt == pytest.approx(1 / 2000.0)
