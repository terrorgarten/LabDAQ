from __future__ import annotations

from src.core.services.common.contracts import (
    ServiceEvent,
    ServiceHeartbeat,
    ServiceIdentity,
    ServiceKind,
    ServiceState,
)
from src.core.services.common.observability_store import ServiceObservabilityStore


def test_observability_store_tracks_latest_heartbeats_and_events() -> None:
    store = ServiceObservabilityStore(max_events=4)
    acq_heartbeat = ServiceHeartbeat(
        identity=ServiceIdentity(
            kind=ServiceKind.ACQUISITION,
            instance_id="acquisition-main",
            display_name="Acquisition",
        ),
        state=ServiceState.RUNNING,
        timestamp_s=10.0,
        uptime_s=5.0,
        ready=True,
        status={"failure_reason": None},
    )
    event = ServiceEvent(
        identity=ServiceIdentity(
            kind=ServiceKind.SUPERVISOR,
            instance_id="supervisor-main",
            display_name="Supervisor",
            run_scoped=False,
        ),
        event="device_health_transition",
        timestamp_s=11.0,
        severity="warning",
        payload={"device_id": "dev1", "state": "degraded"},
    )

    store.apply_heartbeat(acq_heartbeat)
    store.apply_event(event)

    latest = store.first_heartbeat(ServiceKind.ACQUISITION)
    assert latest is not None
    assert latest.identity.instance_id == "acquisition-main"

    rows = store.service_rows(now_s=12.0)
    assert len(rows) == 1
    assert rows[0]["display_name"] == "Acquisition"
    assert rows[0]["age_s"] == 2.0

    event_rows = store.event_rows()
    assert len(event_rows) == 1
    assert event_rows[0]["event"] == "device_health_transition"
    assert "dev1" in str(event_rows[0]["payload_summary"])
