from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from src.core.services.psu.contracts import PsuSessionDevice
from src.core.services.psu.devices import (
    CompositePsuDevice,
    PsuDeviceReadback,
    Sm15Device,
    Sm15Transport,
    _CompositeMember,
    probe_psu_devices,
)


class _FakeTransport:
    def __init__(self) -> None:
        self.connected = False
        self.closed = False
        self.writes: list[str] = []
        self.queries: list[str] = []
        self._responses: dict[str, list[str]] = {
            "*IDN?": ["DELTA,SM15K,12345,1.0"],
            "STATus:REGister:A?": ["0"],
            "STATus:REGister:B?": ["7"],
            "SYSTem:ERRor?": ["0,None"] * 32,
        }

    def connect(self) -> None:
        self.connected = True

    def close(self) -> None:
        self.closed = True

    def write(self, command: str) -> None:
        self.writes.append(command)

    def query(self, command: str) -> str:
        self.queries.append(command)
        responses = self._responses.get(command)
        if not responses:
            raise AssertionError(f"Unexpected query: {command}")
        return responses.pop(0)


@dataclass
class _FakeMemberDevice:
    max_output_current_a: float
    output_enabled: bool = False
    connected: bool = False
    current_setpoint_a: float = 0.0
    voltage_readback_v: float = 5.0

    def connect(self) -> None:
        self.connected = True

    def close(self) -> None:
        self.connected = False
        self.output_enabled = False

    def enable_output(self, enabled: bool) -> None:
        self.output_enabled = bool(enabled)
        if not self.output_enabled:
            self.current_setpoint_a = 0.0

    def set_current_reference(self, amps: float) -> None:
        limit = abs(self.max_output_current_a)
        self.current_setpoint_a = max(-limit, min(limit, float(amps)))

    def tick(self, dt_s: float) -> None:
        _ = dt_s

    def readback(self) -> PsuDeviceReadback:
        current = self.current_setpoint_a if self.output_enabled else 0.0
        return PsuDeviceReadback(
            output_enabled=self.output_enabled,
            current_setpoint_a=self.current_setpoint_a,
            current_readback_a=current,
            voltage_readback_v=self.voltage_readback_v,
            power_readback_w=current * self.voltage_readback_v,
            mode="CC" if self.output_enabled else "OFF",
            status={"connected": self.connected},
        )


def test_sm15_transport_rejects_empty_and_multiline_commands() -> None:
    transport = Sm15Transport("127.0.0.1")

    with pytest.raises(RuntimeError, match="empty_command"):
        transport._encode_command("")  # type: ignore[attr-defined]

    with pytest.raises(RuntimeError, match="linebreaks"):
        transport._encode_command("OUTPut\nON")  # type: ignore[attr-defined]


def test_sm15_device_connect_uses_safe_initialization_sequence() -> None:
    device = Sm15Device(
        host="192.168.0.50",
        max_output_current_a=10.0,
        voltage_compliance_v=15.0,
        watchdog_ms=1000,
    )
    fake_transport = _FakeTransport()
    device.transport = fake_transport

    device.connect()

    assert fake_transport.connected is True
    assert fake_transport.writes == [
        "*CLS",
        "SYSTem:REMote:CV Ethernet",
        "SYSTem:REMote:CC Ethernet",
        "SYSTem:REMote:CP Ethernet",
        "SYSTem:RSD OFF",
        "SOURce:VOLtage 15.0000",
        "SOURce:CURrent 0.0000",
        "SOURce:CURrent:NEGative 0.0000",
        "OUTPut OFF",
        "SYSTem:COMmunicate:WATchdog SET,1000",
    ]
    assert "*RST" not in fake_transport.writes
    assert device.connected is True


def test_sm15_device_rejects_negative_current_when_disabled() -> None:
    device = Sm15Device(
        host="192.168.0.50",
        max_output_current_a=10.0,
        voltage_compliance_v=15.0,
        watchdog_ms=None,
        allow_negative_current=False,
    )
    device.transport = _FakeTransport()
    device.connected = True

    with pytest.raises(ValueError, match="negative current disabled"):
        device.set_current_reference(-0.5)


def test_composite_psu_device_splits_current_evenly_and_reports_members() -> None:
    first = _FakeMemberDevice(max_output_current_a=2.0)
    second = _FakeMemberDevice(max_output_current_a=1.0)
    group = CompositePsuDevice(
        [
            _composite_member("psu-a", 2.0, first),
            _composite_member("psu-b", 1.0, second),
        ]
    )

    group.connect()
    group.enable_output(True)
    group.set_current_reference(6.0)
    readback = group.readback()

    assert first.current_setpoint_a == 2.0
    assert second.current_setpoint_a == 1.0
    assert readback.current_setpoint_a == 3.0
    assert readback.current_readback_a == 3.0
    assert readback.status["aggregate_limit_hit"] is True
    assert len(readback.status["devices"]) == 2


def test_probe_psu_devices_returns_per_device_results() -> None:
    probe = probe_psu_devices(
        [
            PsuSessionDevice(
                device_id="psu-a",
                device_type="simulated_sm15",
                max_output_current_a=2.0,
                device_options={},
            ),
            PsuSessionDevice(
                device_id="psu-b",
                device_type="simulated_sm15",
                max_output_current_a=2.0,
                device_options={},
            ),
        ]
    )

    assert probe["ok"] is True
    assert probe["device_count"] == 2
    assert len(probe["devices"]) == 2
    assert all(device["ok"] for device in probe["devices"])


def _composite_member(device_id: str, max_output_current_a: float, device: Any) -> Any:
    return _CompositeMember(
        spec=PsuSessionDevice(
            device_id=device_id,
            device_type="simulated_sm15",
            max_output_current_a=max_output_current_a,
            device_options={},
        ),
        device=device,
    )
