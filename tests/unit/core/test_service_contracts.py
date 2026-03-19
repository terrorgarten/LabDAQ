from __future__ import annotations

from src.core.services.common.contracts import (
    SERVICE_EVENT_TOPIC_PREFIX,
    SERVICE_STATUS_TOPIC_PREFIX,
    ServiceEvent,
    ServiceHeartbeat,
    ServiceIdentity,
    ServiceKind,
    ServiceState,
)


def test_service_heartbeat_round_trip_preserves_identity_and_metrics() -> None:
    heartbeat = ServiceHeartbeat(
        identity=ServiceIdentity(
            kind=ServiceKind.RECORDER,
            instance_id="recorder-main",
            display_name="Recorder",
            run_scoped=True,
        ),
        state=ServiceState.RUNNING,
        timestamp_s=10.5,
        uptime_s=4.0,
        run_id="run-123",
        session_id="session-456",
        restart_attempt=1,
        pid=2001,
        ready=True,
        heartbeat_drop_count=2,
        status={"output_path": "data/labdaq.csv"},
        metrics={"rows_written": 14},
        reason=None,
    )

    payload = heartbeat.to_payload()
    restored = ServiceHeartbeat.from_payload(payload)

    assert restored.identity.kind is ServiceKind.RECORDER
    assert restored.identity.instance_id == "recorder-main"
    assert restored.state is ServiceState.RUNNING
    assert restored.metrics == {"rows_written": 14}
    assert restored.status == {"output_path": "data/labdaq.csv"}
    assert restored.topic() == f"{SERVICE_STATUS_TOPIC_PREFIX}recorder.recorder-main"


def test_service_event_topic_includes_group_id_for_group_scoped_services() -> None:
    event = ServiceEvent(
        identity=ServiceIdentity(
            kind=ServiceKind.LIVE_PLOT,
            instance_id="plot-consumer",
            group_id="magnet_a",
        ),
        event="started",
        timestamp_s=20.0,
        severity="info",
        run_id="run-123",
        payload={"pid": 9001},
    )

    assert (
        event.topic()
        == f"{SERVICE_EVENT_TOPIC_PREFIX}live_plot.plot-consumer.magnet_a"
    )
