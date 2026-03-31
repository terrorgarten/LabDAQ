from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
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


def current_instance_root() -> str:
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve().parent)
    return str(Path(__file__).resolve().parents[4])


def current_runtime_metadata() -> dict[str, Any]:
    return {
        "instance_root": current_instance_root(),
        "executable": str(Path(sys.executable).resolve()),
        "frozen": bool(getattr(sys, "frozen", False)),
    }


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


def _probe_supervisor(timeout_s: float) -> dict[str, Any] | None:
    try:
        response = send_supervisor_command(COMMAND_PING, timeout_s=timeout_s)
    except SupervisorClientError:
        return None
    return response if response.get("ok") else None


def _normalize_instance_root(path: str | None) -> str:
    if not path:
        return ""
    try:
        resolved = Path(str(path)).expanduser().resolve()
    except Exception:
        resolved = Path(str(path)).expanduser()
    return os.path.normcase(str(resolved))


def _runtime_status_payload(response: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(response, dict):
        return {}
    status = response.get("status")
    if not isinstance(status, dict):
        return {}
    runtime = status.get("runtime")
    return runtime if isinstance(runtime, dict) else {}


def _supervisor_pid(response: dict[str, Any] | None) -> int | None:
    if not isinstance(response, dict):
        return None
    status = response.get("status")
    if not isinstance(status, dict):
        return None
    services = status.get("services")
    if not isinstance(services, list):
        return None
    for service in services:
        if not isinstance(service, dict):
            continue
        identity = service.get("identity")
        if not isinstance(identity, dict):
            continue
        if str(identity.get("kind") or "").strip().lower() != "supervisor":
            continue
        pid = service.get("pid")
        if isinstance(pid, int):
            return pid
    return None


def _infer_supervisor_root_from_pid(pid: int | None) -> str:
    if pid is None:
        return ""
    try:
        import psutil  # type: ignore
    except Exception:
        return ""
    try:
        process = psutil.Process(pid)
        cwd = process.cwd()
    except Exception:
        cwd = ""
    try:
        exe_path = process.exe()
    except Exception:
        exe_path = ""
    try:
        cmdline = [str(part) for part in process.cmdline()]
    except Exception:
        cmdline = []

    exe_name = Path(exe_path).name.lower() if exe_path else ""
    if exe_path and exe_name not in {"python", "python.exe", "pythonw.exe"}:
        return str(Path(exe_path).resolve().parent)
    if any(part == "src.cli" for part in cmdline) and cwd:
        return str(Path(cwd).resolve())
    if cwd:
        return str(Path(cwd).resolve())
    if exe_path:
        return str(Path(exe_path).resolve().parent)
    return ""


def supervisor_instance_root(response: dict[str, Any] | None) -> str:
    runtime = _runtime_status_payload(response)
    instance_root = str(runtime.get("instance_root") or "").strip()
    if instance_root:
        return instance_root
    return _infer_supervisor_root_from_pid(_supervisor_pid(response))


def _status_run_active(response: dict[str, Any] | None) -> bool:
    if not isinstance(response, dict):
        return False
    status = response.get("status")
    if not isinstance(status, dict):
        return False
    run_payload = status.get("run")
    if not isinstance(run_payload, dict):
        return False
    return bool(run_payload.get("active"))


def supervisor_is_running(timeout_s: float = 0.8) -> bool:
    return _probe_supervisor(timeout_s) is not None


def ensure_supervisor_running(startup_timeout_s: float | None = None) -> None:
    if startup_timeout_s is None:
        startup_timeout_s = 20.0 if getattr(sys, "frozen", False) else 15.0
    local_root = _normalize_instance_root(current_instance_root())
    existing = _probe_supervisor(timeout_s=0.8)
    if existing is not None:
        remote_root = _normalize_instance_root(supervisor_instance_root(existing))
        if not remote_root or remote_root == local_root:
            return
        remote_display = supervisor_instance_root(existing) or "<unknown>"
        if _status_run_active(existing):
            raise SupervisorClientError(
                f"Another LabDAQ instance is active at {remote_display}. "
                "Close that UI or stop its run before starting this instance."
            )
        try:
            send_supervisor_command(COMMAND_SHUTDOWN_SUPERVISOR, timeout_s=2.0)
        except SupervisorClientError:
            pass
        shutdown_deadline = time.time() + 6.0
        while time.time() < shutdown_deadline:
            probe = _probe_supervisor(timeout_s=0.5)
            if probe is None:
                break
            probe_root = _normalize_instance_root(supervisor_instance_root(probe))
            if probe_root == local_root:
                return
            time.sleep(0.2)
        else:
            raise SupervisorClientError(
                f"LabDAQ supervisor at {remote_display} did not shut down cleanly. Retry after closing it."
            )

    cmd = build_labdaq_command("supervisor")
    spawn_detached_command(cmd)

    deadline = time.time() + max(0.5, float(startup_timeout_s))
    while time.time() < deadline:
        probe = _probe_supervisor(timeout_s=0.6)
        if probe is not None:
            remote_root = _normalize_instance_root(supervisor_instance_root(probe))
            if not remote_root or remote_root == local_root:
                return
        time.sleep(0.2)
    probe = _probe_supervisor(timeout_s=1.0)
    if probe is not None:
        remote_root = supervisor_instance_root(probe) or "<unknown>"
        raise SupervisorClientError(
            f"Supervisor port is still owned by another LabDAQ instance at {remote_root}."
        )
    raise SupervisorClientError("Supervisor did not start within timeout")
