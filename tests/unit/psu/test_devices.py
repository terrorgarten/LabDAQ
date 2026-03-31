from __future__ import annotations

import logging
import socket
from dataclasses import dataclass
from typing import Any, cast

import pytest
from src.core.services.psu.contracts import PsuSessionDevice
from src.core.services.psu.devices import (
    AbstractPsuDevice,
    CompositePsuDevice,
    PsuCommunicationError,
    PsuDeviceReadback,
    Sm15CommandError,
    Sm15Device,
    Sm15Transport,
    _CompositeMember,
    create_psu_device,
    probe_psu_devices,
    register_psu_device_factory,
)


class _FakeTransport:
    def __init__(self) -> None:
        self.connected = False
        self.closed = False
        self.writes: list[str] = []
        self.queries: list[str] = []
        self._responses: dict[str, list[str]] = {
            "*IDN?": ["DELTA,SM15K,12345,1.0"],
            "SOURce:CURrent:MAXimum?": ["400.0"],
            "SOURce:VOLtage:MAXimum?": ["15.0"],
            "SOURce:CURrent:NEGative:MAXimum?": ["400.0"],
            "SOURce:CURrent?": ["12.0"],
            "OUTPut?": ["0"] * 32,
            "MEASure:CURrent?": ["11.5"] * 32,
            "MEASure:VOLtage?": ["10.0"] * 32,
            "SYSTem:ERRor?": ["0,None"] * 128,
            "SYSTem:REMote:CV?": ["REMOTE"] * 8,
            "SYSTem:REMote:CC?": ["REMOTE"] * 8,
            "SYSTem:REMote:CP?": ["REMOTE"] * 8,
            "STATus:REGister:A?": ["2"] * 32,  # CC bit
            "STATus:REGister:B?": ["7"] * 32,  # Rem CV+CC+CP bits
            "SYSTem:COMmunicate:WATchdog?": ["1000"] * 64,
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

    def comm_log_snapshot(self) -> list[str]:
        return []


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


def test_sm15_transport_connect_failure_includes_endpoint_and_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise_timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise socket.timeout("timed out")

    monkeypatch.setattr(socket, "create_connection", _raise_timeout)
    transport = Sm15Transport("192.168.0.50", port=8462, timeout_s=3.5)

    with pytest.raises(PsuCommunicationError) as exc_info:
        transport.connect()

    text = str(exc_info.value)
    assert "connect_failed:192.168.0.50:8462" in text
    assert "timeout=3.5s" in text


def test_sm15_device_connect_emits_info_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="src.core.services.psu.devices")
    device = Sm15Device(
        host="192.168.0.50",
        max_output_current_a=10.0,
        voltage_compliance_v=15.0,
        watchdog_ms=1000,
    )
    device.transport = _FakeTransport()

    device.connect()

    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert "SM15 device connect start endpoint=192.168.0.50:8462" in joined
    assert "SM15 device connected endpoint=192.168.0.50:8462" in joined


@pytest.mark.parametrize(
    "response",
    ["0,None", "0, None", "+0,None", "0,No Error", '0,"No error"'],
)
def test_sm15_error_queue_zero_code_is_treated_as_ok(response: str) -> None:
    device = Sm15Device(host="192.168.0.50", max_output_current_a=10.0, voltage_compliance_v=15.0)
    transport = _FakeTransport()
    transport._responses["SYSTem:ERRor?"] = [response]
    device.transport = transport

    device._raise_if_error_queued()


def test_sm15_error_queue_nonzero_raises_sm15_command_error() -> None:
    device = Sm15Device(host="192.168.0.50", max_output_current_a=10.0, voltage_compliance_v=15.0)
    transport = _FakeTransport()
    transport._responses["SYSTem:ERRor?"] = ["-104,Data type error"]
    device.transport = transport

    with pytest.raises(Sm15CommandError) as exc_info:
        device._raise_if_error_queued()

    assert exc_info.value.code == -104
    assert "Data type error" in exc_info.value.message


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("0", 0), ("0.0000", 0), ("8192.0", 8192)],
)
def test_sm15_query_int_parses_integer_and_float_text(raw: str, expected: int) -> None:
    device = Sm15Device(host="192.168.0.50", max_output_current_a=10.0, voltage_compliance_v=15.0)
    transport = _FakeTransport()
    transport._responses["STATus:REGister:A?"] = [raw]
    transport._responses["SYSTem:ERRor?"] = ["0,None"]
    device.transport = transport

    assert device._query_int("STATus:REGister:A?") == expected


def test_sm15_query_float_strips_whitespace() -> None:
    device = Sm15Device(host="192.168.0.50", max_output_current_a=10.0, voltage_compliance_v=15.0)
    transport = _FakeTransport()
    transport._responses["MEASure:CURrent?"] = [" 12.345 "]
    transport._responses["SYSTem:ERRor?"] = ["0,None"]
    device.transport = transport

    assert device._query_float("MEASure:CURrent?") == pytest.approx(12.345)


def test_sm15_device_connect_uses_safe_initialization_sequence_and_queries_limits() -> None:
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
        "SYSTem:REMote:CV REMote",
        "SYSTem:REMote:CC REMote",
        "SYSTem:RSD OFF",
        "SOURce:VOLtage 15.0000",
        "SOURce:CURrent 0.0000",
        "OUTPut OFF",
        "SYSTem:COMmunicate:WATchdog SET,1000",
    ]
    assert "*RST" not in fake_transport.writes
    assert "SOURce:CURrent:MAXimum?" in fake_transport.queries
    assert "SOURce:VOLtage:MAXimum?" in fake_transport.queries
    assert "SOURce:CURrent:NEGative:MAXimum?" not in fake_transport.queries
    # verify_remote=True (default): only CV?/CC? are mandatory at connect time.
    assert "SYSTem:REMote:CV?" in fake_transport.queries
    assert "SYSTem:REMote:CC?" in fake_transport.queries
    assert "SYSTem:REMote:CP?" not in fake_transport.queries
    assert device.device_max_current_a == pytest.approx(400.0)
    assert device.device_max_voltage_v == pytest.approx(15.0)
    assert device.device_max_negative_current_a is None
    assert device.connected is True


def test_sm15_connect_with_poll_after_write_disabled_does_not_poll_after_writes() -> None:
    device = Sm15Device(
        host="192.168.0.50",
        max_output_current_a=10.0,
        voltage_compliance_v=15.0,
        watchdog_ms=None,
        verify_remote=False,
        poll_errors_after_write=False,
    )
    fake_transport = _FakeTransport()
    device.transport = fake_transport

    device.connect()

    # With poll_errors_after_write=False, connect must not consume the error queue.
    assert fake_transport.queries.count("SYSTem:ERRor?") == 0


def test_sm15_connect_clamps_voltage_to_device_maximum() -> None:
    device = Sm15Device(
        host="192.168.0.50",
        max_output_current_a=10.0,
        voltage_compliance_v=15.0,
        watchdog_ms=None,
        verify_remote=False,
    )
    fake_transport = _FakeTransport()
    fake_transport._responses["SOURce:VOLtage:MAXimum?"] = ["5.0"]
    device.transport = fake_transport

    device.connect()

    assert "SOURce:VOLtage 5.0000" in fake_transport.writes
    assert "SOURce:VOLtage 15.0000" not in fake_transport.writes


def test_sm15_connect_scales_programming_when_reported_limits_match_programming_range() -> None:
    device = Sm15Device(
        host="192.168.0.50",
        max_output_current_a=400.0,
        voltage_compliance_v=15.0,
        watchdog_ms=None,
        verify_remote=False,
    )
    fake_transport = _FakeTransport()
    fake_transport._responses["SOURce:CURrent:MAXimum?"] = ["5.0"]
    fake_transport._responses["SOURce:VOLtage:MAXimum?"] = ["5.0"]
    device.transport = fake_transport

    device.connect()
    device.set_current_reference(1.0)

    assert "SOURce:VOLtage 5.0000" in fake_transport.writes
    assert "SOURce:CURrent 0.0125" in fake_transport.writes
    assert device.readback().status["uses_scaled_programming"] is True


def test_sm15_readback_uses_local_setpoint_and_surfaces_error_fields() -> None:
    device = Sm15Device(
        host="192.168.0.50",
        max_output_current_a=10.0,
        voltage_compliance_v=15.0,
        verify_remote=False,
    )
    fake_transport = _FakeTransport()
    device.transport = fake_transport
    device.current_setpoint_a = 7.25
    device.device_max_current_a = 400.0
    device.device_max_voltage_v = 15.0
    device.connected = True
    # Simulate a previously observed error stored in instance state (via
    # _raise_if_error_queued or _flush_error_queue) — readback must not
    # drain SYSTem:ERRor? itself (that would destructively consume the queue).
    device._last_error_code = -221
    device._last_error_message = "Settings conflict"

    readback = device.readback()

    assert readback.current_setpoint_a == pytest.approx(7.25)
    assert "SOURce:CURrent?" not in fake_transport.queries
    # Readback must NOT query SYSTem:ERRor? (non-destructive contract).
    assert "SYSTem:ERRor?" not in fake_transport.queries
    # Last explicitly polled error is surfaced from instance state.
    assert readback.status["last_error_code"] == -221
    assert readback.status["last_error_message"] == "Settings conflict"
    assert readback.status["device_max_current_a"] == pytest.approx(400.0)
    assert readback.status["device_max_voltage_v"] == pytest.approx(15.0)
    assert readback.status["supports_remote_cp"] is False
    assert readback.status["output_enabled"] is False  # OUTPut? returns "0"
    assert readback.status["status_reg_a"] is None
    assert readback.status["status_reg_b"] is None
    assert "STATus:REGister:A?" not in fake_transport.queries
    assert "STATus:REGister:B?" not in fake_transport.queries


def test_sm15_positive_current_does_not_write_negative_channel_when_disabled() -> None:
    device = Sm15Device(
        host="192.168.0.50",
        max_output_current_a=10.0,
        voltage_compliance_v=15.0,
        watchdog_ms=None,
        allow_negative_current=False,
    )
    fake_transport = _FakeTransport()
    device.transport = fake_transport
    device.connected = True

    device.set_current_reference(1.5)

    assert fake_transport.writes == ["SOURce:CURrent 1.5000"]


def test_sm15_tick_does_not_query_watchdog() -> None:
    device = Sm15Device(
        host="192.168.0.50",
        max_output_current_a=10.0,
        voltage_compliance_v=15.0,
        watchdog_ms=1000,
    )
    fake_transport = _FakeTransport()
    device.transport = fake_transport
    device.connected = True

    device.tick(0.1)

    assert "SYSTem:COMmunicate:WATchdog?" not in fake_transport.queries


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


def test_composite_psu_device_distributes_current_by_share_weight() -> None:
    first = _FakeMemberDevice(max_output_current_a=10.0)
    second = _FakeMemberDevice(max_output_current_a=10.0)
    group = CompositePsuDevice(
        [
            _CompositeMember(
                spec=PsuSessionDevice(
                    device_id="psu-a",
                    device_type="simulated_sm15",
                    max_output_current_a=10.0,
                    share_weight=1.0,
                    device_options={},
                ),
                device=cast(AbstractPsuDevice, first),
            ),
            _CompositeMember(
                spec=PsuSessionDevice(
                    device_id="psu-b",
                    device_type="simulated_sm15",
                    max_output_current_a=10.0,
                    share_weight=3.0,
                    device_options={},
                ),
                device=cast(AbstractPsuDevice, second),
            ),
        ]
    )

    group.connect()
    group.enable_output(True)
    group.set_current_reference(8.0)

    assert first.current_setpoint_a == pytest.approx(2.0)
    assert second.current_setpoint_a == pytest.approx(6.0)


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


def test_create_sm15_device_parses_host_with_embedded_port() -> None:
    device = create_psu_device(
        "sm15",
        max_output_current_a=10.0,
        options={
            "host": "192.168.0.55:8463",
            "voltage_compliance_v": 15.0,
        },
    )

    assert isinstance(device, Sm15Device)
    assert device.host == "192.168.0.55"
    assert device.port == 8463


def test_create_sm15_device_prefers_explicit_port_option() -> None:
    device = create_psu_device(
        "sm15",
        max_output_current_a=10.0,
        options={
            "host": "192.168.0.55:8463",
            "port": 8462,
            "voltage_compliance_v": 15.0,
        },
    )

    assert isinstance(device, Sm15Device)
    assert device.host == "192.168.0.55"
    assert device.port == 8462


def test_register_psu_device_factory_supports_custom_device_type() -> None:
    register_psu_device_factory(
        "custom_sim",
        lambda max_output_current_a, _options: SimulatedDevice(max_output_current_a=max_output_current_a),
    )

    device = create_psu_device("custom_sim", max_output_current_a=1.5, options={})

    assert isinstance(device, SimulatedDevice)
    assert device.max_output_current_a == pytest.approx(1.5)


@dataclass
class SimulatedDevice(AbstractPsuDevice):
    max_output_current_a: float

    def connect(self) -> None:
        return None

    def close(self) -> None:
        return None

    def enable_output(self, enabled: bool) -> None:
        _ = enabled

    def set_current_reference(self, amps: float) -> None:
        _ = amps

    def tick(self, dt_s: float) -> None:
        _ = dt_s

    def readback(self) -> PsuDeviceReadback:
        return PsuDeviceReadback(
            output_enabled=False,
            current_setpoint_a=0.0,
            current_readback_a=0.0,
            voltage_readback_v=0.0,
            power_readback_w=0.0,
            mode="OFF",
            status={},
        )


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
