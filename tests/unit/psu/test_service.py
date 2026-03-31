from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from src.core.services.common.contracts import ServiceState
from src.core.services.psu.service import run_psu_service


class _StoppedEvent:
    def is_set(self) -> bool:
        return True


class _LoopStopEvent:
    def __init__(self, iterations: int) -> None:
        self._remaining = int(iterations)

    def is_set(self) -> bool:
        if self._remaining <= 0:
            return True
        self._remaining -= 1
        return False


class _FakeCommandQueue:
    def get_nowait(self) -> Any:
        raise __import__("queue").Empty()


@dataclass
class _FakeReadback:
    output_enabled: bool
    current_setpoint_a: float
    current_readback_a: float
    voltage_readback_v: float
    power_readback_w: float
    mode: str
    status: dict[str, Any]


class _FakeDevice:
    def __init__(self) -> None:
        self.connected = False
        self.tick_calls: list[float] = []
        self.current_commands: list[float] = []
        self.output_commands: list[bool] = []

    def connect(self) -> None:
        self.connected = True

    def close(self) -> None:
        self.connected = False

    def enable_output(self, enabled: bool) -> None:
        self.output_commands.append(bool(enabled))

    def set_current_reference(self, amps: float) -> None:
        self.current_commands.append(float(amps))

    def tick(self, dt_s: float) -> None:
        self.tick_calls.append(float(dt_s))

    def readback(self) -> _FakeReadback:
        return _FakeReadback(
            output_enabled=True,
            current_setpoint_a=1.25,
            current_readback_a=1.10,
            voltage_readback_v=4.8,
            power_readback_w=5.28,
            mode="ON",
            status={
                "host": "192.168.1.124",
                "idn": "DELTA",
                "comm_log": [
                    "15:40:00 TX SOURce:CURrent 1.2500",
                    "15:40:00 TX OUTPut?",
                    "15:40:00 RX 1",
                ],
            },
        )


class _FakeRuntime:
    instances: list["_FakeRuntime"] = []

    def __init__(self, **_: Any) -> None:
        self.heartbeats: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        _FakeRuntime.instances.append(self)

    def publish_event(self, *, event: str, payload: dict[str, Any], severity: str | None = None) -> None:
        self.events.append({"event": event, "payload": payload, "severity": severity})

    def heartbeat_due(self, *, now_monotonic: float) -> bool:
        _ = now_monotonic
        return True

    def publish_heartbeat(
        self,
        *,
        state: ServiceState,
        ready: bool,
        status: dict[str, Any],
        metrics: dict[str, Any],
        reason: str | None = None,
        now_monotonic: float | None = None,
    ) -> None:
        self.heartbeats.append(
            {
                "state": state,
                "ready": ready,
                "status": dict(status),
                "metrics": dict(metrics),
                "reason": reason,
                "now_monotonic": now_monotonic,
            }
        )

    def close(self) -> None:
        return


class _FakeSubscriber:
    def __init__(self, **_: Any) -> None:
        self.latest_value = 1.75
        self.latest_timestamp_s = 100.0

    def start(self) -> None:
        return

    def drain(self) -> None:
        return

    def close(self) -> None:
        return


def test_run_psu_service_preserves_session_validation_error() -> None:
    with pytest.raises(ValueError, match="device_type is required"):
        run_psu_service(
            config_path=None,
            stop_event=_StoppedEvent(),
            command_queue=None,
            session_request={
                "input_signal_id": "__simulated_device_current__",
                "target_current_a": 1.0,
                "ramp_rate_a_per_s": 1.0,
                "max_output_current_a": 5.0,
                "tick_rate_hz": 10.0,
            },
            run_context_fields={},
            watchdog_endpoint=None,
            observability_endpoint=None,
        )


def test_run_psu_service_uses_live_feedback_value_from_acquisition_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_device = _FakeDevice()
    _FakeRuntime.instances.clear()

    monkeypatch.setattr("src.core.services.psu.service.create_psu_device_group", lambda devices: fake_device)
    monkeypatch.setattr("src.core.services.psu.service.ManagedServiceRuntime", _FakeRuntime)
    monkeypatch.setattr("src.core.services.psu.service._FeedbackStreamSubscriber", _FakeSubscriber)
    monkeypatch.setattr(
        "src.core.services.psu.service.load_system_config",
        lambda path: SimpleNamespace(
            stream=SimpleNamespace(enabled=True, endpoint="tcp://127.0.0.1:5555", topic_prefix="data.")
        ),
    )
    monotonic_values = iter([10.0, 10.2, 10.2, 10.2, 10.2])
    time_values = iter([100.0, 100.1, 100.2, 100.3, 100.4, 100.5])
    monkeypatch.setattr("src.core.services.psu.service.time.monotonic", lambda: next(monotonic_values))
    monkeypatch.setattr("src.core.services.psu.service.time.time", lambda: next(time_values))
    monkeypatch.setattr("src.core.services.psu.service.time.sleep", lambda seconds: None)

    run_psu_service(
        config_path="dummy.yaml",
        stop_event=_LoopStopEvent(1),
        command_queue=_FakeCommandQueue(),
        session_request={
            "device_type": "sm15",
            "input_signal_id": "daq.current",
            "target_current_a": 2.0,
            "ramp_rate_a_per_s": 1.0,
            "max_output_current_a": 5.0,
            "tick_rate_hz": 5.0,
            "output_enabled": True,
            "device_options": {
                "host": "192.168.1.124",
                "voltage_compliance_v": 5.0,
            },
        },
        run_context_fields={},
        watchdog_endpoint=None,
        observability_endpoint=None,
        heartbeat_interval_s=0.25,
    )

    runtime = _FakeRuntime.instances[-1]
    running_heartbeats = [item for item in runtime.heartbeats if item["ready"]]
    assert running_heartbeats
    latest = running_heartbeats[-1]["status"]
    assert latest["input_signal_id"] == "daq.current"
    assert latest["measured_current_a"] == pytest.approx(1.75)
    assert latest["feedback_stale"] is False
    assert latest["device_status"]["comm_log"][-1] == "15:40:00 RX 1"
    assert fake_device.current_commands
