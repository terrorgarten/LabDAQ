from __future__ import annotations

import time

import pytest

from src.core.models import ReadMode, ReadSettings
from src.drivers.mock_dmm6500 import MockDmm6500
from src.drivers.registry import (
    iter_registered_drivers,
    discover_driver_cls,
    create_driver_for_session,
)
from src.drivers.session.base import InstrumentSession


class MockSession(InstrumentSession):
    """In-memory fake instrument session for testing drivers."""

    def __init__(self, resource_name: str, idn: str = "MOCK,DMM6500"):
        super().__init__()
        self._resource_name = resource_name
        self._idn = idn
        self.writes: list[str] = []
        self.queries: list[str] = []

    @property
    def resource_name(self) -> str:
        return self._resource_name

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)

    def read(self) -> str:
        return ""

    def query(self, cmd: str) -> str:
        self.queries.append(cmd)
        if cmd.strip().upper() == "*IDN?":
            return self._idn
        return "0"

    def query_binary_values(self, cmd: str, **kwargs):
        self.queries.append(cmd)
        return []

    def close(self) -> None:
        pass


def test_mock_driver_is_registered():
    drivers = iter_registered_drivers()
    assert any(d is MockDmm6500 for d in drivers)


def test_detect_with_idn():
    sess = MockSession("GPIB0::1::INSTR", idn="MOCK,DMM6500,123")
    assert MockDmm6500.detect(sess)


def test_discover_driver_cls_prefers_hint():
    sess = MockSession("MOCK_DMM6500::SIM")
    cls = discover_driver_cls(sess, driver_hint="mockdmm6500")
    assert cls is MockDmm6500
    drv = create_driver_for_session("dev1", sess, driver_hint="mockdmm6500")
    assert isinstance(drv, MockDmm6500)


def test_configure_channels_single_and_buffered():
    sess = MockSession("MOCK_DMM6500::SIM")
    dev = MockDmm6500("dev1", sess)

    single_settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=10.0,
        batch_size=10,
        options={},
    )
    buffered_settings = ReadSettings(
        mode=ReadMode.BUFFERED,
        rate_hz=100.0,
        batch_size=50,
        options={},
    )

    dev.configure_channels({"ch1": single_settings})
    assert dev._channel_settings["ch1"].batch_size == 1

    dev.configure_channels({"ch1": buffered_settings})
    assert dev._channel_settings["ch1"].batch_size == 50


def test_start_acquisition_and_read_single_and_buffered_shapes():
    sess = MockSession("MOCK_DMM6500::SIM")
    dev = MockDmm6500("dev1", sess)

    single_settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=10.0,
        batch_size=10,
        options={},
    )
    buffered_settings = ReadSettings(
        mode=ReadMode.BUFFERED,
        rate_hz=100.0,
        batch_size=32,
        options={},
    )

    dev.configure_channels({"ch1": single_settings})
    dev.start_acquisition()
    chunks_single = dev.read()
    batch_single = chunks_single["ch1"]
    assert batch_single.values.shape == (1,)
    assert batch_single.dt is None
    assert batch_single.meta.get("mode") == "single"

    dev.configure_channels({"ch1": buffered_settings})
    dev.start_acquisition()
    batch_buf = dev.read()["ch1"]
    assert batch_buf.values.shape == (32,)
    assert batch_buf.dt == pytest.approx(0.01, rel=1e-2)
    assert batch_buf.meta.get("mode") == "buffered"


def test_read_batch_time_monotonic_in_single_mode():
    sess = MockSession("MOCK_DMM6500::SIM")
    dev = MockDmm6500("dev1", sess)

    settings = ReadSettings(
        mode=ReadMode.SINGLE,
        rate_hz=5.0,
        batch_size=1,
        options={},
    )
    dev.configure_channels({"ch1": settings})
    dev.start_acquisition()

    b1 = dev.read()["ch1"]
    time.sleep(0.05)
    b2 = dev.read()["ch1"]

    assert b2.t0 > b1.t0
    assert b1.values.shape == (1,)
    assert b2.values.shape == (1,)
