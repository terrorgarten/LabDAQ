from __future__ import annotations

from src.core.services.common.status_snapshot import (
    first_service_payload,
    run_context,
    service_payloads_by_kind,
    service_ready,
    service_state,
)


def test_status_snapshot_helpers_prefer_structured_service_registry() -> None:
    status = {
        "run": {"run_id": "run-1", "session_id": "session-1", "restart_attempt": 2},
        "services_by_kind": {
            "acquisition": [
                {
                    "identity": {"kind": "acquisition", "instance_id": "acquisition-main"},
                    "state": "running",
                    "ready": True,
                }
            ]
        },
    }

    grouped = service_payloads_by_kind(status)
    assert "acquisition" in grouped
    assert first_service_payload(status, "acquisition") == grouped["acquisition"][0]
    assert service_state(status, "acquisition") == "running"
    assert service_ready(status, "acquisition") is True
    assert run_context(status)["run_id"] == "run-1"


def test_status_snapshot_helpers_require_structured_payloads() -> None:
    status = {
        "legacy": {
            "run_id": "run-legacy",
            "session_id": "session-legacy",
            "restart_attempt": 1,
            "acq_state": "running",
            "acq_alive": True,
        }
    }

    assert service_state(status, "acquisition") == "unknown"
    assert service_ready(status, "acquisition") is False
    assert run_context(status) == {}
