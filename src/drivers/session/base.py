from abc import ABC, abstractmethod
from typing import Any


class InstrumentSession(ABC):
    """Abstract session for talking to an instrument.

    Concrete implementations: VisaSession, TcpSession, SerialSession, etc.
    """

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
