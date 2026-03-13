from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from typing import Any

CONTROL_HOST = "127.0.0.1"
CONTROL_PORT = 5555
PROTOCOL_VERSION = 1
DEFAULT_TIMEOUT_S = 3.0
COMMAND_PING = "ping"
COMMAND_STATUS = "status"
COMMAND_START_RUN = "start_run"
COMMAND_STOP_RUN = "stop_run"
COMMAND_UI_LEASE = "ui_lease"
COMMAND_RESTART_UI = "restart_ui"
COMMAND_SHUTDOWN_SUPERVISOR = "shutdown_supervisor"


class SupervisorClientError(RuntimeError):
    pass


def build_labdaq_command(subcommand: str) -> list[str]:
    """Build a launch command that works in both source and frozen EXE modes."""
    if getattr(sys, "frozen", False):
        return [sys.executable, subcommand]
    return [sys.executable, "-m", "src.cli", subcommand]


def _recv_line(sock: socket.socket, timeout_s: float) -> str:
    sock.settimeout(timeout_s)
    chunks: list[bytes] = []
    while True:
        data = sock.recv(4096)
        if not data:
            break
        chunks.append(data)
        if b"\n" in data:
            break
    raw = b"".join(chunks)
    if not raw:
        raise SupervisorClientError("No response from supervisor")
    line = raw.split(b"\n", 1)[0]
    return line.decode("utf-8", errors="replace")


def send_supervisor_command(
    command: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    host: str = CONTROL_HOST,
    port: int = CONTROL_PORT,
) -> dict[str, Any]:
    request = {
        "v": PROTOCOL_VERSION,
        "command": command,
        "payload": payload or {},
    }
    data = (json.dumps(request, separators=(",", ":")) + "\n").encode("utf-8")

    try:
        with socket.create_connection((host, port), timeout=timeout_s) as sock:
            sock.sendall(data)
            response_raw = _recv_line(sock, timeout_s=timeout_s)
    except OSError as exc:
        raise SupervisorClientError(f"Failed to reach supervisor at {host}:{port}: {exc}") from exc

    try:
        response = json.loads(response_raw)
    except json.JSONDecodeError as exc:
        raise SupervisorClientError(f"Invalid supervisor response: {response_raw!r}") from exc
    if not isinstance(response, dict):
        raise SupervisorClientError("Supervisor response is not an object")
    return response


def supervisor_is_running(timeout_s: float = 0.8) -> bool:
    try:
        response = send_supervisor_command("ping", timeout_s=timeout_s)
    except SupervisorClientError:
        return False
    return bool(response.get("ok"))


def ensure_supervisor_running(startup_timeout_s: float | None = None) -> None:
    if startup_timeout_s is None:
        startup_timeout_s = 20.0 if getattr(sys, "frozen", False) else 15.0
    if supervisor_is_running():
        return

    cmd = build_labdaq_command("supervisor")
    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        creationflags = 0
        creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        creationflags |= getattr(subprocess, "DETACHED_PROCESS", 0)
        creationflags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kwargs["creationflags"] = creationflags
    subprocess.Popen(cmd, **kwargs)

    deadline = time.time() + max(0.5, float(startup_timeout_s))
    while time.time() < deadline:
        if supervisor_is_running(timeout_s=0.6):
            return
        time.sleep(0.2)
    if supervisor_is_running(timeout_s=1.0):
        return
    raise SupervisorClientError("Supervisor did not start within timeout")
