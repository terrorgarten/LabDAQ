from __future__ import annotations

from src.core.services.common.contracts import ServiceIdentity, ServiceKind, ServiceState
from src.core.services.common.runtime import ManagedServiceRuntime, ServiceRunContext
from src.core.services.common.status_snapshot import run_context, service_payloads_by_kind
from src.core.services.supervisor.service import SupervisorRuntime


def test_managed_service_runtime_emits_service_heartbeat_payload_with_run_context(
    monkeypatch,
) -> None:
    published: dict[str, object] = {}

    def publish_watchdog(heartbeat):
        published["watchdog"] = heartbeat.to_payload()
        return True

    def publish_observability(heartbeat):
        published["observability"] = heartbeat.to_payload()
        return True

    monkeypatch.setattr(
        "src.core.services.common.runtime.WatchdogHeartbeatPublisher.publish_heartbeat",
        lambda self, heartbeat: publish_watchdog(heartbeat),
    )
    monkeypatch.setattr(
        "src.core.services.common.runtime.ServiceObservabilityPublisher.publish_heartbeat",
        lambda self, heartbeat: publish_observability(heartbeat),
    )

    runtime = ManagedServiceRuntime(
        identity=ServiceIdentity(
            kind=ServiceKind.ACQUISITION,
            instance_id="acquisition-main",
            display_name="Acquisition",
        ),
        run_context=ServiceRunContext(
            run_id="run-1",
            session_id="session-1",
            restart_attempt=2,
        ),
        heartbeat_interval_s=1.0,
    )

    heartbeat = runtime.publish_heartbeat(
        state=ServiceState.RUNNING,
        ready=True,
        status={"config_path": "run_snapshot.yaml"},
        metrics={"bus_published": 12},
    )

    watchdog_payload = published["watchdog"]
    observability_payload = published["observability"]
    assert heartbeat.identity.kind is ServiceKind.ACQUISITION
    assert watchdog_payload["identity"]["kind"] == "acquisition"
    assert watchdog_payload["run_id"] == "run-1"
    assert watchdog_payload["session_id"] == "session-1"
    assert watchdog_payload["restart_attempt"] == 2
    assert watchdog_payload["status"] == {"config_path": "run_snapshot.yaml"}
    assert watchdog_payload["metrics"] == {"bus_published": 12}
    assert watchdog_payload["ready"] is True
    assert observability_payload == watchdog_payload


def test_supervisor_status_snapshot_exposes_service_observability_endpoint() -> None:
    runtime = SupervisorRuntime()

    status = runtime.status_snapshot()

    assert status["schema_version"] == 1
    assert status["observability"]["endpoint"] == "tcp://127.0.0.1:5557"
    assert status["observability"]["ingest_endpoint"] == "tcp://127.0.0.1:5559"
    assert status["observability"]["watchdog_endpoint"] == "tcp://127.0.0.1:5558"
    assert status["observability"]["control_endpoint"] == "tcp://127.0.0.1:5555"
    assert status["run"]["active"] is False
    grouped = service_payloads_by_kind(status)
    assert "supervisor" in grouped
    assert "acquisition" in grouped
    assert "recorder" in grouped
    assert run_context(status)["run_id"] is None
    assert status["legacy"]["service_observability_endpoint"] == "tcp://127.0.0.1:5557"
