from __future__ import annotations

import json
import pytest

import src.core.services.supervisor.service as supervisor_service
from src.core.services.common.status_snapshot import first_service_payload, service_state

from tests.integration.support import SupervisorIntegrationHarness


@pytest.mark.integration
def test_supervised_mock_run_writes_recorder_output(
    supervisor_harness: SupervisorIntegrationHarness,
) -> None:
    response = supervisor_harness.start_run()
    status = response["status"]

    assert service_state(status, "acquisition") == "running"
    assert service_state(status, "recorder") == "running"

    output_path = supervisor_harness.wait_for_recorder_rows(min_rows=5, timeout_s=10.0)
    rows = output_path.read_text(encoding="utf-8").splitlines()
    assert len(rows) >= 6
    assert rows[0].startswith("timestamp,signal_id")
    assert any("sig.voltage" in row for row in rows[1:])

    metrics_dir = supervisor_harness.output_dir / "metrics"
    metric_files = list(metrics_dir.glob("*_supervisor_metrics.csv"))
    event_files = list(metrics_dir.glob("*_supervisor_events.jsonl"))
    assert metric_files
    assert event_files

    stopped = supervisor_harness.stop_run(reason="integration_test_completed")
    assert stopped["ok"] is True
    final_status = supervisor_harness.status()
    assert service_state(final_status, "acquisition") == "stopped"
    assert service_state(final_status, "recorder") == "disabled"


@pytest.mark.integration
def test_supervisor_restarts_real_acquisition_process(
    supervisor_harness: SupervisorIntegrationHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        supervisor_service,
        "ACQ_RESTART_DELAY_SCHEDULE",
        (0.2, 0.2, 0.2, 0.2, 0.2),
    )

    response = supervisor_harness.start_run()
    initial_status = response["status"]
    first_acq = first_service_payload(initial_status, "acquisition")
    first_recorder = first_service_payload(initial_status, "recorder")
    assert isinstance(first_acq, dict)
    assert isinstance(first_recorder, dict)
    first_acq_pid = int(first_acq["pid"])
    first_recorder_pid = int(first_recorder["pid"])

    output_path = supervisor_harness.wait_for_recorder_rows(min_rows=5, timeout_s=10.0)
    rows_before_restart = supervisor_harness.recorder_row_count()

    proc = supervisor_harness.runtime._acq_process  # type: ignore[attr-defined]
    assert proc is not None
    proc.terminate()
    proc.join(timeout=3.0)

    supervisor_harness.wait_for(
        lambda: (
            service_state(supervisor_harness.runtime.status_snapshot(), "acquisition") == "running"
            and int(first_service_payload(supervisor_harness.runtime.status_snapshot(), "acquisition")["pid"])
            != first_acq_pid
        ),
        timeout_s=10.0,
        interval_s=0.1,
    )

    restarted_status = supervisor_harness.status()
    restarted_acq = first_service_payload(restarted_status, "acquisition")
    restarted_recorder = first_service_payload(restarted_status, "recorder")
    assert isinstance(restarted_acq, dict)
    assert isinstance(restarted_recorder, dict)
    assert int(restarted_acq["pid"]) != first_acq_pid
    assert int(restarted_recorder["pid"]) == first_recorder_pid

    supervisor_harness.wait_for(
        lambda: supervisor_harness.recorder_row_count() > rows_before_restart,
        timeout_s=10.0,
        interval_s=0.1,
    )

    metrics_dir = supervisor_harness.output_dir / "metrics"
    event_files = list(metrics_dir.glob("*_supervisor_events.jsonl"))
    assert event_files
    events = [
        json.loads(line)
        for path in event_files
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    event_names = {event.get("event") for event in events}
    assert "acquisition_process_exit" in event_names
    assert "acquisition_restarted" in event_names

    assert output_path.exists()
