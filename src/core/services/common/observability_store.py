from __future__ import annotations

import json
import time
from collections import deque
from dataclasses import dataclass
from typing import Iterable

from src.core.services.common.contracts import ServiceEvent, ServiceHeartbeat, ServiceKind
from src.core.services.common.status_subscriber import ServiceObservabilityMessage


@dataclass(frozen=True)
class ServiceSnapshotRow:
    service_key: str
    kind: str
    display_name: str
    group_id: str | None
    state: str
    ready: bool
    pid: int | None
    age_s: float | None
    reason: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "service_key": self.service_key,
            "kind": self.kind,
            "display_name": self.display_name,
            "group_id": self.group_id,
            "state": self.state,
            "ready": self.ready,
            "pid": self.pid,
            "age_s": self.age_s,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ServiceEventRow:
    timestamp_s: float
    service_key: str
    service_name: str
    severity: str
    event: str
    payload_summary: str

    def as_dict(self) -> dict[str, object]:
        return {
            "timestamp_s": self.timestamp_s,
            "service_key": self.service_key,
            "service_name": self.service_name,
            "severity": self.severity,
            "event": self.event,
            "payload_summary": self.payload_summary,
        }


class ServiceObservabilityStore:
    def __init__(self, *, max_events: int = 64) -> None:
        self._heartbeats: dict[str, ServiceHeartbeat] = {}
        self._recent_events: deque[ServiceEvent] = deque(maxlen=max(1, int(max_events)))
        self._last_message_timestamp_s = 0.0

    @property
    def last_message_timestamp_s(self) -> float:
        return float(self._last_message_timestamp_s)

    def apply_message(self, message: ServiceObservabilityMessage) -> None:
        self._last_message_timestamp_s = time.time()
        if message.kind == "heartbeat" and isinstance(message.payload, ServiceHeartbeat):
            self.apply_heartbeat(message.payload)
        elif message.kind == "event" and isinstance(message.payload, ServiceEvent):
            self.apply_event(message.payload)

    def apply_messages(self, messages: Iterable[ServiceObservabilityMessage]) -> None:
        for message in messages:
            self.apply_message(message)

    def apply_heartbeat(self, heartbeat: ServiceHeartbeat) -> None:
        self._heartbeats[heartbeat.identity.topic_key()] = heartbeat

    def apply_event(self, event: ServiceEvent) -> None:
        self._recent_events.append(event)

    def heartbeats(self) -> dict[str, ServiceHeartbeat]:
        return dict(self._heartbeats)

    def recent_events(self) -> list[ServiceEvent]:
        return list(self._recent_events)

    def first_heartbeat(self, kind: ServiceKind) -> ServiceHeartbeat | None:
        for heartbeat in self._heartbeats.values():
            if heartbeat.identity.kind is kind:
                return heartbeat
        return None

    def heartbeat_for(
        self,
        *,
        kind: ServiceKind,
        group_id: str | None = None,
    ) -> ServiceHeartbeat | None:
        for heartbeat in self._heartbeats.values():
            if heartbeat.identity.kind is not kind:
                continue
            if group_id is not None and heartbeat.identity.group_id != group_id:
                continue
            return heartbeat
        return None

    def service_rows(self, *, now_s: float | None = None) -> list[dict[str, object]]:
        now = time.time() if now_s is None else float(now_s)
        rows: list[ServiceSnapshotRow] = []
        for service_key, heartbeat in sorted(
            self._heartbeats.items(),
            key=lambda item: (
                item[1].identity.kind.value,
                item[1].identity.group_id or "",
                item[1].identity.instance_id,
            ),
        ):
            age_s = None
            try:
                age_s = max(0.0, now - float(heartbeat.timestamp_s))
            except (TypeError, ValueError):
                age_s = None
            rows.append(
                ServiceSnapshotRow(
                    service_key=service_key,
                    kind=heartbeat.identity.kind.value,
                    display_name=heartbeat.identity.display_name
                    or heartbeat.identity.instance_id,
                    group_id=heartbeat.identity.group_id,
                    state=heartbeat.state.value,
                    ready=bool(heartbeat.ready),
                    pid=heartbeat.pid,
                    age_s=age_s,
                    reason=heartbeat.reason or str(heartbeat.status.get("failure_reason") or "") or None,
                )
            )
        return [row.as_dict() for row in rows]

    def event_rows(self) -> list[dict[str, object]]:
        rows: list[ServiceEventRow] = []
        for event in list(self._recent_events):
            rows.append(
                ServiceEventRow(
                    timestamp_s=float(event.timestamp_s),
                    service_key=event.identity.topic_key(),
                    service_name=event.identity.display_name or event.identity.instance_id,
                    severity=str(event.severity or "info"),
                    event=str(event.event),
                    payload_summary=_summarize_payload(event.payload),
                )
            )
        return [row.as_dict() for row in rows]


def _summarize_payload(payload: dict[str, object]) -> str:
    if not payload:
        return "-"
    try:
        text = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    except Exception:
        text = str(payload)
    if len(text) <= 220:
        return text
    return text[:217] + "..."
