from __future__ import annotations

import socket
import time
from pathlib import Path

import pytest
from src.core.services.acquisition.runtime import (
    StartupPreflightIssue,
    StartupPreflightResult,
)
from src.core.services.common.contracts import (
    ServiceEvent,
    ServiceHeartbeat,
    ServiceIdentity,
    ServiceKind,
    ServiceState,
)
from src.core.services.common.status_publisher import publish_watchdog_heartbeat_once
from src.core.services.common.status_snapshot import (
    first_service_payload,
    run_context,
    service_payloads_by_kind,
    service_ready,
    service_reason,
    service_state,
)
from src.core.services.supervisor.service import (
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
        run_context_fields = process_kwargs.get("run_context_fields")
        run_id = None
        session_id = None
        restart_attempt = None
        if isinstance(run_context_fields, dict):
            run_id = run_context_fields.get("run_id")
            session_id = run_context_fields.get("session_id")
            restart_attempt = run_context_fields.get("restart_attempt")
        process_name = str(self._kwargs.get("name") or "")
        identity = ServiceIdentity(
            kind=ServiceKind.ACQUISITION,
            instance_id="acquisition-main",
            display_name="Acquisition",
        )
        status: dict[str, object] = {"config_path": str(process_kwargs.get("config_path") or "")}
        metrics: dict[str, object] = {"progress_counter": 1}
        if process_name == "labdaq-recorder-service":
            identity = ServiceIdentity(
                kind=ServiceKind.RECORDER,
                instance_id="recorder-main",
                display_name="Recorder",
            )
            metrics = {"writer": {"rows_written": 0}}
        elif process_name.startswith("labdaq-live-plot-"):
            group_id = str(process_name.removeprefix("labdaq-live-plot-") or "default")
            identity = ServiceIdentity(
                kind=ServiceKind.LIVE_PLOT,
                instance_id="live-plot",
                display_name="Live Plot",
                group_id=group_id,
            )
            status["group_id"] = group_id
            metrics = {"signal_topic_count": 0}
        for _ in range(3):
            publish_watchdog_heartbeat_once(
                str(watchdog_endpoint),
                ServiceHeartbeat(
                    identity=identity,
                    state=ServiceState.RUNNING,
                    timestamp_s=time.time(),
                    uptime_s=0.1,
                    run_id=str(run_id) if run_id else None,
                    session_id=str(session_id) if session_id else None,
                    restart_attempt=int(restart_attempt) if restart_attempt is not None else None,
                    pid=self.pid,
                    ready=True,
                    status=status,
                    metrics=metrics,
                ),
            )
            time.sleep(0.01)


class _FailingStartProcess(_FakeProcess):
    def start(self) -> None:
        raise RuntimeError("start boom")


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


def _reserve_tcp_endpoint() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
    return f"tcp://{host}:{port}"


def _make_runtime() -> SupervisorRuntime:
    return SupervisorRuntime(
        control_endpoint=_reserve_tcp_endpoint(),
        observability_endpoint=_reserve_tcp_endpoint(),
        observability_ingest_endpoint=_reserve_tcp_endpoint(),
        watchdog_endpoint=_reserve_tcp_endpoint(),
    )


def _mark_acquisition_ready(self: SupervisorRuntime, timeout_s: float) -> None:
    _ = timeout_s
    process = self._acq_process  # type: ignore[attr-defined]
    now_s = time.time()
    self._acq_state = ServiceState.RUNNING.value  # type: ignore[attr-defined]
    self._acq_watchdog_armed = True  # type: ignore[attr-defined]
    self._acq_launch_started_s = None  # type: ignore[attr-defined]
    self._acq_last_heartbeat_s = now_s  # type: ignore[attr-defined]
    self._acq_last_progress_s = now_s  # type: ignore[attr-defined]
    self._acq_last_progress_value = 1  # type: ignore[attr-defined]
    self._acq_last_heartbeat = {  # type: ignore[attr-defined]
        "timestamp_s": now_s,
        "uptime_s": 0.1,
        "ready": True,
        "heartbeat_drop_count": 0,
        "progress_counter": 1,
        "identity": {
            "kind": ServiceKind.ACQUISITION.value,
            "instance_id": "acquisition-main",
            "display_name": "Acquisition",
        },
        "state": ServiceState.RUNNING.value,
        "status": {"config_path": str(self._config_path or "")},  # type: ignore[attr-defined]
        "metrics": {"progress_counter": 1},
        "reason": None,
        "pid": getattr(process, "pid", None),
    }


@pytest.fixture(autouse=True)
def patch_acquisition_ready_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        SupervisorRuntime,
        "_wait_for_acquisition_ready_locked",
        _mark_acquisition_ready,
    )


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
        "src.core.services.supervisor.service.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.service.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Event", _FakeEvent)
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Process", _FakeProcess)

    runtime = _make_runtime()
    runtime.start()
    try:
        yield runtime, config_path
    finally:
        runtime.shutdown()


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
    assert status["ui"]["lease_enabled"] is False
    assert status["ui"]["state"] == "detached"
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
    assert status["ui"]["lease_enabled"] is True
    assert status["ui"]["state"] == "connected"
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
        "src.core.services.supervisor.service.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.service.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Event", _FakeEvent)
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Process", _FakeProcess)
    monkeypatch.setattr(
        SupervisorRuntime,
        "_wait_for_recorder_ready_locked",
        lambda self, timeout_s: (
            setattr(self, "_recorder_state", "running"),
            setattr(self, "_recorder_output_path", str(out_dir / "labdaq.csv")),
        ),
    )

    runtime = _make_runtime()
    try:
        response = runtime.handle_command(
            "start_run",
            {"config_path": str(config_path), "ui_pid": None},
        )
        assert response["ok"] is True
        status = response["status"]
        assert status["observability"]["metrics_csv_path"] is not None
        assert status["observability"]["events_jsonl_path"] is not None
        assert Path(status["observability"]["metrics_csv_path"]).parent == out_dir / "metrics"
        assert Path(status["observability"]["events_jsonl_path"]).parent == out_dir / "metrics"
        runtime.handle_command("stop_run", {"reason": "test_teardown"})
    finally:
        runtime.shutdown()


def test_restart_when_acquisition_process_exits(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True
    first_pid = first_service_payload(response["status"], "acquisition")["pid"]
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
        _mark_acquisition_ready(runtime, 0.0)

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
        _mark_acquisition_ready(runtime, 0.0)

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
        "src.core.services.supervisor.service.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.service.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Event", _FakeEvent)
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Process", _FailingStartProcess)

    runtime = _make_runtime()
    try:
        response = runtime.handle_command(
            "start_run",
            {"config_path": str(config_path), "ui_pid": None},
        )
        assert response["ok"] is False
        status = runtime.status_snapshot()
        assert service_state(status, "acquisition") == "idle"
        assert service_ready(status, "acquisition") is False
        assert run_context(status)["run_id"] is None
        assert status["observability"]["metrics_csv_path"] is None
    finally:
        runtime.shutdown()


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
        "src.core.services.supervisor.service.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.service.run_startup_preflight",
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
    runtime = _make_runtime()
    try:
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
        assert service_state(status, "acquisition") == "idle"
        assert service_ready(status, "acquisition") is False
    finally:
        runtime.shutdown()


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
    assert status["legacy"]["acq_restart_attempts_window"] == 0
    assert status["legacy"]["ui_restart_attempts_window"] == 0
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
    assert service_state(status, "acquisition") == "failed"
    assert service_ready(status, "acquisition") is False
    assert service_reason(status, "acquisition") is not None
    assert "restart_budget_exhausted" in str(service_reason(status, "acquisition"))


def test_watchdog_does_not_restart_during_startup_grace(
    supervisor_runtime: tuple[SupervisorRuntime, Path],
) -> None:
    runtime, config_path = supervisor_runtime
    response = runtime.handle_command(
        "start_run",
        {"config_path": str(config_path), "ui_pid": None},
    )
    assert response["ok"] is True
    first_pid = first_service_payload(response["status"], "acquisition")["pid"]
    assert first_pid is not None

    with runtime._lock:  # type: ignore[attr-defined]
        now_s = time.time()
        runtime._acq_watchdog_armed = False  # type: ignore[attr-defined]
        runtime._acq_launch_started_s = now_s - (ACQ_STARTUP_HEARTBEAT_GRACE_S - 1.0)  # type: ignore[attr-defined]
        runtime._monitor_acquisition_locked(now_s=now_s)

    status = runtime.status_snapshot()
    assert service_state(status, "acquisition") == "running"
    assert first_service_payload(status, "acquisition")["pid"] == first_pid
    assert run_context(status)["restart_attempt"] == 0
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
    first_pid = first_service_payload(response["status"], "acquisition")["pid"]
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
        _mark_acquisition_ready(runtime, 0.0)

    status = runtime.status_snapshot()
    assert service_state(status, "acquisition") == "running"
    assert first_service_payload(status, "acquisition")["pid"] != first_pid
    assert run_context(status)["restart_attempt"] == 1
    assert service_reason(status, "acquisition") == "watchdog:startup_heartbeat_timeout"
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
        "src.core.services.supervisor.service.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.service.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Event", _FakeEvent)
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Process", _FakeProcess)
    monkeypatch.setattr(
        SupervisorRuntime,
        "_wait_for_recorder_ready_locked",
        lambda self, timeout_s: (
            setattr(self, "_recorder_state", "running"),
            setattr(self, "_recorder_output_path", str(tmp_path / "labdaq.csv")),
        ),
    )

    runtime = _make_runtime()
    try:
        response = runtime.handle_command(
            "start_run",
            {"config_path": str(config_path), "ui_pid": None},
        )

        assert response["ok"] is True
        status = response["status"]
        assert service_state(status, "recorder") == "running"
        assert first_service_payload(status, "recorder")["pid"] is not None
        live_plot_payloads = service_payloads_by_kind(status).get("live_plot", [])
        assert len(live_plot_payloads) == 2
        assert {item["identity"]["group_id"] for item in live_plot_payloads} == {"group_a", "group_b"}

        runtime.handle_command("stop_run", {"reason": "test_teardown"})
        stopped = runtime.status_snapshot()
        assert service_state(stopped, "recorder") == "disabled"
        assert service_payloads_by_kind(stopped).get("live_plot", []) == []
    finally:
        runtime.shutdown()


def test_live_plot_heartbeat_updates_supervisor_service_registry() -> None:
    runtime = _make_runtime()
    proc = _FakeProcess()
    proc.start()
    runtime._acq_state = "running"  # type: ignore[attr-defined]
    runtime._live_plot_processes = [  # type: ignore[attr-defined]
        {
            "group_id": "group_a",
            "name": "Group A",
            "process": proc,
            "heartbeat": None,
            "last_heartbeat_s": None,
            "state": "starting",
            "failure_reason": None,
        }
    ]

    with runtime._lock:  # type: ignore[attr-defined]
        runtime._apply_live_plot_heartbeat_locked(
            ServiceHeartbeat(
                identity=ServiceIdentity(
                    kind=ServiceKind.LIVE_PLOT,
                    instance_id="live-plot",
                    display_name="Live Plot",
                    group_id="group_a",
                ),
                state=ServiceState.RUNNING,
                timestamp_s=10.0,
                uptime_s=5.0,
                pid=proc.pid,
                ready=True,
                status={"group_id": "group_a", "signal_ids": ["sig_a"]},
                metrics={"signal_topic_count": 1},
            ),
            now_s=20.0,
        )
        runtime._monitor_live_plot_processes_locked(now_s=20.0)
        services = runtime._build_services_locked(now_s=20.0)

    live_plot = next(
        item for item in services if item.identity.kind is ServiceKind.LIVE_PLOT
    )
    assert live_plot.state is ServiceState.RUNNING
    assert live_plot.ready is True
    assert live_plot.status["group_id"] == "group_a"
    assert live_plot.metrics["signal_topic_count"] == 1


def test_supervisor_publishes_device_health_in_acquisition_service_heartbeat() -> None:
    runtime = _make_runtime()
    runtime._acq_state = "running"  # type: ignore[attr-defined]
    runtime._acq_last_heartbeat = {  # type: ignore[attr-defined]
        "timestamp_s": 10.0,
        "uptime_s": 5.0,
        "bus_published": 12,
        "bus_dropped": 1,
        "bus_subscribers_detail": [{"name": "zmq-publisher"}],
        "publishers": [{"endpoint": "tcp://127.0.0.1:5556"}],
    }
    runtime._acq_last_heartbeat_s = 10.0  # type: ignore[attr-defined]
    runtime._acq_last_progress_s = 11.0  # type: ignore[attr-defined]
    runtime._acq_device_health_summary = {  # type: ignore[attr-defined]
        "devices_total": 2,
        "devices_healthy": 1,
        "devices_degraded": 1,
        "devices_restarting": 0,
        "devices_unavailable": 0,
    }
    runtime._acq_device_health = {  # type: ignore[attr-defined]
        "dev1": {"state": "healthy"},
        "dev2": {"state": "degraded", "restart_attempt": 1},
    }

    with runtime._lock:  # type: ignore[attr-defined]
        services = runtime._build_services_locked(now_s=12.0)

    acquisition = next(
        item for item in services if item.identity.kind is ServiceKind.ACQUISITION
    )
    assert acquisition.status["device_health_summary"]["devices_total"] == 2
    assert acquisition.status["device_health"]["dev2"]["restart_attempt"] == 1
    assert acquisition.metrics["bus_subscribers_detail"][0]["name"] == "zmq-publisher"
    assert acquisition.metrics["publishers"][0]["endpoint"] == "tcp://127.0.0.1:5556"


def test_child_service_events_are_forwarded_to_observability_stream() -> None:
    runtime = _make_runtime()
    published: list[ServiceEvent] = []
    runtime._observability_publisher.publish_event = published.append  # type: ignore[method-assign]

    item = {
        "group_id": "group_a",
        "name": "Group A",
        "process": _FakeProcess(),
        "heartbeat": None,
        "last_heartbeat_s": None,
        "state": "running",
        "failure_reason": None,
    }
    runtime._live_plot_processes = [item]  # type: ignore[attr-defined]
    service_event = ServiceEvent(
        identity=ServiceIdentity(
            kind=ServiceKind.LIVE_PLOT,
            instance_id="live-plot",
            group_id="group_a",
        ),
        event="service_failed",
        timestamp_s=10.0,
        severity="error",
        payload={"error": "boom"},
    )

    with runtime._lock:  # type: ignore[attr-defined]
        runtime._publish_service_event_locked(service_event)
        item["failure_reason"] = "boom"
        item["state"] = "failed"

    assert len(published) == 1
    assert published[0].identity.kind is ServiceKind.LIVE_PLOT
    assert published[0].event == "service_failed"
    assert item["state"] == "failed"
    assert item["failure_reason"] == "boom"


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
        "src.core.services.supervisor.service.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.service.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Event", _FakeEvent)
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Process", _FakeProcess)
    monkeypatch.setattr(
        "src.core.services.supervisor.service.build_notification_manager",
        lambda _config, **_kwargs: fake_notifications,
    )

    runtime = _make_runtime()
    try:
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
    finally:
        runtime.shutdown()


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
        "src.core.services.supervisor.service.check_ni_visa_available", lambda: (True, "ok")
    )
    monkeypatch.setattr(
        "src.core.services.supervisor.service.run_startup_preflight",
        lambda _config_path: StartupPreflightResult.pass_result(),
    )
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Event", _FakeEvent)
    monkeypatch.setattr("src.core.services.supervisor.service.mp.Process", _FakeProcess)
    monkeypatch.setattr(
        "src.core.services.supervisor.service.build_notification_manager",
        lambda _config, **_kwargs: fake_notifications,
    )

    runtime = _make_runtime()
    try:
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
    finally:
        runtime.shutdown()
