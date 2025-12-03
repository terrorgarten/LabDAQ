from __future__ import annotations

import pytest

from src.core.models import ReadMode, ReadSettings
from src.drivers.mock_daq6510 import MockDaq6510
from src.drivers.session.base import InstrumentSession


class MockSession(InstrumentSession):
    def __init__(self, resource_name: str, idn: str = "MOCK,DAQ6510,1.0"):
        super().__init__()
        self._resource_name = resource_name
        self._idn = idn
        self.writes: list[str] = []
        self.queries: list[str] = []

    @property
    def resource_name(self) -> str:
        return self._resource_name

    def write(self, cmd: str) -> None:  # pragma: no cover - unused
        pass

    def read(self) -> str:  # pragma: no cover - unused
        return ""

    def query(self, cmd: str) -> str:
        if cmd.strip().upper() == "*IDN?":
            return self._idn
        return "0"

    def query_binary_values(self, cmd: str, **kwargs):  # pragma: no cover - unused
        return []

    def close(self) -> None:  # pragma: no cover - unused
        pass


@pytest.fixture
def session() -> MockSession:
    return MockSession("TCPIP0::MOCK::INSTR")


def test_detect(session: MockSession) -> None:
    assert MockDaq6510.detect(session)


def test_configure_channels_validates_ids(session: MockSession) -> None:
    drv = MockDaq6510("dev", session)
    settings = ReadSettings(mode=ReadMode.SINGLE, rate_hz=5.0, batch_size=1, options={})
    drv.configure_channels({"101": settings})
    with pytest.raises(ValueError):
        drv.configure_channels({"999": settings})


def test_read_single_mode_returns_each_channel(session: MockSession) -> None:
    drv = MockDaq6510("dev", session, scan_capable=False)
    settings = ReadSettings(mode=ReadMode.SINGLE, rate_hz=5.0, batch_size=1, options={})
    drv.configure_channels({"101": settings, "102": settings})
    drv.start_acquisition()

    chunks = drv.read()
    assert set(chunks.keys()) == {"101", "102"}
    assert all(chunk.mode is ReadMode.SINGLE for chunk in chunks.values())


def test_read_buffered_scan_mode(session: MockSession) -> None:
    drv = MockDaq6510("dev", session, scan_capable=True)
    settings = ReadSettings(mode=ReadMode.BUFFERED, rate_hz=20.0, batch_size=8, options={})
    drv.configure_channels({"101": settings, "102": settings})
    drv.start_acquisition()

    chunks = drv.read()
    assert set(chunks.keys()) == {"101", "102"}
    for chunk in chunks.values():
        assert chunk.mode is ReadMode.BUFFERED
        assert chunk.values.shape == (8,)
        assert chunk.dt == pytest.approx(0.05, rel=1e-3)
