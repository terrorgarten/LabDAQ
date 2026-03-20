from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

SERVICE_STATUS_SCHEMA_VERSION = 1
SERVICE_EVENT_SCHEMA_VERSION = 1
SUPERVISOR_STATUS_SCHEMA_VERSION = 1
SERVICE_OBSERVABILITY_ENDPOINT = "tcp://127.0.0.1:5557"
SERVICE_WATCHDOG_ENDPOINT = "tcp://127.0.0.1:5558"
SERVICE_OBSERVABILITY_INGEST_ENDPOINT = "tcp://127.0.0.1:5559"
SERVICE_STATUS_TOPIC_PREFIX = "status.service."
SERVICE_EVENT_TOPIC_PREFIX = "event.service."


class ServiceKind(str, Enum):
    SUPERVISOR = "supervisor"
    ACQUISITION = "acquisition"
    RECORDER = "recorder"
    LIVE_PLOT = "live_plot"
    PSU = "psu"


class ServiceState(str, Enum):
    DISABLED = "disabled"
    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    DEGRADED = "degraded"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True)
class ServiceIdentity:
    kind: ServiceKind
    instance_id: str
    display_name: str | None = None
    group_id: str | None = None
    run_scoped: bool = True

    def topic_key(self) -> str:
        parts = [self.kind.value, self.instance_id]
        if self.group_id:
            parts.append(self.group_id)
        return ".".join(str(part).strip() for part in parts if str(part).strip())

    def to_payload(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "instance_id": self.instance_id,
            "display_name": self.display_name,
            "group_id": self.group_id,
            "run_scoped": bool(self.run_scoped),
        }

    @classmethod
    def from_payload(cls, raw: dict[str, Any]) -> "ServiceIdentity":
        kind_raw = str(raw.get("kind") or ServiceKind.SUPERVISOR.value)
        try:
            kind = ServiceKind(kind_raw)
        except ValueError:
            kind = ServiceKind.SUPERVISOR
        instance_id = str(raw.get("instance_id") or kind.value)
        display_name = raw.get("display_name")
        group_id = raw.get("group_id")
        return cls(
            kind=kind,
            instance_id=instance_id,
            display_name=str(display_name) if display_name else None,
            group_id=str(group_id) if group_id else None,
            run_scoped=bool(raw.get("run_scoped", True)),
        )


@dataclass(frozen=True)
class ServiceHeartbeat:
    identity: ServiceIdentity
    state: ServiceState
    timestamp_s: float
    uptime_s: float
    run_id: str | None = None
    session_id: str | None = None
    restart_attempt: int | None = None
    pid: int | None = None
    ready: bool = False
    heartbeat_drop_count: int = 0
    status: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None
    schema_version: int = SERVICE_STATUS_SCHEMA_VERSION

    def topic(self) -> str:
        return f"{SERVICE_STATUS_TOPIC_PREFIX}{self.identity.topic_key()}"

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": int(self.schema_version),
            "identity": self.identity.to_payload(),
            "state": self.state.value,
            "timestamp_s": float(self.timestamp_s),
            "uptime_s": float(self.uptime_s),
            "run_id": self.run_id,
            "session_id": self.session_id,
            "restart_attempt": self.restart_attempt,
            "pid": self.pid,
            "ready": bool(self.ready),
            "heartbeat_drop_count": int(self.heartbeat_drop_count),
            "status": dict(self.status),
            "metrics": dict(self.metrics),
            "reason": self.reason,
        }

    @classmethod
    def from_payload(cls, raw: dict[str, Any]) -> "ServiceHeartbeat":
        identity_raw = raw.get("identity")
        identity = (
            ServiceIdentity.from_payload(identity_raw)
            if isinstance(identity_raw, dict)
            else ServiceIdentity(kind=ServiceKind.SUPERVISOR, instance_id="supervisor")
        )
        state_raw = str(raw.get("state") or ServiceState.IDLE.value)
        try:
            state = ServiceState(state_raw)
        except ValueError:
            state = ServiceState.IDLE
        return cls(
            identity=identity,
            state=state,
            timestamp_s=float(raw.get("timestamp_s", 0.0)),
            uptime_s=float(raw.get("uptime_s", 0.0)),
            run_id=str(raw["run_id"]) if raw.get("run_id") else None,
            session_id=str(raw["session_id"]) if raw.get("session_id") else None,
            restart_attempt=int(raw["restart_attempt"])
            if raw.get("restart_attempt") is not None
            else None,
            pid=int(raw["pid"]) if raw.get("pid") is not None else None,
            ready=bool(raw.get("ready", False)),
            heartbeat_drop_count=int(raw.get("heartbeat_drop_count", 0) or 0),
            status=dict(raw.get("status") or {}),
            metrics=dict(raw.get("metrics") or {}),
            reason=str(raw["reason"]) if raw.get("reason") else None,
            schema_version=int(raw.get("schema_version", SERVICE_STATUS_SCHEMA_VERSION)),
        )


@dataclass(frozen=True)
class ServiceEvent:
    identity: ServiceIdentity
    event: str
    timestamp_s: float
    severity: str = "info"
    run_id: str | None = None
    session_id: str | None = None
    restart_attempt: int | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SERVICE_EVENT_SCHEMA_VERSION

    def topic(self) -> str:
        return f"{SERVICE_EVENT_TOPIC_PREFIX}{self.identity.topic_key()}"

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": int(self.schema_version),
            "identity": self.identity.to_payload(),
            "event": self.event,
            "timestamp_s": float(self.timestamp_s),
            "severity": self.severity,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "restart_attempt": self.restart_attempt,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_payload(cls, raw: dict[str, Any]) -> "ServiceEvent":
        identity_raw = raw.get("identity")
        identity = (
            ServiceIdentity.from_payload(identity_raw)
            if isinstance(identity_raw, dict)
            else ServiceIdentity(kind=ServiceKind.SUPERVISOR, instance_id="supervisor")
        )
        restart_attempt_raw = raw.get("restart_attempt")
        try:
            restart_attempt = int(restart_attempt_raw) if restart_attempt_raw is not None else None
        except (TypeError, ValueError):
            restart_attempt = None
        return cls(
            identity=identity,
            event=str(raw.get("event") or ""),
            timestamp_s=float(raw.get("timestamp_s", 0.0)),
            severity=str(raw.get("severity") or "info"),
            run_id=str(raw["run_id"]) if raw.get("run_id") else None,
            session_id=str(raw["session_id"]) if raw.get("session_id") else None,
            restart_attempt=restart_attempt,
            payload=dict(raw.get("payload") or {}),
            schema_version=int(raw.get("schema_version", SERVICE_EVENT_SCHEMA_VERSION)),
        )
