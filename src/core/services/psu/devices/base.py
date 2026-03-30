from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PsuDeviceReadback:
    output_enabled: bool
    current_setpoint_a: float
    current_readback_a: float
    voltage_readback_v: float
    power_readback_w: float
    mode: str
    status: dict[str, Any]


class AbstractPsuDevice(ABC):
    @abstractmethod
    def connect(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def enable_output(self, enabled: bool) -> None:
        raise NotImplementedError

    @abstractmethod
    def set_current_reference(self, amps: float) -> None:
        raise NotImplementedError

    @abstractmethod
    def tick(self, dt_s: float) -> None:
        raise NotImplementedError

    @abstractmethod
    def readback(self) -> PsuDeviceReadback:
        raise NotImplementedError

    def comm_log_snapshot(self) -> list[str]:
        """Return a snapshot of the SCPI communication log, newest entries last.
        Devices without a comm log return an empty list."""
        return []

