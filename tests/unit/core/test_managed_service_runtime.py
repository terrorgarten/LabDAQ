from __future__ import annotations

import queue

from src.core.services.common.contracts import ServiceIdentity, ServiceKind, ServiceState
from src.core.services.common.runtime import ManagedServiceRuntime, ServiceRunContext
from src.core.services.common.status_snapshot import run_context, service_payloads_by_kind
from src.core.services.supervisor.service import SupervisorRuntime


def test_managed_service_runtime_emits_service_heartbeat_payload_with_run_context() -> None:
    heartbeat_queue: queue.Queue[dict] = queue.Queue(maxsize=2)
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
        heartbeat_queue=heartbeat_queue,
        heartbeat_interval_s=1.0,
    )

    heartbeat = runtime.publish_heartbeat(
        state=ServiceState.RUNNING,
        ready=True,
        status={"config_path": "run_snapshot.yaml"},
        metrics={"bus_published": 12},
    )
    payload = heartbeat_queue.get_nowait()

    assert heartbeat.identity.kind is ServiceKind.ACQUISITION
    assert payload["identity"]["kind"] == "acquisition"
    assert payload["run_id"] == "run-1"
    assert payload["session_id"] == "session-1"
    assert payload["restart_attempt"] == 2
    assert payload["status"] == {"config_path": "run_snapshot.yaml"}
    assert payload["metrics"] == {"bus_published": 12}
    assert payload["ready"] is True


def test_supervisor_status_snapshot_exposes_service_observability_endpoint() -> None:
    runtime = SupervisorRuntime()

    status = runtime.status_snapshot()

    assert status["schema_version"] == 1
    assert status["observability"]["endpoint"] == "tcp://127.0.0.1:5557"
    assert status["run"]["active"] is False
    grouped = service_payloads_by_kind(status)
    assert "supervisor" in grouped
    assert "acquisition" in grouped
    assert "recorder" in grouped
    assert run_context(status)["run_id"] is None
    assert status["legacy"]["service_observability_endpoint"] == "tcp://127.0.0.1:5557"
