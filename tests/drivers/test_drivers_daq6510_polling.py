from __future__ import annotations

import pytest

from src.drivers.daq6510 import Daq6510Driver
from src.drivers.session.base import InstrumentSession
from src.drivers.session.exceptions import SessionTimeoutError


class RecordingSession(InstrumentSession):
    def __init__(self) -> None:
        super().__init__()
        self.writes: list[str] = []
        self.queries: list[str] = []
        self._query_responses: dict[str, list[object]] = {}

    @property
    def resource_name(self) -> str:
        return "MOCK_DAQ6510::SIM"

    def queue_query_response(self, cmd: str, *responses: object) -> None:
        self._query_responses.setdefault(cmd, []).extend(responses)

    def write(self, cmd: str) -> None:
        self.writes.append(cmd)

    def read(self) -> str:
        return ""

    def query(self, cmd: str) -> str:
        self.queries.append(cmd)
        queued = self._query_responses.get(cmd, [])
        if queued:
            response = queued.pop(0)
            if isinstance(response, Exception):
                raise response
            return str(response)
        if cmd == "SYST:ERR?":
            return "+0,No error"
        return ""

    def query_binary_values(self, cmd: str, **kwargs):
        _ = cmd, kwargs
        return []

    def close(self) -> None:
        return


def test_write_and_query_do_not_poll_error_queue_on_success() -> None:
    session = RecordingSession()
    session.queue_query_response("*IDN?", "KEITHLEY,DAQ6510,123,1.0")
    driver = Daq6510Driver("dev1", session)

    driver._write(":ABOR")
    assert session.queries == []

    response = driver._query("*IDN?")
    assert response == "KEITHLEY,DAQ6510,123,1.0"
    assert session.queries == ["*IDN?"]


def test_single_polled_uses_exclusive_route_and_reopens_all_channels() -> None:
    session = RecordingSession()
    session.queue_query_response(":READ?", "1.0", "2.0")
    driver = Daq6510Driver("dev1", session)
    driver._scan_channels = ["101", "102"]

    chunks = driver._read_single_polled()

    assert list(chunks) == ["101", "102"]
    assert session.writes == [
        ":ROUT:CLOS:EXCL (@101)",
        ":ROUT:CLOS:EXCL (@102)",
        ":ROUT:OPEN:ALL",
    ]
    assert session.queries == [":READ?", ":READ?"]


def test_single_polled_logs_error_queue_only_after_read_failure() -> None:
    session = RecordingSession()
    session.queue_query_response(":READ?", SessionTimeoutError("boom"))
    session.queue_query_response("SYST:ERR?", "-230,Data corrupt or stale", "+0,No error")
    driver = Daq6510Driver("dev1", session)
    driver._scan_channels = ["101"]

    chunks = driver._read_single_polled()

    assert chunks == {}
    assert session.writes == [
        ":ROUT:CLOS:EXCL (@101)",
        ":ROUT:OPEN:ALL",
    ]
    assert session.queries == [
        ":READ?",
        "SYST:ERR?",
        "SYST:ERR?",
    ]
