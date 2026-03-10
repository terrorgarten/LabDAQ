from .base import InstrumentSession
from .exceptions import (
    SessionCommunicationError,
    SessionConfigurationError,
    SessionConnectionError,
    SessionError,
    SessionNotFoundError,
    SessionTimeoutError,
)
from .factory import create_session, device_uses_visa, resolve_session_backend
from .mock_session import MockSession

try:  # Optional import so non-VISA backends still work in minimal environments.
    from .visa_session import VisaSession
except Exception:  # pragma: no cover - defensive path
    VisaSession = None  # type: ignore

__all__ = [
    "InstrumentSession",
    "create_session",
    "device_uses_visa",
    "resolve_session_backend",
    "MockSession",
    "VisaSession",
    "SessionError",
    "SessionConnectionError",
    "SessionCommunicationError",
    "SessionTimeoutError",
    "SessionNotFoundError",
    "SessionConfigurationError",
]
