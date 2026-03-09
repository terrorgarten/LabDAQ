from __future__ import annotations

import pytest
from src.core.models import ReadMode, ReadSettings
from src.drivers.daq6510 import Daq6510Driver
from src.drivers.session.base import InstrumentSession


class _NoOpSession(InstrumentSession):
    def __init__(self) -> None:
        super().__init__()

    @property
    def resource_name(self) -> str:
        return "MOCK_DAQ6510::SIM"

    def write(self, cmd: str) -> None:
        _ = cmd

    def read(self) -> str:
        return ""

    def query(self, cmd: str) -> str:
        _ = cmd
        return ""

    def query_binary_values(self, cmd: str, **kwargs):
        _ = cmd, kwargs
        return []

    def close(self) -> None:
        return


def test_configure_channels_accepts_signal_key_with_channel_option() -> None:
    driver = Daq6510Driver("dev1", _NoOpSession())
    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=2.0,
        batch_size=1,
        options={"mode": "DCV", "nplc": 1.0, "channel": "101"},
    )

    driver.configure_channels({"sig_vmon": settings})

    assert driver._scan_channels == ["101"]


def test_configure_channels_reports_signal_key_for_invalid_channel() -> None:
    driver = Daq6510Driver("dev1", _NoOpSession())
    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=2.0,
        batch_size=1,
        options={"mode": "DCV", "nplc": 1.0, "channel": "not_a_channel"},
    )

    with pytest.raises(ValueError, match="signal key 'sig_vmon'"):
        driver.configure_channels({"sig_vmon": settings})
