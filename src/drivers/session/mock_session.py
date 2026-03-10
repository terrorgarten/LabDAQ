from __future__ import annotations

import time
from typing import Any, Dict

from .base import InstrumentSession
from .exceptions import SessionCommunicationError
from .timing import measure_rtt


def _default_idn_for_resource(resource_name: str) -> str:
    token = resource_name.upper()
    if "DMM6500" in token:
        return "MOCK,DMM6500,1.0"
    if "DAQ6510" in token:
        return "MOCK,DAQ6510,1.0"
    if "DMM7510" in token:
        return "MOCK,DMM7510,1.0"
    return "MOCK,INSTRUMENT,1.0"


class MockSession(InstrumentSession):
    """In-memory session backend for simulated devices and offline tests."""

    def __init__(
        self,
        resource_name: str,
        *,
        idn: str | None = None,
        responses: Dict[str, str] | None = None,
        latency_ms: float = 0.0,
    ) -> None:
        super().__init__()
        self._resource_name = str(resource_name)
        self._idn = str(idn or _default_idn_for_resource(self._resource_name))
        self._responses = {str(k).strip().upper(): str(v) for k, v in (responses or {}).items()}
        self._latency_s = max(0.0, float(latency_ms) / 1000.0)

        self.read_termination: str | None = "\n"
        self.write_termination: str | None = "\n"

        self._closed = False
        self.writes: list[str] = []
        self.queries: list[str] = []

    @property
    def resource_name(self) -> str:
        return self._resource_name

    def _ensure_open(self) -> None:
        if self._closed:
            raise SessionCommunicationError(f"Mock session '{self._resource_name}' is closed")

    def _simulate_latency(self) -> None:
        if self._latency_s > 0.0:
            time.sleep(self._latency_s)

    def write(self, cmd: str) -> None:
        self._ensure_open()
        with measure_rtt() as timer:
            self._simulate_latency()
            self.writes.append(str(cmd))
        self._set_last_rtt_seconds(timer.elapsed_seconds)

    def read(self) -> str:
        self._ensure_open()
        with measure_rtt() as timer:
            self._simulate_latency()
            result = ""
        self._set_last_rtt_seconds(timer.elapsed_seconds)
        return result

    def query(self, cmd: str) -> str:
        self._ensure_open()
        key = str(cmd).strip().upper()
        with measure_rtt() as timer:
            self._simulate_latency()
            self.queries.append(str(cmd))
            if key == "*IDN?":
                result = self._idn
            else:
                result = self._responses.get(key, "0")
        self._set_last_rtt_seconds(timer.elapsed_seconds)
        return result

    def query_binary_values(self, cmd: str, **kwargs: Any):
        self._ensure_open()
        with measure_rtt() as timer:
            self._simulate_latency()
            self.queries.append(str(cmd))
            result = []
        self._set_last_rtt_seconds(timer.elapsed_seconds)
        return result

    def close(self) -> None:
        self._closed = True

    def reconnect(self) -> None:
        self._closed = False
