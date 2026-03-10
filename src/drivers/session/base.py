from abc import ABC, abstractmethod
from typing import Any


class InstrumentSession(ABC):
    """Abstract session for talking to an instrument.

    Concrete implementations: VisaSession, TcpSession, SerialSession, etc.

    Sessions can optionally track round-trip time (RTT) for profiling
    device communication performance.
    """

    def __init__(self) -> None:
        self._last_rtt_ms: float | None = None

    @property
    def last_rtt_ms(self) -> float | None:
        """Return the last measured IO round-trip time in milliseconds."""
        return self._last_rtt_ms

    def _set_last_rtt_seconds(self, seconds: float | None) -> None:
        """Helper for concrete sessions to record RTT in seconds."""
        self._last_rtt_ms = seconds * 1000.0 if seconds is not None else None

    @property
    @abstractmethod
    def resource_name(self) -> str:
        """Unique identifier for this session, e.g. VISA resource string."""
        ...

    @abstractmethod
    def write(self, cmd: str) -> None:
        """Send a SCPI or protocol command without expecting a response."""
        ...

    @abstractmethod
    def read(self) -> str:
        """Read raw response from the instrument."""
        ...

    @abstractmethod
    def query(self, cmd: str) -> str:
        """Send a command and read the response as text."""
        ...

    @abstractmethod
    def query_binary_values(self, cmd: str, **kwargs: Any):
        """Send a command and read a binary block of values."""
        ...

    @abstractmethod
    def close(self) -> None:
        """Close and clean up the underlying connection."""
        ...

    def reconnect(self) -> None:
        """Refresh the underlying connection/session.

        Optional operation. Session implementations that can reopen their transport
        should override this method.
        """
        raise NotImplementedError("Session reconnect is not supported by this backend")
