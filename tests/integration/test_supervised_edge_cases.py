from __future__ import annotations

import queue
import time

import pytest

from src.core.services.common.contracts import ServiceHeartbeat, ServiceKind, ServiceState
from src.core.services.common.status_snapshot import first_service_payload, service_state
from src.core.services.common.status_subscriber import ServiceStatusSubscriber
from tests.integration.support import (
    SupervisorIntegrationHarness,
    build_mock_system_config,
    reserve_tcp_endpoint,
    write_config,
)


def _drain_messages(subscriber: ServiceStatusSubscriber) -> list[object]:
    messages: list[object] = []
    while True:
        try:
            messages.append(subscriber.message_queue.get_nowait())
        except queue.Empty:
            return messages


@pytest.mark.integration
def test_observability_bus_exposes_direct_service_heartbeats(
    supervisor_harness: SupervisorIntegrationHarness,
) -> None:
    endpoint = supervisor_harness.runtime.status_snapshot()["observability"]["endpoint"]
    subscriber = ServiceStatusSubscriber(
        endpoint=str(endpoint),
        queue_size=512,
        subscribe_status=True,
        subscribe_events=True,
        latest_only=False,
    )
    subscriber.start()
    try:
        response = supervisor_harness.start_run()
        run_id = response["status"]["run"]["run_id"]
        session_id = response["status"]["run"]["session_id"]
        assert isinstance(run_id, str) and run_id
        assert isinstance(session_id, str) and session_id

        seen: dict[str, ServiceHeartbeat] = {}

        def _observed_running_services() -> bool:
            for message in _drain_messages(subscriber):
                payload = getattr(message, "payload", None)
                if getattr(message, "kind", None) != "heartbeat":
                    continue
                if not isinstance(payload, ServiceHeartbeat):
                    continue
                if payload.run_id != run_id or payload.session_id != session_id:
                    continue
                if payload.state is not ServiceState.RUNNING or not payload.ready:
                    continue
                if payload.identity.kind not in {ServiceKind.ACQUISITION, ServiceKind.RECORDER}:
                    continue
                seen[payload.identity.kind.value] = payload
            return {"acquisition", "recorder"} <= set(seen)

        supervisor_harness.wait_for(
            _observed_running_services,
            timeout_s=10.0,
            interval_s=0.1,
        )

        acquisition = seen["acquisition"]
        recorder = seen["recorder"]
        assert acquisition.metrics.get("progress_counter") is not None
        assert recorder.status.get("output_path")
    finally:
        subscriber.stop()


@pytest.mark.integration
def test_start_run_fails_preflight_when_device_is_forced_offline(
    supervisor_harness: SupervisorIntegrationHarness,
) -> None:
    config = build_mock_system_config(
        output_dir=supervisor_harness.output_dir,
        stream_endpoint=reserve_tcp_endpoint(),
    )
    config["devices"][0]["options"]["force_offline"] = True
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
    assert response["error"] == "preflight_failed"
    preflight = response.get("preflight", {})
    issues = preflight.get("issues", [])
    issue_codes = {str(item.get("code")) for item in issues if isinstance(item, dict)}
    assert issue_codes & {"device_read_failed", "device_start_failed"}

    status = supervisor_harness.status()
    assert service_state(status, "acquisition", default="idle") == "idle"
    assert supervisor_harness.runtime._acq_process is None  # type: ignore[attr-defined]
    assert supervisor_harness.runtime._recorder_process is None  # type: ignore[attr-defined]


@pytest.mark.integration
def test_transient_device_offline_recovers_without_failing_run(
    supervisor_harness: SupervisorIntegrationHarness,
) -> None:
    config = build_mock_system_config(
        output_dir=supervisor_harness.output_dir,
        stream_endpoint=reserve_tcp_endpoint(),
    )
    config["devices"][0]["options"].update(
        {
            "offline_enabled": True,
            "offline_initial_delay_s": 0.5,
            "offline_duration_s": 1.0,
            "offline_period_h": 0.01,
            "offline_jitter_s": 0.0,
        }
    )
    config["reliability"] = {
        "device": {
            "heartbeat_interval_s": 0.2,
            "progress_timeout_s": 2.0,
            "max_consecutive_errors_before_restart": 100,
            "restart_max_attempts": 5,
            "restart_window_s": 60.0,
            "restart_delay_schedule_s": [0.2, 0.2, 0.2],
        }
    }
    write_config(supervisor_harness.config_path, config)

    response = supervisor_harness.start_run()
    assert service_state(response["status"], "acquisition") == "running"
    baseline_rows = supervisor_harness.wait_for_recorder_rows(min_rows=5, timeout_s=10.0)
    baseline_count = supervisor_harness.recorder_row_count()
    assert baseline_rows.exists()

    degraded = supervisor_harness.wait_for_device_state(
        "mock_meter",
        {"degraded"},
        timeout_s=10.0,
        interval_s=0.1,
    )
    assert str(degraded.get("last_error_kind") or "").startswith("session_")

    supervisor_harness.wait_for_device_state(
        "mock_meter",
        {"healthy"},
        timeout_s=15.0,
        interval_s=0.1,
    )
    supervisor_harness.wait_for(
        lambda: (
            service_state(supervisor_harness.runtime.status_snapshot(), "acquisition") == "running"
            and supervisor_harness.recorder_row_count() > baseline_count
        ),
        timeout_s=10.0,
        interval_s=0.1,
    )

    status = supervisor_harness.status()
    acquisition = first_service_payload(status, "acquisition")
    assert isinstance(acquisition, dict)
    assert service_state(status, "acquisition") == "running"
    assert acquisition["status"]["device_health_summary"]["devices_healthy"] == 1
    event_names = {event.get("event") for event in supervisor_harness.supervisor_events()}
    assert "device_health_transition" in event_names


@pytest.mark.integration
def test_device_restart_budget_exhaustion_marks_device_unavailable(
    supervisor_harness: SupervisorIntegrationHarness,
) -> None:
    config = build_mock_system_config(
        output_dir=supervisor_harness.output_dir,
        stream_endpoint=reserve_tcp_endpoint(),
    )
    config["devices"][0]["options"].update(
        {
            "offline_enabled": True,
            "offline_initial_delay_s": 0.2,
            "offline_duration_s": 5.0,
            "offline_period_h": 0.0005,
            "offline_jitter_s": 0.0,
        }
    )
    config["reliability"] = {
        "device": {
            "heartbeat_interval_s": 0.2,
            "progress_timeout_s": 2.0,
            "max_consecutive_errors_before_restart": 1,
            "restart_max_attempts": 1,
            "restart_window_s": 30.0,
            "restart_delay_schedule_s": [0.2],
        }
    }
    write_config(supervisor_harness.config_path, config)

    response = supervisor_harness.start_run()
    assert service_state(response["status"], "acquisition") == "running"
    recorder = first_service_payload(response["status"], "recorder")
    assert isinstance(recorder, dict)
    assert service_state(response["status"], "recorder") == "running"
    output_path = supervisor_harness.recorder_output_path()
    assert output_path.exists()

    unavailable = supervisor_harness.wait_for_device_state(
        "mock_meter",
        {"unavailable"},
        timeout_s=15.0,
        interval_s=0.1,
    )
    assert unavailable["last_error_kind"] == "unavailable"
    assert "restart_budget_exhausted" in str(unavailable.get("last_error_message") or "")

    status = supervisor_harness.status()
    acquisition = first_service_payload(status, "acquisition")
    recorder = first_service_payload(status, "recorder")
    assert isinstance(acquisition, dict)
    assert isinstance(recorder, dict)
    assert service_state(status, "acquisition") == "running"
    assert service_state(status, "recorder") == "running"
    assert acquisition["status"]["device_health_summary"]["devices_unavailable"] == 1

    stable_deadline = time.time() + 5.0
    stable_since: float | None = None
    last_count = supervisor_harness.recorder_row_count()
    while time.time() < stable_deadline:
        supervisor_harness.pump()
        current = supervisor_harness.recorder_row_count()
        if current == last_count:
            if stable_since is None:
                stable_since = time.time()
            if (time.time() - stable_since) >= 1.0:
                break
        else:
            last_count = current
            stable_since = None
        time.sleep(0.1)
    assert stable_since is not None

    event_names = {event.get("event") for event in supervisor_harness.supervisor_events()}
    assert "device_health_transition" in event_names
