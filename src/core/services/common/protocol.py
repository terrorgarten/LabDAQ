from __future__ import annotations

import json
import sys
import time
from typing import Any

from src.core.services.common.process_launch import spawn_detached_command

CONTROL_HOST = "127.0.0.1"
CONTROL_PORT = 5555
CONTROL_ENDPOINT = f"tcp://{CONTROL_HOST}:{CONTROL_PORT}"
PROTOCOL_VERSION = 1
DEFAULT_TIMEOUT_S = 3.0
COMMAND_PING = "ping"
COMMAND_STATUS = "status"
COMMAND_START_RUN = "start_run"
COMMAND_STOP_RUN = "stop_run"
COMMAND_UI_LEASE = "ui_lease"
COMMAND_RESTART_UI = "restart_ui"
COMMAND_SHUTDOWN_SUPERVISOR = "shutdown_supervisor"
COMMAND_START_PSU = "start_psu"
COMMAND_STOP_PSU = "stop_psu"
COMMAND_PSU_CONTROL = "psu_control"
COMMAND_TEST_PSU_CONNECTION = "test_psu_connection"


class SupervisorClientError(RuntimeError):
    pass


def build_labdaq_command(subcommand: str) -> list[str]:
    """Build a launch command that works in both source and frozen EXE modes."""
    if getattr(sys, "frozen", False):
        return [sys.executable, subcommand]
    return [sys.executable, "-m", "src.cli", subcommand]


def send_supervisor_command(
    command: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    endpoint: str = CONTROL_ENDPOINT,
) -> dict[str, Any]:
    request = {
        "v": PROTOCOL_VERSION,
        "command": command,
        "payload": payload or {},
    }
    data = json.dumps(request, separators=(",", ":")).encode("utf-8")
    try:
        import zmq  # type: ignore
    except Exception as exc:  # pragma: no cover
        raise SupervisorClientError("pyzmq is required for supervisor control") from exc

    context = None
    sock = None
    try:
        context = zmq.Context()
        sock = context.socket(zmq.REQ)
        if hasattr(zmq, "LINGER"):
            sock.setsockopt(zmq.LINGER, 0)
        timeout_ms = int(max(1.0, float(timeout_s) * 1000.0))
        if hasattr(zmq, "RCVTIMEO"):
            sock.setsockopt(zmq.RCVTIMEO, timeout_ms)
        if hasattr(zmq, "SNDTIMEO"):
            sock.setsockopt(zmq.SNDTIMEO, timeout_ms)
        sock.connect(str(endpoint))
        sock.send(data)
        response_raw = sock.recv().decode("utf-8", errors="replace")
    except Exception as exc:
        raise SupervisorClientError(f"Failed to reach supervisor at {endpoint}: {exc}") from exc
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        if context is not None:
            try:
                context.term()
            except Exception:
                pass

    try:
        response = json.loads(response_raw)
    except json.JSONDecodeError as exc:
        raise SupervisorClientError(f"Invalid supervisor response: {response_raw!r}") from exc
    if not isinstance(response, dict):
        raise SupervisorClientError("Supervisor response is not an object")
    return response


def supervisor_is_running(timeout_s: float = 0.8) -> bool:
    try:
        response = send_supervisor_command(COMMAND_PING, timeout_s=timeout_s)
    except SupervisorClientError:
        return False
    return bool(response.get("ok"))


def ensure_supervisor_running(startup_timeout_s: float | None = None) -> None:
    if startup_timeout_s is None:
        startup_timeout_s = 20.0 if getattr(sys, "frozen", False) else 15.0
    if supervisor_is_running():
        return

    cmd = build_labdaq_command("supervisor")
    spawn_detached_command(cmd)

    deadline = time.time() + max(0.5, float(startup_timeout_s))
    while time.time() < deadline:
        if supervisor_is_running(timeout_s=0.6):
            return
        time.sleep(0.2)
    if supervisor_is_running(timeout_s=1.0):
        return
    raise SupervisorClientError("Supervisor did not start within timeout")
