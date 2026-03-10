from __future__ import annotations

from typing import Dict, List

import numpy as np
import pytest
from src.core.models import ReadMode, ReadSettings
from src.drivers.dmm6500 import Dmm6500Driver
from src.drivers.session.base import InstrumentSession


class MockSession(InstrumentSession):
    def __init__(self, resource_name: str, idn: str = "KEITHLEY,DMM6500,1.0"):
        super().__init__()
        self._resource_name = resource_name
        self._idn = idn
        self.writes: List[str] = []
        self.queries: List[str] = []
        self._responses: Dict[str, List[str]] = {}

    @property
    def resource_name(self) -> str:
        return self._resource_name

    def prime_response(self, command: str, values: List[str]) -> None:
        self._responses[command.upper()] = list(values)

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)

    def read(self) -> str:
        return ""

    def query(self, cmd: str) -> str:
        command = cmd.upper().strip()
        self.queries.append(cmd)
        if command == "*IDN?":
            return self._idn
        responses = self._responses.get(command)
        if responses:
            return responses.pop(0)
        return "0"

    def query_binary_values(self, cmd: str, **kwargs):  # pragma: no cover - unused
        self.queries.append(cmd)
        return []

    def close(self) -> None:  # pragma: no cover - nothing to close
        pass


@pytest.fixture
def session() -> MockSession:
    return MockSession("GPIB0::1::INSTR")


@pytest.fixture
def driver(session: MockSession) -> Dmm6500Driver:
    return Dmm6500Driver("dev1", session)


def test_detect_matches_idn(session: MockSession) -> None:
    assert Dmm6500Driver.detect(session)


def test_configure_channels_validates_channel_and_normalizes_batch(driver: Dmm6500Driver) -> None:
    single_settings = ReadSettings(mode=ReadMode.SINGLE, rate_hz=10.0, batch_size=5, options={})
    driver.configure_channels({"ch1": single_settings})
    assert driver._channel_settings["ch1"].batch_size == 1

    # Keep rate below max achievable for default NPLC=1.0
    buffered = ReadSettings(mode=ReadMode.BUFFERED, rate_hz=50.0, batch_size=0, options={})
    driver.configure_channels({"ch1": buffered})
    assert driver._channel_settings["ch1"].batch_size == 1

    with pytest.raises(ValueError):
        driver.configure_channels({"ch2": single_settings})


def test_configure_channels_accepts_signal_id_key_when_channel_in_options(
    driver: Dmm6500Driver,
) -> None:
    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=10.0,
        batch_size=1,
        options={"channel": "ch1"},
    )
    driver.configure_channels({"voltage_signal": settings})
    assert "ch1" in driver._channel_settings


def test_start_acquisition_single_mode_emits_expected_scpi(
    driver: Dmm6500Driver, session: MockSession
) -> None:
    settings = ReadSettings(mode=ReadMode.SINGLE, rate_hz=10.0, batch_size=1, options={})
    driver.configure_channels({"ch1": settings})
    driver.start_acquisition()

    expected = [
        ":ABOR",
        "*RST",
        "*CLS",
        ":SENS:FUNC 'VOLT:DC'",
        ":SENS:VOLT:DC:RANG:AUTO ON",
        ":SENS:VOLT:DC:NPLC 1.0",
        ":SENS:VOLT:DC:AZER OFF",
    ]
    assert session.writes == expected


def test_start_acquisition_buffered_mode(driver: Dmm6500Driver, session: MockSession) -> None:
    settings = ReadSettings(
        mode=ReadMode.BUFFERED, rate_hz=50.0, batch_size=4, options={"range": "10"}
    )
    driver.configure_channels({"ch1": settings})
    driver.start_acquisition()

    # Buffered mode uses a trigger block program and a circular trace buffer.
    assert ':TRAC:CLE "defbuffer1"' in session.writes
    assert any(cmd.startswith(":TRAC:POIN ") for cmd in session.writes)
    assert ':TRIG:BLOC:MEAS 2, "defbuffer1"' in session.writes
    assert session.writes[-1] == ":INIT"


def test_read_single_mode_returns_chunk(driver: Dmm6500Driver, session: MockSession) -> None:
    session.prime_response(":MEAS:VOLT:DC?", ["1.23"])
    settings = ReadSettings(mode=ReadMode.SINGLE, rate_hz=10.0, batch_size=1, options={})
    driver.configure_channels({"ch1": settings})
    driver.start_acquisition()

    chunk = driver.read()["ch1"]
    assert chunk.mode is ReadMode.SINGLE
    assert chunk.dt is None
    assert np.isclose(chunk.values[0], 1.23)


def test_read_buffered_mode_returns_expected_dt(
    driver: Dmm6500Driver, session: MockSession
) -> None:
    # Prime the specific buffer queries used by the implementation.
    session.prime_response(':TRAC:ACT:END? "defbuffer1"', ["4"])
    session.prime_response(':TRAC:ACT:STAR? "defbuffer1"', ["1", "1"])
    session.prime_response(':TRAC:DATA? 1,4,"defbuffer1",READ', ["1,2,3,4"])
    settings = ReadSettings(mode=ReadMode.BUFFERED, rate_hz=20.0, batch_size=4, options={})
    driver.configure_channels({"ch1": settings})
    driver.start_acquisition()

    chunk = driver.read()["ch1"]
    assert chunk.mode is ReadMode.BUFFERED
    assert chunk.values.shape == (4,)
    assert chunk.dt == pytest.approx(0.05, rel=1e-3)
