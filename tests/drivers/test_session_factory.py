from __future__ import annotations

import pytest

from src.drivers.session.exceptions import SessionConfigurationError
from src.drivers.session.factory import (
    create_session,
    device_uses_visa,
    resolve_session_backend,
)
from src.drivers.session.mock_session import MockSession


def test_resolve_session_backend_auto_prefers_mock_resource() -> None:
    resolved = resolve_session_backend(resource_name="MOCK_DMM6500::SIM", backend="auto")
    assert resolved == "mock"


def test_resolve_session_backend_auto_prefers_mock_driver_hint() -> None:
    resolved = resolve_session_backend(
        resource_name="TCPIP0::192.168.1.10::INSTR",
        backend="auto",
        driver_hint="mock_dmm6500",
    )
    assert resolved == "mock"


def test_device_uses_visa_for_default_auto_path() -> None:
    assert device_uses_visa(resource_name="TCPIP0::192.168.1.10::INSTR", backend="auto")


def test_create_session_mock_backend_returns_mock_session() -> None:
    session = create_session(
        "SIM::DEV",
        backend="mock",
        session_options={"idn": "MOCK,CUSTOM,1.0", "latency_ms": 2.5},
    )
    assert isinstance(session, MockSession)
    assert session.query("*IDN?") == "MOCK,CUSTOM,1.0"


def test_create_session_auto_mock_driver_hint_infers_model_idn() -> None:
    session = create_session(
        "TCPIP0::192.168.1.10::INSTR",
        backend="auto",
        driver_hint="mock_dmm6500",
    )
    assert isinstance(session, MockSession)
    assert session.query("*IDN?") == "MOCK,DMM6500,1.0"


def test_resolve_session_backend_rejects_unknown_backend() -> None:
    with pytest.raises(SessionConfigurationError):
        resolve_session_backend(resource_name="GPIB0::1::INSTR", backend="serial")
