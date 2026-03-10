from __future__ import annotations

from typing import Any

import pyvisa

from .base import InstrumentSession
from .exceptions import SessionConfigurationError
from .mock_session import MockSession


def _infer_mock_idn(resource_name: str, driver_hint: str | None) -> str | None:
    resource_upper = str(resource_name).strip().upper()
    if "DMM6500" in resource_upper:
        return "MOCK,DMM6500,1.0"
    if "DMM7510" in resource_upper:
        return "MOCK,DMM7510,1.0"

    hint = str(driver_hint or "").strip().lower()
    if hint.startswith("mock_"):
        model = hint[len("mock_") :].strip().upper()
        if model:
            return f"MOCK,{model},1.0"
    return None


def resolve_session_backend(
    *,
    resource_name: str,
    backend: str | None = None,
    driver_hint: str | None = None,
) -> str:
    token = str(backend or "auto").strip().lower()
    if token in {"", "auto"}:
        resource_upper = str(resource_name).strip().upper()
        hint = str(driver_hint or "").strip().lower()
        if resource_upper.startswith("MOCK") or resource_upper.startswith("SIM"):
            return "mock"
        if "mock" in hint:
            return "mock"
        return "visa"

    if token in {"visa", "mock"}:
        return token

    raise SessionConfigurationError(
        f"Unsupported session backend '{backend}'. Supported: auto, visa, mock."
    )


def device_uses_visa(
    *,
    resource_name: str,
    backend: str | None = None,
    driver_hint: str | None = None,
) -> bool:
    return (
        resolve_session_backend(
            resource_name=resource_name,
            backend=backend,
            driver_hint=driver_hint,
        )
        == "visa"
    )


def create_session(
    resource_name: str,
    *,
    backend: str | None = None,
    rm: pyvisa.ResourceManager | None = None,
    timeout_ms: int = 5000,
    driver_hint: str | None = None,
    session_options: dict[str, Any] | None = None,
) -> InstrumentSession:
    opts = dict(session_options or {}) if isinstance(session_options, dict) else {}
    resolved = resolve_session_backend(
        resource_name=resource_name,
        backend=backend,
        driver_hint=driver_hint,
    )

    if resolved == "mock":
        idn = opts.get("idn")
        if not idn:
            idn = _infer_mock_idn(resource_name, driver_hint)
        responses = opts.get("responses") if isinstance(opts.get("responses"), dict) else None
        latency_ms = float(opts.get("latency_ms", 0.0) or 0.0)
        return MockSession(
            resource_name,
            idn=idn,
            responses=responses,
            latency_ms=latency_ms,
        )

    if resolved == "visa":
        from .visa_session import VisaSession

        timeout_value = int(opts.get("timeout_ms", timeout_ms))
        chunk_size = int(opts.get("chunk_size", 102400))
        encoding = str(opts.get("encoding", "ascii"))
        return VisaSession(
            resource_name,
            rm=rm,
            timeout_ms=timeout_value,
            chunk_size=chunk_size,
            encoding=encoding,
        )

    raise SessionConfigurationError(
        f"Session backend resolution failed for '{resource_name}' (resolved='{resolved}')."
    )
