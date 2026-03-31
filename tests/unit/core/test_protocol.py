from __future__ import annotations

from typing import Any

import pytest

from src.core.services.common import protocol


def _ping_response(*, root: str | None, active: bool, pid: int = 4321) -> dict[str, Any]:
    runtime = {"instance_root": root} if root is not None else {}
    return {
        "ok": True,
        "status": {
            "runtime": runtime,
            "run": {"active": active},
            "services": [
                {
                    "identity": {"kind": "supervisor"},
                    "pid": pid,
                }
            ],
        },
    }


def test_ensure_supervisor_running_reuses_matching_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, Any] | None, float]] = []

    def fake_send(command: str, *, payload: dict[str, Any] | None = None, timeout_s: float = 0.0, endpoint: str = "") -> dict[str, Any]:
        _ = endpoint
        calls.append((command, payload, timeout_s))
        assert command == protocol.COMMAND_PING
        return _ping_response(root="C:/LabDAQ/new", active=False)

    spawned: list[list[str]] = []
    monkeypatch.setattr(protocol, "current_instance_root", lambda: "C:/LabDAQ/new")
    monkeypatch.setattr(protocol, "send_supervisor_command", fake_send)
    monkeypatch.setattr(protocol, "spawn_detached_command", lambda cmd: spawned.append(list(cmd)))

    protocol.ensure_supervisor_running(startup_timeout_s=0.5)

    assert spawned == []
    assert [command for command, _, _ in calls] == [protocol.COMMAND_PING]


def test_ensure_supervisor_running_replaces_idle_foreign_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ping_responses = iter(
        [
            _ping_response(root="C:/LabDAQ/old", active=False),
            protocol.SupervisorClientError("offline"),
            _ping_response(root="C:/LabDAQ/new", active=False),
        ]
    )
    commands: list[str] = []
    spawned: list[list[str]] = []

    def fake_send(command: str, *, payload: dict[str, Any] | None = None, timeout_s: float = 0.0, endpoint: str = "") -> dict[str, Any]:
        _ = payload, timeout_s, endpoint
        commands.append(command)
        if command == protocol.COMMAND_PING:
            result = next(ping_responses)
            if isinstance(result, Exception):
                raise result
            return result
        if command == protocol.COMMAND_SHUTDOWN_SUPERVISOR:
            return {"ok": True}
        raise AssertionError(f"unexpected command {command}")

    monkeypatch.setattr(protocol, "current_instance_root", lambda: "C:/LabDAQ/new")
    monkeypatch.setattr(protocol, "send_supervisor_command", fake_send)
    monkeypatch.setattr(protocol, "spawn_detached_command", lambda cmd: spawned.append(list(cmd)))
    monkeypatch.setattr(protocol, "build_labdaq_command", lambda subcommand: ["labdaq.exe", subcommand])

    protocol.ensure_supervisor_running(startup_timeout_s=0.5)

    assert commands == [
        protocol.COMMAND_PING,
        protocol.COMMAND_SHUTDOWN_SUPERVISOR,
        protocol.COMMAND_PING,
        protocol.COMMAND_PING,
    ]
    assert spawned == [["labdaq.exe", "supervisor"]]


def test_ensure_supervisor_running_blocks_on_active_foreign_instance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[list[str]] = []
    monkeypatch.setattr(protocol, "current_instance_root", lambda: "C:/LabDAQ/new")
    monkeypatch.setattr(
        protocol,
        "send_supervisor_command",
        lambda command, **kwargs: _ping_response(root="C:/LabDAQ/old", active=True),
    )
    monkeypatch.setattr(protocol, "spawn_detached_command", lambda cmd: spawned.append(list(cmd)))

    with pytest.raises(protocol.SupervisorClientError, match="Another LabDAQ instance is active"):
        protocol.ensure_supervisor_running(startup_timeout_s=0.5)

    assert spawned == []


def test_supervisor_instance_root_falls_back_to_pid_inference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _ping_response(root=None, active=False, pid=9876)
    monkeypatch.setattr(protocol, "_infer_supervisor_root_from_pid", lambda pid: f"pid:{pid}")

    assert protocol.supervisor_instance_root(response) == "pid:9876"
