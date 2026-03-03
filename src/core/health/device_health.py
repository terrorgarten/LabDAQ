from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class DeviceHealthState(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    RESTARTING = "restarting"
    UNAVAILABLE = "unavailable"


@dataclass
class DeviceHealthSnapshot:
    device_id: str
    state: DeviceHealthState = DeviceHealthState.HEALTHY
    last_heartbeat_s: float | None = None
    last_success_s: float | None = None
    last_error_s: float | None = None
    consecutive_errors: int = 0
    restart_attempt: int = 0
    restart_budget_used: int = 0
    last_error_kind: str | None = None
    last_error_message: str | None = None
    last_restart_reason: str | None = None
    last_restart_delay_s: float | None = None
    read_rtt_ms: float | None = None
    published_batches_total: int = 0
    published_samples_total: int = 0
    observed_channels: int = 0
    updated_s: float = field(default_factory=time.time)

    def as_dict(self, now_s: float | None = None) -> dict[str, Any]:
        now = time.time() if now_s is None else float(now_s)
        return {
            "device_id": self.device_id,
            "state": self.state.value,
            "last_heartbeat_age_s": _age(now, self.last_heartbeat_s),
            "last_success_age_s": _age(now, self.last_success_s),
            "last_error_age_s": _age(now, self.last_error_s),
            "consecutive_errors": int(self.consecutive_errors),
            "restart_attempt": int(self.restart_attempt),
            "restart_budget_used": int(self.restart_budget_used),
            "last_error_kind": self.last_error_kind,
            "last_error_message": self.last_error_message,
            "last_restart_reason": self.last_restart_reason,
            "last_restart_delay_s": self.last_restart_delay_s,
            "read_rtt_ms": self.read_rtt_ms,
            "published_batches_total": int(self.published_batches_total),
            "published_samples_total": int(self.published_samples_total),
            "observed_channels": int(self.observed_channels),
            "updated_age_s": _age(now, self.updated_s),
        }


def _age(now_s: float, ts_s: float | None) -> float | None:
    if ts_s is None:
        return None
    return max(0.0, float(now_s) - float(ts_s))


class DeviceHealthRegistry:
    """Thread-safe central store for per-device reliability health."""

    def __init__(
        self,
        *,
        heartbeat_stale_s: float = 30.0,
        success_stale_s: float = 30.0,
    ) -> None:
        self._lock = threading.Lock()
        self._devices: dict[str, DeviceHealthSnapshot] = {}
        self._heartbeat_stale_s = max(1.0, float(heartbeat_stale_s))
        self._success_stale_s = max(1.0, float(success_stale_s))

    def ensure_device(self, device_id: str) -> None:
        with self._lock:
            self._devices.setdefault(device_id, DeviceHealthSnapshot(device_id=device_id))

    def mark_heartbeat(self, device_id: str, *, now_s: float | None = None) -> None:
        now = time.time() if now_s is None else float(now_s)
        with self._lock:
            snap = self._devices.setdefault(device_id, DeviceHealthSnapshot(device_id=device_id))
            snap.last_heartbeat_s = now
            snap.updated_s = now

    def mark_started(self, device_id: str, *, now_s: float | None = None) -> None:
        now = time.time() if now_s is None else float(now_s)
        with self._lock:
            snap = self._devices.setdefault(device_id, DeviceHealthSnapshot(device_id=device_id))
            snap.state = DeviceHealthState.HEALTHY
            snap.last_heartbeat_s = now
            snap.last_success_s = now
            snap.consecutive_errors = 0
            snap.last_error_kind = None
            snap.last_error_message = None
            snap.updated_s = now

    def mark_success(
        self,
        device_id: str,
        *,
        batch_count: int,
        sample_count: int,
        channel_count: int,
        rtt_ms: float | None,
        now_s: float | None = None,
    ) -> None:
        now = time.time() if now_s is None else float(now_s)
        with self._lock:
            snap = self._devices.setdefault(device_id, DeviceHealthSnapshot(device_id=device_id))
            snap.state = DeviceHealthState.HEALTHY
            snap.last_heartbeat_s = now
            snap.last_success_s = now
            snap.consecutive_errors = 0
            snap.last_error_kind = None
            snap.last_error_message = None
            snap.read_rtt_ms = rtt_ms
            snap.published_batches_total += max(0, int(batch_count))
            snap.published_samples_total += max(0, int(sample_count))
            snap.observed_channels = max(0, int(channel_count))
            snap.updated_s = now

    def mark_error(
        self,
        device_id: str,
        *,
        error_kind: str,
        error_message: str,
        now_s: float | None = None,
    ) -> None:
        now = time.time() if now_s is None else float(now_s)
        with self._lock:
            snap = self._devices.setdefault(device_id, DeviceHealthSnapshot(device_id=device_id))
            snap.state = DeviceHealthState.DEGRADED
            snap.last_heartbeat_s = now
            snap.last_error_s = now
            snap.consecutive_errors += 1
            snap.last_error_kind = str(error_kind)
            snap.last_error_message = _truncate(str(error_message), 220)
            snap.updated_s = now

    def mark_restart_scheduled(
        self,
        device_id: str,
        *,
        restart_attempt: int,
        delay_s: float,
        reason: str,
        now_s: float | None = None,
    ) -> None:
        now = time.time() if now_s is None else float(now_s)
        with self._lock:
            snap = self._devices.setdefault(device_id, DeviceHealthSnapshot(device_id=device_id))
            snap.state = DeviceHealthState.RESTARTING
            snap.last_heartbeat_s = now
            snap.restart_attempt = max(0, int(restart_attempt))
            snap.restart_budget_used = max(snap.restart_budget_used, snap.restart_attempt)
            snap.last_restart_delay_s = max(0.0, float(delay_s))
            snap.last_restart_reason = _truncate(str(reason), 120)
            snap.updated_s = now

    def mark_unavailable(
        self,
        device_id: str,
        *,
        reason: str,
        now_s: float | None = None,
    ) -> None:
        now = time.time() if now_s is None else float(now_s)
        with self._lock:
            snap = self._devices.setdefault(device_id, DeviceHealthSnapshot(device_id=device_id))
            snap.state = DeviceHealthState.UNAVAILABLE
            snap.last_heartbeat_s = now
            snap.last_error_s = now
            snap.last_error_kind = "unavailable"
            snap.last_error_message = _truncate(str(reason), 220)
            snap.updated_s = now

    def snapshot(self, now_s: float | None = None) -> dict[str, dict[str, Any]]:
        now = time.time() if now_s is None else float(now_s)
        with self._lock:
            rows: dict[str, dict[str, Any]] = {}
            for device_id, snap in sorted(self._devices.items()):
                row = snap.as_dict(now_s=now)
                effective_state, heartbeat_stale, success_stale = self._effective_state(
                    snap,
                    now_s=now,
                )
                row["state"] = effective_state.value
                row["heartbeat_stale"] = heartbeat_stale
                row["success_stale"] = success_stale
                rows[device_id] = row
            return rows

    def summary(self, now_s: float | None = None) -> dict[str, int]:
        now = time.time() if now_s is None else float(now_s)
        with self._lock:
            total = len(self._devices)
            healthy = 0
            degraded = 0
            restarting = 0
            unavailable = 0
            for snap in self._devices.values():
                state, _, _ = self._effective_state(snap, now_s=now)
                if state == DeviceHealthState.HEALTHY:
                    healthy += 1
                elif state == DeviceHealthState.DEGRADED:
                    degraded += 1
                elif state == DeviceHealthState.RESTARTING:
                    restarting += 1
                elif state == DeviceHealthState.UNAVAILABLE:
                    unavailable += 1
            return {
                "devices_total": int(total),
                "devices_healthy": int(healthy),
                "devices_degraded": int(degraded),
                "devices_restarting": int(restarting),
                "devices_unavailable": int(unavailable),
            }

    def _effective_state(
        self,
        snap: DeviceHealthSnapshot,
        *,
        now_s: float,
    ) -> tuple[DeviceHealthState, bool, bool]:
        if snap.state in {DeviceHealthState.UNAVAILABLE, DeviceHealthState.RESTARTING}:
            return snap.state, False, False

        heartbeat_age_s = _age(now_s, snap.last_heartbeat_s)
        success_age_s = _age(now_s, snap.last_success_s)

        heartbeat_stale = (
            heartbeat_age_s is not None and heartbeat_age_s > self._heartbeat_stale_s
        )
        success_stale = (
            success_age_s is not None and success_age_s > self._success_stale_s
        )

        if snap.state == DeviceHealthState.DEGRADED:
            return DeviceHealthState.DEGRADED, heartbeat_stale, success_stale
        if heartbeat_stale or success_stale:
            return DeviceHealthState.DEGRADED, heartbeat_stale, success_stale
        return DeviceHealthState.HEALTHY, heartbeat_stale, success_stale


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)] + "..."
