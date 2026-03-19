from __future__ import annotations

import json

from src.core.services.common.contracts import (
    SERVICE_EVENT_TOPIC_PREFIX,
    SERVICE_STATUS_TOPIC_PREFIX,
    ServiceEvent,
    ServiceHeartbeat,
    ServiceIdentity,
    ServiceKind,
    ServiceState,
)
from src.core.services.common.status_subscriber import ServiceStatusSubscriber


def test_status_subscriber_decodes_service_heartbeat_frame() -> None:
    heartbeat = ServiceHeartbeat(
        identity=ServiceIdentity(kind=ServiceKind.RECORDER, instance_id="recorder-main"),
        state=ServiceState.RUNNING,
        timestamp_s=1.5,
        uptime_s=4.2,
        ready=True,
        metrics={"rows_written": 10},
    )
    subscriber = ServiceStatusSubscriber(endpoint="tcp://127.0.0.1:65530")

    message = subscriber._decode_frames(
        [
            f"{SERVICE_STATUS_TOPIC_PREFIX}recorder.recorder-main".encode("utf-8"),
            json.dumps(heartbeat.to_payload()).encode("utf-8"),
        ]
    )

    assert message.kind == "heartbeat"
    assert isinstance(message.payload, ServiceHeartbeat)
    assert message.payload.identity.kind is ServiceKind.RECORDER
    assert message.payload.metrics == {"rows_written": 10}


def test_status_subscriber_decodes_service_event_frame() -> None:
    event = ServiceEvent(
        identity=ServiceIdentity(
            kind=ServiceKind.LIVE_PLOT,
            instance_id="live-plot",
            group_id="group-a",
        ),
        event="restarted",
        timestamp_s=2.5,
        severity="warning",
        payload={"pid": 1234},
    )
    subscriber = ServiceStatusSubscriber(endpoint="tcp://127.0.0.1:65530")

    message = subscriber._decode_frames(
        [
            f"{SERVICE_EVENT_TOPIC_PREFIX}live_plot.live-plot.group-a".encode("utf-8"),
            json.dumps(event.to_payload()).encode("utf-8"),
        ]
    )

    assert message.kind == "event"
    assert isinstance(message.payload, ServiceEvent)
    assert message.payload.identity.group_id == "group-a"
    assert message.payload.payload == {"pid": 1234}
