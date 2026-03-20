from __future__ import annotations

import os
import queue
import time
from dataclasses import dataclass
from typing import Any

from src.core.services.common.contracts import (
    SERVICE_OBSERVABILITY_INGEST_ENDPOINT,
    SERVICE_WATCHDOG_ENDPOINT,
    ServiceEvent,
    ServiceHeartbeat,
    ServiceIdentity,
    ServiceState,
)
from src.core.services.common.status_publisher import (
    ServiceObservabilityPublisher,
    WatchdogHeartbeatPublisher,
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
        watchdog_endpoint: str | None = SERVICE_WATCHDOG_ENDPOINT,
        observability_endpoint: str | None = SERVICE_OBSERVABILITY_INGEST_ENDPOINT,
        heartbeat_interval_s: float = 1.0,
        watchdog_enabled: bool = True,
        observability_enabled: bool = True,
    ) -> None:
        self.identity = identity
        self.run_context = run_context or ServiceRunContext()
        self.watchdog_endpoint = str(watchdog_endpoint).strip() if watchdog_endpoint else None
        self.observability_endpoint = (
            str(observability_endpoint).strip() if observability_endpoint else None
        )
        self.heartbeat_interval_s = max(0.2, float(heartbeat_interval_s))
        self.watchdog_enabled = bool(watchdog_enabled and self.watchdog_endpoint)
        self.observability_enabled = bool(observability_enabled and self.observability_endpoint)
        self._started_monotonic = time.monotonic()
        self._last_heartbeat_monotonic = 0.0
        self._heartbeat_drop_count = 0
        self._event_drop_count = 0
        self._watchdog_publisher = (
            WatchdogHeartbeatPublisher(endpoint=self.watchdog_endpoint)
            if self.watchdog_enabled and self.watchdog_endpoint
            else None
        )
        self._observability_publisher = (
            ServiceObservabilityPublisher(endpoint=self.observability_endpoint)
            if self.observability_enabled and self.observability_endpoint
            else None
        )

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
        if self._watchdog_publisher is not None and not self._watchdog_publisher.publish_heartbeat(
            heartbeat
        ):
            self._heartbeat_drop_count += 1
        if self._observability_publisher is not None:
            self._observability_publisher.publish_heartbeat(heartbeat)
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
        if self._observability_publisher is not None:
            delivered = self._observability_publisher.publish_event(service_event)
        else:
            delivered = True
        if not delivered:
            self._event_drop_count += 1
        return service_event

    def close(self) -> None:
        if self._watchdog_publisher is not None:
            self._watchdog_publisher.close()
        if self._observability_publisher is not None:
            self._observability_publisher.close()
