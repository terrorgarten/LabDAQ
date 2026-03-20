from __future__ import annotations

import socket

import pytest

import src.core.services.supervisor.service as supervisor_service
from src.core.services.common.status_snapshot import service_reason, service_state
from tests.integration.support import (
    SupervisorIntegrationHarness,
    build_mock_system_config,
    write_config,
)


@pytest.mark.integration
def test_recorder_process_exit_fails_the_run(
    supervisor_harness: SupervisorIntegrationHarness,
) -> None:
    response = supervisor_harness.start_run()
    assert service_state(response["status"], "acquisition") == "running"
    assert service_state(response["status"], "recorder") == "running"

    supervisor_harness.wait_for_recorder_rows(min_rows=5, timeout_s=10.0)

    proc = supervisor_harness.runtime._recorder_process  # type: ignore[attr-defined]
    assert proc is not None
    proc.terminate()
    proc.join(timeout=3.0)

    supervisor_harness.wait_for(
        lambda: (
            service_state(supervisor_harness.runtime.status_snapshot(), "recorder") == "failed"
            and service_state(supervisor_harness.runtime.status_snapshot(), "acquisition") == "failed"
        ),
        timeout_s=10.0,
        interval_s=0.1,
    )

    status = supervisor_harness.status()
    assert service_state(status, "recorder") == "failed"
    assert service_state(status, "acquisition") == "failed"
    assert "recorder_process_exit:" in str(service_reason(status, "recorder"))
    supervisor_harness.wait_for(
        lambda: (
            service_state(supervisor_harness.runtime.status_snapshot(), "recorder") == "failed"
            and service_state(supervisor_harness.runtime.status_snapshot(), "acquisition") == "failed"
        ),
        timeout_s=2.0,
        interval_s=0.1,
    )

    event_names = {event.get("event") for event in supervisor_harness.supervisor_events()}
    assert "recorder_process_exit" in event_names


@pytest.mark.integration
def test_acquisition_restart_budget_exhaustion_reaches_terminal_failure(
    supervisor_harness: SupervisorIntegrationHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(supervisor_service, "ACQ_RESTART_MAX", 1)
    monkeypatch.setattr(
        supervisor_service,
        "ACQ_RESTART_DELAY_SCHEDULE",
        (0.2, 0.2, 0.2),
    )

    response = supervisor_harness.start_run()
    first_acq_pid = int(supervisor_harness.service_payload("acquisition")["pid"])
    assert service_state(response["status"], "acquisition") == "running"

    supervisor_harness.wait_for_recorder_rows(min_rows=5, timeout_s=10.0)

    first_proc = supervisor_harness.runtime._acq_process  # type: ignore[attr-defined]
    assert first_proc is not None
    first_proc.terminate()
    first_proc.join(timeout=3.0)

    supervisor_harness.wait_for(
        lambda: (
            service_state(supervisor_harness.runtime.status_snapshot(), "acquisition") == "running"
            and int(supervisor_harness.service_payload("acquisition")["pid"]) != first_acq_pid
        ),
        timeout_s=10.0,
        interval_s=0.1,
    )

    second_proc = supervisor_harness.runtime._acq_process  # type: ignore[attr-defined]
    assert second_proc is not None
    second_pid = second_proc.pid
    assert second_pid != first_acq_pid
    second_proc.terminate()
    second_proc.join(timeout=3.0)

    supervisor_harness.wait_for(
        lambda: service_state(supervisor_harness.runtime.status_snapshot(), "acquisition") == "failed",
        timeout_s=10.0,
        interval_s=0.1,
    )

    status = supervisor_harness.status()
    assert service_state(status, "acquisition") == "failed"
    assert "restart_budget_exhausted" in str(service_reason(status, "acquisition"))

    event_names = {event.get("event") for event in supervisor_harness.supervisor_events()}
    assert "acquisition_restarted" in event_names
    assert "acquisition_restart_budget_exhausted" in event_names


@pytest.mark.integration
def test_start_run_rolls_back_cleanly_on_stream_endpoint_conflict(
    supervisor_harness: SupervisorIntegrationHarness,
) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        host, port = blocker.getsockname()
        config = build_mock_system_config(
            output_dir=supervisor_harness.output_dir,
            stream_endpoint=f"tcp://{host}:{port}",
        )
        write_config(supervisor_harness.config_path, config)

        response = supervisor_harness.runtime.handle_command(
            "start_run",
            {
                "config_path": str(supervisor_harness.config_path),
                "ui_pid": None,
                "track_ui_lease": False,
            },
        )

    assert response["ok"] is False
    assert "start_failed:" in str(response.get("error"))
    assert supervisor_harness.runtime._acq_process is None  # type: ignore[attr-defined]
    assert supervisor_harness.runtime._recorder_process is None  # type: ignore[attr-defined]
    status = supervisor_harness.status()
    assert service_state(status, "acquisition", default="idle") in {"idle", "stopped", "failed"}
