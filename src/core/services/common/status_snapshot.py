from __future__ import annotations

from typing import Any


def service_payloads_by_kind(status: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(status, dict):
        return {}
    grouped = status.get("services_by_kind")
    if isinstance(grouped, dict):
        result: dict[str, list[dict[str, Any]]] = {}
        for kind, payloads in grouped.items():
            if isinstance(payloads, list):
                result[str(kind)] = [item for item in payloads if isinstance(item, dict)]
        if result:
            return result
    services = status.get("services")
    result: dict[str, list[dict[str, Any]]] = {}
    if not isinstance(services, list):
        return result
    for payload in services:
        if not isinstance(payload, dict):
            continue
        identity = payload.get("identity")
        if not isinstance(identity, dict):
            continue
        kind = str(identity.get("kind") or "").strip()
        if not kind:
            continue
        result.setdefault(kind, []).append(payload)
    return result


def first_service_payload(status: dict[str, Any] | None, kind: str) -> dict[str, Any] | None:
    grouped = service_payloads_by_kind(status)
    payloads = grouped.get(str(kind), [])
    return payloads[0] if payloads else None


def service_state(status: dict[str, Any] | None, kind: str, *, default: str = "unknown") -> str:
    payload = first_service_payload(status, kind)
    if isinstance(payload, dict):
        state = str(payload.get("state") or "").strip().lower()
        if state:
            return state
    return default


def service_ready(status: dict[str, Any] | None, kind: str) -> bool:
    payload = first_service_payload(status, kind)
    if isinstance(payload, dict):
        return bool(payload.get("ready"))
    return False


def service_reason(status: dict[str, Any] | None, kind: str) -> str | None:
    payload = first_service_payload(status, kind)
    if not isinstance(payload, dict):
        return None
    reason = payload.get("reason")
    if reason:
        return str(reason)
    service_status = payload.get("status")
    if isinstance(service_status, dict):
        failure_reason = service_status.get("failure_reason")
        if failure_reason:
            return str(failure_reason)
    return None


def run_context(status: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(status, dict):
        return {}
    run_payload = status.get("run")
    if isinstance(run_payload, dict):
        return dict(run_payload)
    return {}
