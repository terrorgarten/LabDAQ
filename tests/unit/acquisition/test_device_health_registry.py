from __future__ import annotations

from src.core.services.acquisition.runtime.health import DeviceHealthRegistry


def test_registry_marks_stale_device_as_degraded_in_snapshot_and_summary() -> None:
    registry = DeviceHealthRegistry(heartbeat_stale_s=5.0, success_stale_s=5.0)
    now = 100.0
    registry.ensure_device("dev1")
    registry.mark_started("dev1", now_s=now)

    fresh = registry.snapshot(now_s=now + 1.0)["dev1"]
    assert fresh["state"] == "healthy"

    stale = registry.snapshot(now_s=now + 7.0)["dev1"]
    assert stale["state"] == "degraded"
    assert stale["heartbeat_stale"] is True
    assert stale["success_stale"] is True

    summary = registry.summary(now_s=now + 7.0)
    assert summary["devices_total"] == 1
    assert summary["devices_degraded"] == 1
    assert summary["devices_healthy"] == 0


def test_unavailable_state_is_preserved_even_when_stale() -> None:
    registry = DeviceHealthRegistry(heartbeat_stale_s=1.0, success_stale_s=1.0)
    registry.mark_unavailable("devA", reason="restart_budget_exhausted", now_s=50.0)

    row = registry.snapshot(now_s=100.0)["devA"]
    assert row["state"] == "unavailable"

    summary = registry.summary(now_s=100.0)
    assert summary["devices_total"] == 1
    assert summary["devices_unavailable"] == 1
