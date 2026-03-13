from __future__ import annotations

import queue
import time
from pathlib import Path

import pytest
from src.core.acquisition.startup_preflight import StartupPreflightIssue, StartupPreflightResult
from src.core.services.supervisor import (
    ACQ_RESTART_DELAY_SCHEDULE,
    ACQ_STARTUP_HEARTBEAT_GRACE_S,
    RestartBudget,
    SupervisorRuntime,
)


def test_restart_budget_allows_until_limit() -> None:
    budget = RestartBudget.create(max_attempts=3, window_s=10.0)
    now = 100.0
    assert budget.can_attempt(now)
    budget.record(now)
    assert budget.can_attempt(now + 1.0)
    budget.record(now + 1.0)
    assert budget.can_attempt(now + 2.0)
    budget.record(now + 2.0)
    assert not budget.can_attempt(now + 3.0)


def test_restart_budget_prunes_old_attempts() -> None:
    budget = RestartBudget.create(max_attempts=2, window_s=5.0)
    budget.record(10.0)
    budget.record(11.0)
    assert not budget.can_attempt(12.0)
    # First two attempts are outside window now.
    assert budget.can_attempt(16.5)


class _FakeEvent:
    def __init__(self) -> None:
        self._set = False

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True


class _FakeProcess:
    _next_pid = 5000

    def __init__(self, **_: object) -> None:
        self._alive = False
        self.exitcode = 0
        self.pid = _FakeProcess._next_pid
        _FakeProcess._next_pid += 1

    def start(self) -> None:
        self._alive = True

    def is_alive(self) -> bool:
        return self._alive

    def join(self, timeout: float | None = None) -> None:
        _ = timeout
        self._alive = False

    def terminate(self) -> None:
        self._alive = False


class _FailingStartProcess(_FakeProcess):
    def start(self) -> None:
        raise RuntimeError("start boom")


class _FakePopen:
    _next_pid = 9000

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        self.pid = _FakePopen._next_pid
        _FakePopen._next_pid += 1
        self.returncode = None

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        _ = timeout
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.returncode = -9


class _FakeNotificationManager:
    def __init__(self) -> None:
        self.submissions: list[dict[str, str]] = []
        self.closed = False

    def submit(self, *, event: str, subject: str, body: str, dedupe_key: str) -> bool:
        self.submissions.append(
            {
                "event": event,
                "subject": subject,
                "body": body,
                "dedupe_key": dedupe_key,
            }
        )
        return True

    def close(self) -> None:
        self.closed = True


@pytest.fixture()
def supervisor_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[SupervisorRuntime, Path]:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "devices: []\n"
        "signals: []\n"
        "csv_sink:\n"
        "  enabled: false\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "src.core.services.supervisor.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Event", _FakeEvent)
    monkeypatch.setattr(
        "src.core.services.supervisor.mp.Queue",
        lambda maxsize=0: queue.Queue(maxsize=maxsize),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Process", _FakeProcess)

    runtime = SupervisorRuntime()
    return runtime, config_path


def test_start_run_without_ui_lease_marks_detached(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None, "track_ui_lease": False},
    )
    assert response["ok"] is True
    status = response["status"]
    assert status["ui_lease_enabled"] is False
    assert status["ui_state"] == "detached"
    runtime.handle_command("stop_run", {"reason": "test_teardown"})


def test_start_run_with_ui_lease_marks_connected(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": 1234},
    )
    assert response["ok"] is True
    status = response["status"]
    assert status["ui_lease_enabled"] is True
    assert status["ui_state"] == "connected"
    runtime.handle_command("stop_run", {"reason": "test_teardown"})


def test_status_snapshot_exposes_managed_services_registry(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": 1234},
    )
    assert response["ok"] is True

    status = response["status"]
    services = status.get("services")
    assert isinstance(services, list) and services

    by_kind = {str(item.get("identity", {}).get("kind")): item for item in services}
    assert by_kind["supervisor"]["state"] == "running"
    assert by_kind["acquisition"]["state"] == "running"
    assert by_kind["recorder"]["state"] == "disabled"

    runtime.handle_command("stop_run", {"reason": "test_teardown"})


def test_start_run_writes_metrics_into_configured_output_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    out_dir = tmp_path / "data_sharp"
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"devices: []\n"
        f"signals: []\n"
        f"stream:\n  enabled: true\n"
        f"csv_sink:\n"
        f"  directory: {out_dir.as_posix()}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Event", _FakeEvent)
    monkeypatch.setattr(
        "src.core.services.supervisor.mp.Queue",
        lambda maxsize=0: queue.Queue(maxsize=maxsize),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Process", _FakeProcess)
    monkeypatch.setattr(
        SupervisorRuntime,
        "_wait_for_recorder_ready_locked",
        lambda self, timeout_s: (
            setattr(self, "_recorder_state", "running"),
            setattr(self, "_recorder_output_path", str(out_dir / "labdaq.csv")),
        ),
    )

    runtime = SupervisorRuntime()
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True
    status = response["status"]
    assert status["metrics_csv_path"] is not None
    assert status["events_jsonl_path"] is not None
    assert Path(status["metrics_csv_path"]).parent == out_dir / "metrics"
    assert Path(status["events_jsonl_path"]).parent == out_dir / "metrics"
    runtime.handle_command("stop_run", {"reason": "test_teardown"})


def test_restart_when_acquisition_process_exits(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True
    first_pid = response["status"]["acq_pid"]
    assert first_pid is not None

    proc = runtime._acq_process  # type: ignore[attr-defined]
    assert proc is not None
    proc._alive = False  # type: ignore[attr-defined]
    proc.exitcode = 33

    now_s = time.time()
    with runtime._lock:  # type: ignore[attr-defined]
        runtime._monitor_acquisition_locked(now_s=now_s)
        assert runtime._acq_state == "restarting"  # type: ignore[attr-defined]
        assert runtime._run_context is not None  # type: ignore[attr-defined]
        assert runtime._run_context.restart_attempt == 0  # type: ignore[attr-defined]
        runtime._monitor_acquisition_locked(
            now_s=now_s + float(ACQ_RESTART_DELAY_SCHEDULE[0]) + 0.1
        )

    assert runtime._acq_state == "running"  # type: ignore[attr-defined]
    assert runtime._run_context is not None  # type: ignore[attr-defined]
    assert runtime._run_context.restart_attempt == 1  # type: ignore[attr-defined]
    assert runtime._acq_process is not None  # type: ignore[attr-defined]
    assert runtime._acq_process.pid != first_pid  # type: ignore[attr-defined]
    runtime.handle_command("stop_run", {"reason": "test_teardown"})


def test_restart_on_watchdog_heartbeat_timeout(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True

    now_s = time.time()
    with runtime._lock:  # type: ignore[attr-defined]
        runtime._acq_watchdog_armed = True  # type: ignore[attr-defined]
        runtime._acq_last_heartbeat_s = now_s - 20.0  # type: ignore[attr-defined]
        runtime._acq_last_progress_s = now_s  # type: ignore[attr-defined]
        runtime._monitor_acquisition_locked(now_s=now_s)
        assert runtime._acq_state == "restarting"  # type: ignore[attr-defined]
        assert runtime._run_context is not None  # type: ignore[attr-defined]
        assert runtime._run_context.restart_attempt == 0  # type: ignore[attr-defined]
        runtime._monitor_acquisition_locked(
            now_s=now_s + float(ACQ_RESTART_DELAY_SCHEDULE[0]) + 0.1
        )

    assert runtime._run_context is not None  # type: ignore[attr-defined]
    assert runtime._run_context.restart_attempt == 1  # type: ignore[attr-defined]
    assert runtime._acq_state == "running"  # type: ignore[attr-defined]
    runtime.handle_command("stop_run", {"reason": "test_teardown"})


def test_start_run_failure_rolls_back_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "devices: []\n"
        "signals: []\n"
        "csv_sink:\n"
        "  enabled: false\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Event", _FakeEvent)
    monkeypatch.setattr(
        "src.core.services.supervisor.mp.Queue",
        lambda maxsize=0: queue.Queue(maxsize=maxsize),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Process", _FailingStartProcess)

    runtime = SupervisorRuntime()
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is False
    status = runtime.status_snapshot()
    assert status["acq_state"] == "idle"
    assert status["acq_alive"] is False
    assert status["run_id"] is None
    assert status["metrics_csv_path"] is None


def test_start_run_preflight_failure_returns_structured_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "devices: []\n"
        "signals: []\n"
        "csv_sink:\n"
        "  enabled: false\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.fail_result(
            [
                StartupPreflightIssue(
                    stage="read",
                    code="device_read_empty",
                    device_id="devA",
                    message="Device produced no data during startup preflight read.",
                )
            ]
        ),
    )
    runtime = SupervisorRuntime()
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is False
    assert response["error"] == "preflight_failed"
    assert response["preflight"]["passed"] is False
    issues = response["preflight"]["issues"]
    assert isinstance(issues, list) and issues
    assert issues[0]["code"] == "device_read_empty"
    status = runtime.status_snapshot()
    assert status["acq_state"] == "idle"
    assert status["acq_alive"] is False


def test_restart_budgets_reset_for_each_new_run(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    first = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": 1234},
    )
    assert first["ok"] is True

    with runtime._lock:  # type: ignore[attr-defined]
        runtime._acq_restart_budget.record(time.time())  # type: ignore[attr-defined]
        runtime._ui_restart_budget.record(time.time())  # type: ignore[attr-defined]
    runtime.handle_command("stop_run", {"reason": "test_restart_budget_reset"})

    second = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": 1234},
    )
    assert second["ok"] is True
    status = second["status"]
    assert status["acq_restart_attempts_window"] == 0
    assert status["ui_restart_attempts_window"] == 0
    runtime.handle_command("stop_run", {"reason": "test_teardown"})


def test_restart_budget_exhaustion_terminates_acquisition_process(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True

    with runtime._lock:  # type: ignore[attr-defined]
        runtime._acq_restart_budget = RestartBudget.create(0, 600.0)  # type: ignore[attr-defined]
        runtime._acq_watchdog_armed = True  # type: ignore[attr-defined]
        runtime._acq_last_heartbeat_s = time.time() - 99.0  # type: ignore[attr-defined]
        runtime._acq_last_progress_s = time.time()  # type: ignore[attr-defined]
        runtime._monitor_acquisition_locked(now_s=time.time())

    status = runtime.status_snapshot()
    assert status["acq_state"] == "failed"
    assert status["acq_alive"] is False
    assert status["acq_failure_reason"] is not None
    assert "restart_budget_exhausted" in status["acq_failure_reason"]


def test_watchdog_does_not_restart_during_startup_grace(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True
    first_pid = response["status"]["acq_pid"]
    assert first_pid is not None

    with runtime._lock:  # type: ignore[attr-defined]
        now_s = time.time()
        runtime._acq_watchdog_armed = False  # type: ignore[attr-defined]
        runtime._acq_launch_started_s = now_s - (ACQ_STARTUP_HEARTBEAT_GRACE_S - 1.0)  # type: ignore[attr-defined]
        runtime._monitor_acquisition_locked(now_s=now_s)

    status = runtime.status_snapshot()
    assert status["acq_state"] == "running"
    assert status["acq_pid"] == first_pid
    assert status["restart_attempt"] == 0
    runtime.handle_command("stop_run", {"reason": "test_teardown"})


def test_watchdog_restarts_after_startup_grace_expires(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True
    first_pid = response["status"]["acq_pid"]
    assert first_pid is not None

    with runtime._lock:  # type: ignore[attr-defined]
        now_s = time.time()
        runtime._acq_watchdog_armed = False  # type: ignore[attr-defined]
        runtime._acq_launch_started_s = now_s - (ACQ_STARTUP_HEARTBEAT_GRACE_S + 1.0)  # type: ignore[attr-defined]
        runtime._monitor_acquisition_locked(now_s=now_s)
        assert runtime._acq_state == "restarting"  # type: ignore[attr-defined]
        runtime._monitor_acquisition_locked(
            now_s=now_s + float(ACQ_RESTART_DELAY_SCHEDULE[0]) + 0.1
        )

    status = runtime.status_snapshot()
    assert status["acq_state"] == "running"
    assert status["acq_pid"] != first_pid
    assert status["restart_attempt"] == 1
    assert status["acq_failure_reason"] == "watchdog:startup_heartbeat_timeout"
    runtime.handle_command("stop_run", {"reason": "test_teardown"})


def test_start_run_launches_recorder_and_grouped_live_plot_services(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "devices: []\n"
        "signals: []\n"
        "stream:\n"
        "  enabled: true\n"
        "csv_sink:\n"
        "  enabled: true\n"
        f"  directory: {tmp_path.as_posix()}\n"
        "ui:\n"
        "  enabled: true\n"
        "  groups:\n"
        "    - id: group_a\n"
        "      name: Group A\n"
        "      plots: []\n"
        "    - id: group_b\n"
        "      name: Group B\n"
        "      plots: []\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Event", _FakeEvent)
    monkeypatch.setattr(
        "src.core.services.supervisor.mp.Queue",
        lambda maxsize=0: queue.Queue(maxsize=maxsize),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Process", _FakeProcess)
    monkeypatch.setattr("src.core.services.supervisor.subprocess.Popen", _FakePopen)
    monkeypatch.setattr(
        SupervisorRuntime,
        "_wait_for_recorder_ready_locked",
        lambda self, timeout_s: (
            setattr(self, "_recorder_state", "running"),
            setattr(self, "_recorder_output_path", str(tmp_path / "labdaq.csv")),
        ),
    )

    runtime = SupervisorRuntime()
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )

    assert response["ok"] is True
    status = response["status"]
    assert status["recorder_state"] == "running"
    assert status["recorder_pid"] is not None
    assert len(status["live_plot_services"]) == 2
    assert {item["group_id"] for item in status["live_plot_services"]} == {"group_a", "group_b"}

    runtime.handle_command("stop_run", {"reason": "test_teardown"})
    stopped = runtime.status_snapshot()
    assert stopped["recorder_state"] == "disabled"
    assert stopped["live_plot_services"] == []


def test_acquisition_halted_notification_emitted_on_restart_budget_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "devices: []\n"
        "signals: []\n"
        "csv_sink:\n"
        "  enabled: false\n"
        "notifications:\n"
        "  enabled: true\n"
        "  recipients: [expert@cern.ch]\n"
        "  smtp:\n"
        "    host: smtp-relay.cern.ch\n"
        "    from_addr: labdaq-bench@cern.ch\n",
        encoding="utf-8",
    )
    fake_notifications = _FakeNotificationManager()

    monkeypatch.setattr(
        "src.core.services.supervisor.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Event", _FakeEvent)
    monkeypatch.setattr(
        "src.core.services.supervisor.mp.Queue",
        lambda maxsize=0: queue.Queue(maxsize=maxsize),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Process", _FakeProcess)
    monkeypatch.setattr(
        "src.core.services.supervisor.build_notification_manager",
        lambda _config, **_kwargs: fake_notifications,
    )

    runtime = SupervisorRuntime()
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True

    with runtime._lock:  # type: ignore[attr-defined]
        runtime._acq_restart_budget = RestartBudget.create(0, 600.0)  # type: ignore[attr-defined]
        runtime._attempt_acq_restart_locked(reason="watchdog:heartbeat_timeout", now_s=time.time())

    assert fake_notifications.submissions
    assert fake_notifications.submissions[0]["event"] == "acquisition_halted"
    assert "terminal failed state" in fake_notifications.submissions[0]["body"]
    runtime.handle_command("stop_run", {"reason": "test_teardown"})
    assert fake_notifications.closed is True


def test_device_unavailable_notification_emitted_on_transition(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "devices: []\n"
        "signals: []\n"
        "csv_sink:\n"
        "  enabled: false\n"
        "notifications:\n"
        "  enabled: true\n"
        "  recipients: [expert@cern.ch]\n"
        "  smtp:\n"
        "    host: smtp-relay.cern.ch\n"
        "    from_addr: labdaq-bench@cern.ch\n",
        encoding="utf-8",
    )
    fake_notifications = _FakeNotificationManager()

    monkeypatch.setattr(
        "src.core.services.supervisor.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Event", _FakeEvent)
    monkeypatch.setattr(
        "src.core.services.supervisor.mp.Queue",
        lambda maxsize=0: queue.Queue(maxsize=maxsize),
    )
    monkeypatch.setattr("src.core.services.supervisor.mp.Process", _FakeProcess)
    monkeypatch.setattr(
        "src.core.services.supervisor.build_notification_manager",
        lambda _config, **_kwargs: fake_notifications,
    )

    runtime = SupervisorRuntime()
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True

    with runtime._lock:  # type: ignore[attr-defined]
        runtime._log_device_health_transitions(  # type: ignore[attr-defined]
            {
                "daq6510": {
                    "state": "unavailable",
                    "last_error_kind": "unavailable",
                    "last_restart_reason": "restart_budget_exhausted:progress_timeout",
                    "consecutive_errors": 5,
                    "restart_attempt": 3,
                }
            }
        )

    assert fake_notifications.submissions
    assert fake_notifications.submissions[0]["event"] == "device_unable_to_restart"
    assert "daq6510" in fake_notifications.submissions[0]["subject"]
    runtime.handle_command("stop_run", {"reason": "test_teardown"})
