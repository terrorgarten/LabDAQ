from __future__ import annotations

import queue as pyqueue
import socket
import time

import pytest
from src.core.services.common.contracts import (
    ServiceHeartbeat,
    ServiceIdentity,
    ServiceKind,
    ServiceState,
)
from src.core.services.common.status_publisher import publish_watchdog_heartbeat_once
from src.core.services.common.status_snapshot import service_state
from src.core.services.supervisor.service import SupervisorRuntime


class _FakeEvent:
    def __init__(self) -> None:
        self._set = False

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True


class _FakeProcess:
    _next_pid = 8000

    def __init__(self, **kwargs: object) -> None:
        self._kwargs = dict(kwargs)
        self._alive = False
        self.exitcode = 0
        self.pid = _FakeProcess._next_pid
        _FakeProcess._next_pid += 1

    def start(self) -> None:
        self._alive = True
        self._emit_ready_heartbeat()

    def is_alive(self) -> bool:
        return self._alive

    def join(self, timeout: float | None = None) -> None:
        _ = timeout
        self._alive = False

    def terminate(self) -> None:
        self._alive = False

    def _emit_ready_heartbeat(self) -> None:
        process_kwargs = self._kwargs.get("kwargs")
        if not isinstance(process_kwargs, dict):
            return
        watchdog_endpoint = process_kwargs.get("watchdog_endpoint")
        if not watchdog_endpoint:
            return
        identity = ServiceIdentity(
            kind=ServiceKind.PSU,
            instance_id="psu-main",
            display_name="PSU",
        )
        for _ in range(3):
            publish_watchdog_heartbeat_once(
                str(watchdog_endpoint),
                ServiceHeartbeat(
                    identity=identity,
                    state=ServiceState.RUNNING,
                    timestamp_s=time.time(),
                    uptime_s=0.1,
                    pid=self.pid,
                    ready=True,
                    status={
                        "control_state": "tracking",
                        "input_signal_id": "__simulated_device_current__",
                    },
                    metrics={"loop_iterations": 1},
                ),
            )
            time.sleep(0.01)


def _reserve_tcp_endpoint() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
    return f"tcp://{host}:{port}"


def _mark_psu_ready(self: SupervisorRuntime, timeout_s: float) -> None:
    _ = timeout_s
    process = self._psu_process  # type: ignore[attr-defined]
    now_s = time.time()
    self._psu_state = ServiceState.RUNNING.value  # type: ignore[attr-defined]
    self._psu_last_heartbeat_s = now_s  # type: ignore[attr-defined]
    self._psu_last_heartbeat = {  # type: ignore[attr-defined]
        "timestamp_s": now_s,
        "uptime_s": 0.1,
        "ready": True,
        "heartbeat_drop_count": 0,
        "identity": {
            "kind": ServiceKind.PSU.value,
            "instance_id": "psu-main",
            "display_name": "PSU",
        },
        "state": ServiceState.RUNNING.value,
        "status": {
            "control_state": "tracking",
            "input_signal_id": "__simulated_device_current__",
        },
        "metrics": {"loop_iterations": 1},
        "reason": None,
        "pid": getattr(process, "pid", None),
    }


@pytest.fixture()
def runtime(monkeypatch: pytest.MonkeyPatch) -> SupervisorRuntime:
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Event", _FakeEvent)
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Process", _FakeProcess)
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Queue", pyqueue.Queue)
    monkeypatch.setattr(SupervisorRuntime, "_wait_for_psu_ready_locked", _mark_psu_ready)
    runtime = SupervisorRuntime(
        control_endpoint=_reserve_tcp_endpoint(),
        observability_endpoint=_reserve_tcp_endpoint(),
        observability_ingest_endpoint=_reserve_tcp_endpoint(),
        watchdog_endpoint=_reserve_tcp_endpoint(),
    )
    runtime.start()
    try:
        yield runtime
    finally:
        runtime.shutdown()


def test_start_psu_with_simulated_signal_starts_service(runtime: SupervisorRuntime) -> None:
    response = runtime.handle_command(
        "start_psu",
        {
            "device_type": "simulated_sm15",
            "input_signal_id": "__simulated_device_current__",
            "target_current_a": 1.0,
            "ramp_rate_a_per_s": 0.25,
            "max_output_current_a": 5.0,
            "tick_rate_hz": 10.0,
        },
    )

    assert response["ok"] is True
    assert service_state(response["status"], "psu") == "running"


def test_start_psu_with_grouped_devices_starts_single_logical_service(runtime: SupervisorRuntime) -> None:
    response = runtime.handle_command(
        "start_psu",
        {
            "input_signal_id": "__simulated_device_current__",
            "target_current_a": 1.0,
            "ramp_rate_a_per_s": 0.25,
            "tick_rate_hz": 10.0,
            "devices": [
                {
                    "device_id": "psu-a",
                    "device_type": "simulated_sm15",
                    "max_output_current_a": 3.0,
                    "device_options": {},
                },
                {
                    "device_id": "psu-b",
                    "device_type": "simulated_sm15",
                    "max_output_current_a": 3.0,
                    "device_options": {},
                },
            ],
        },
    )

    assert response["ok"] is True
    assert service_state(response["status"], "psu") == "running"


def test_start_psu_with_real_signal_requires_active_acquisition(runtime: SupervisorRuntime) -> None:
    response = runtime.handle_command(
        "start_psu",
        {
            "device_type": "simulated_sm15",
            "input_signal_id": "daq.current",
            "target_current_a": 1.0,
            "ramp_rate_a_per_s": 0.25,
            "max_output_current_a": 5.0,
            "tick_rate_hz": 10.0,
        },
    )

    assert response["ok"] is False
    assert response["error"] == "psu_requires_active_acquisition"


def test_start_psu_accepts_plugin_output_signal_from_active_config(
    runtime: SupervisorRuntime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime._acq_process = _FakeProcess()  # type: ignore[attr-defined]
    runtime._acq_process._alive = True  # type: ignore[attr-defined]
    runtime._config_path = "dummy.yaml"  # type: ignore[attr-defined]

    plugin_output = type("PluginOutput", (), {"id": "current"})()
    plugin_cfg = type("PluginCfg", (), {"outputs": [plugin_output]})()
    fake_cfg = type("Cfg", (), {"signals": [], "plugins": type("Plugins", (), {"global_plugins": [plugin_cfg]})()})()
    monkeypatch.setattr("src.core.services.supervisor.service.load_system_config", lambda _path: fake_cfg)
    monkeypatch.setattr("src.core.services.supervisor.service.probe_psu_devices", lambda devices: {"ok": True, "message": "ok", "devices": devices})

    response = runtime.handle_command(
        "start_psu",
        {
            "device_type": "simulated_sm15",
            "input_signal_id": "current",
            "target_current_a": 1.0,
            "ramp_rate_a_per_s": 0.25,
            "max_output_current_a": 5.0,
            "tick_rate_hz": 10.0,
        },
    )

    assert response["ok"] is True


def test_start_psu_rejects_invalid_request_before_process_start(runtime: SupervisorRuntime) -> None:
    response = runtime.handle_command(
        "start_psu",
        {
            "device_type": "simulated_sm15",
            "input_signal_id": "__simulated_device_current__",
            "target_current_a": 1.0,
            "ramp_rate_a_per_s": 0.0,
            "max_output_current_a": 5.0,
            "tick_rate_hz": 10.0,
        },
    )

    assert response["ok"] is False
    assert response["error"] == "invalid_psu_request:ramp_rate_a_per_s must be > 0"


def test_psu_control_requires_running_service(runtime: SupervisorRuntime) -> None:
    response = runtime.handle_command("psu_control", {"action": "hold"})

    assert response["ok"] is False
    assert response["error"] == "psu_not_running"


def test_psu_control_rejects_invalid_action(runtime: SupervisorRuntime) -> None:
    started = runtime.handle_command(
        "start_psu",
        {
            "device_type": "simulated_sm15",
            "input_signal_id": "__simulated_device_current__",
            "target_current_a": 1.0,
            "ramp_rate_a_per_s": 0.25,
            "max_output_current_a": 5.0,
            "tick_rate_hz": 10.0,
        },
    )
    assert started["ok"] is True

    response = runtime.handle_command("psu_control", {"action": "bogus"})

    assert response["ok"] is False
    assert response["error"] == "invalid_psu_command:Unsupported PSU action: bogus"


def test_test_psu_connection_returns_device_status(runtime: SupervisorRuntime) -> None:
    response = runtime.handle_command(
        "test_psu_connection",
        {
            "device_type": "simulated_sm15",
            "max_output_current_a": 5.0,
        },
    )

    assert response["ok"] is True
    assert response["device_status"]["device_type"] == "simulated_sm15"
    assert response["device_status"]["mode"] == "OFF"


def test_test_psu_connection_accepts_grouped_devices(runtime: SupervisorRuntime) -> None:
    response = runtime.handle_command(
        "test_psu_connection",
        {
            "devices": [
                {
                    "device_id": "psu-a",
                    "device_type": "simulated_sm15",
                    "max_output_current_a": 2.0,
                    "device_options": {},
                },
                {
                    "device_id": "psu-b",
                    "device_type": "simulated_sm15",
                    "max_output_current_a": 2.0,
                    "device_options": {},
                },
            ]
        },
    )

    assert response["ok"] is True
    assert response["device_status"]["device_count"] == 2
    assert response["device_status"]["device_type"] == "simulated_sm15_group"


def test_start_psu_returns_probe_details_when_connection_preflight_fails(
    runtime: SupervisorRuntime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "src.core.services.supervisor.service.probe_psu_devices",
        lambda devices: {
            "ok": False,
            "message": "sm15-1: Timed out while connecting to 192.168.0.99.",
            "device_count": len(devices),
            "devices": [
                {
                    "device_id": "sm15-1",
                    "host": "192.168.0.99",
                    "ok": False,
                    "mode": "ERROR",
                    "output_enabled": False,
                    "current_readback_a": 0.0,
                    "message": "Timed out while connecting to 192.168.0.99.",
                }
            ],
        },
    )

    response = runtime.handle_command(
        "start_psu",
        {
            "device_type": "sm15",
            "input_signal_id": "__simulated_device_current__",
            "target_current_a": 1.0,
            "ramp_rate_a_per_s": 0.25,
            "max_output_current_a": 5.0,
            "tick_rate_hz": 10.0,
            "device_options": {
                "host": "192.168.0.99",
                "voltage_compliance_v": 15.0,
            },
        },
    )

    assert response["ok"] is False
    assert response["error"].startswith("psu_connection_failed:")
    assert response["device_status"]["devices"][0]["host"] == "192.168.0.99"


def test_test_psu_connection_returns_probe_details_on_failure(
    runtime: SupervisorRuntime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "src.core.services.supervisor.service.probe_psu_devices",
        lambda devices: {
            "ok": False,
            "message": "sm15-1: Timed out while connecting to 192.168.0.99.",
            "device_count": len(devices),
            "devices": [
                {
                    "device_id": "sm15-1",
                    "host": "192.168.0.99",
                    "ok": False,
                    "mode": "ERROR",
                    "output_enabled": False,
                    "current_readback_a": 0.0,
                    "message": "Timed out while connecting to 192.168.0.99.",
                }
            ],
        },
    )

    response = runtime.handle_command(
        "test_psu_connection",
        {
            "device_type": "sm15",
            "max_output_current_a": 5.0,
            "device_options": {
                "host": "192.168.0.99",
                "voltage_compliance_v": 15.0,
            },
        },
    )

    assert response["ok"] is False
    assert response["error"].startswith("psu_connection_failed:")
    assert response["device_status"]["devices"][0]["message"].startswith("Timed out")
