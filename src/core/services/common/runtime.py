from __future__ import annotations

import os
import queue
import time
from dataclasses import dataclass
from typing import Any

from src.core.services.common.contracts import (
    ServiceEvent,
    ServiceHeartbeat,
    ServiceIdentity,
    ServiceState,
)


def emit_latest_only(queue_obj: Any | None, payload: dict[str, Any]) -> int:
    """Best-effort latest-only queue delivery used for service heartbeats/events."""

    if queue_obj is None:
        return 0
    dropped = 0
    while True:
        try:
            queue_obj.put_nowait(payload)
            return dropped
        except queue.Full:
            try:
                queue_obj.get_nowait()
                dropped += 1
            except queue.Empty:
                return dropped
        except Exception:
            return dropped


def emit_blocking(queue_obj: Any | None, payload: dict[str, Any], *, timeout_s: float = 1.0) -> bool:
    """Bounded blocking delivery used for durable service events."""

    if queue_obj is None:
        return True
    try:
        queue_obj.put(payload, block=True, timeout=max(0.0, float(timeout_s)))
        return True
    except Exception:
        return False


@dataclass(frozen=True)
class ServiceRunContext:
    run_id: str | None = None
    session_id: str | None = None
    restart_attempt: int | None = None

    @classmethod
    def from_log_fields(cls, fields: dict[str, Any] | None) -> "ServiceRunContext":
        if not isinstance(fields, dict):
            return cls()
        restart_attempt = fields.get("restart_attempt")
        try:
            parsed_restart_attempt = int(restart_attempt) if restart_attempt is not None else None
        except (TypeError, ValueError):
            parsed_restart_attempt = None
        return cls(
            run_id=str(fields["run_id"]) if fields.get("run_id") else None,
            session_id=str(fields["session_id"]) if fields.get("session_id") else None,
            restart_attempt=parsed_restart_attempt,
        )


class ManagedServiceRuntime:
    """Shared heartbeat/event helper for supervisor-managed services."""

    def __init__(
        self,
        *,
        identity: ServiceIdentity,
        run_context: ServiceRunContext | None = None,
        heartbeat_queue: Any | None = None,
        event_queue: Any | None = None,
        heartbeat_interval_s: float = 1.0,
    ) -> None:
        self.identity = identity
        self.run_context = run_context or ServiceRunContext()
        self.heartbeat_queue = heartbeat_queue
        self.event_queue = event_queue
        self.heartbeat_interval_s = max(0.2, float(heartbeat_interval_s))
        self._started_monotonic = time.monotonic()
        self._last_heartbeat_monotonic = 0.0
        self._heartbeat_drop_count = 0
        self._event_drop_count = 0

    @property
    def heartbeat_drop_count(self) -> int:
        return int(self._heartbeat_drop_count)

    @property
    def event_drop_count(self) -> int:
        return int(self._event_drop_count)

    def uptime_s(self) -> float:
        return max(0.0, time.monotonic() - self._started_monotonic)

    def heartbeat_due(self, *, now_monotonic: float | None = None) -> bool:
        current = now_monotonic if now_monotonic is not None else time.monotonic()
        return (current - self._last_heartbeat_monotonic) >= self.heartbeat_interval_s

    def publish_heartbeat(
        self,
        *,
        state: ServiceState,
        ready: bool,
        status: dict[str, Any] | None = None,
        metrics: dict[str, Any] | None = None,
        reason: str | None = None,
        timestamp_s: float | None = None,
        now_monotonic: float | None = None,
        pid: int | None = None,
    ) -> ServiceHeartbeat:
        current_monotonic = now_monotonic if now_monotonic is not None else time.monotonic()
        heartbeat = ServiceHeartbeat(
            identity=self.identity,
            state=state,
            timestamp_s=float(timestamp_s if timestamp_s is not None else time.time()),
            uptime_s=max(0.0, current_monotonic - self._started_monotonic),
            run_id=self.run_context.run_id,
            session_id=self.run_context.session_id,
            restart_attempt=self.run_context.restart_attempt,
            pid=int(pid if pid is not None else os.getpid()),
            ready=bool(ready),
            heartbeat_drop_count=int(self._heartbeat_drop_count),
            status=dict(status or {}),
            metrics=dict(metrics or {}),
            reason=reason,
        )
        self._heartbeat_drop_count += emit_latest_only(
            self.heartbeat_queue,
            heartbeat.to_payload(),
        )
        self._last_heartbeat_monotonic = current_monotonic
        return heartbeat

    def publish_event(
        self,
        *,
        event: str,
        severity: str = "info",
        payload: dict[str, Any] | None = None,
        timestamp_s: float | None = None,
    ) -> ServiceEvent:
        service_event = ServiceEvent(
            identity=self.identity,
            event=str(event),
            timestamp_s=float(timestamp_s if timestamp_s is not None else time.time()),
            severity=str(severity or "info"),
            run_id=self.run_context.run_id,
            session_id=self.run_context.session_id,
            restart_attempt=self.run_context.restart_attempt,
            payload=dict(payload or {}),
        )
        delivered = emit_blocking(self.event_queue, service_event.to_payload())
        if not delivered:
            self._event_drop_count += 1
        return service_event
