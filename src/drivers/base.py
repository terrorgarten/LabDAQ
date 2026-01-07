from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List

from src.core.models import ReadSettings, SampleChunk

from .session.base import InstrumentSession


class BaseReadDevice(ABC):
    """Base class for read-only devices with channelized acquisition."""

    def __init__(self, device_id: str, session: InstrumentSession):
        self.id = device_id
        self.session = session
        self._configured_channels: Dict[str, ReadSettings] = {}

    # ---- Detection --------------------------------------------------------

    @classmethod
    @abstractmethod
    def detect(cls, session: InstrumentSession) -> bool:
        """Return True if this driver supports the hardware attached to session."""
        ...

    # ---- Channels & configuration ----------------------------------------

    @abstractmethod
    def list_channels(self) -> List[str]:
        """Return the list of channel identifiers supported by this device."""
        ...

    @abstractmethod
    def configure_channels(self, channel_settings: Dict[str, ReadSettings]) -> None:
        """Validate, normalize, and store per-channel acquisition settings."""
        ...

    # ---- Acquisition lifecycle -------------------------------------------

    @abstractmethod
    def start_acquisition(self) -> None:
        """Configure the hardware for acquisition using stored channel settings."""
        ...

    @abstractmethod
    def read(self) -> Dict[str, SampleChunk]:
        """Return the latest samples per configured channel."""
        ...

    @abstractmethod
    def stop_acquisition(self) -> None:
        """Disarm the device after acquisition (e.g. ABOR, clear buffers)."""
        ...

    @classmethod
    def get_capabilities(cls) -> Dict[str, Any]:
        """Return a dictionary of device capabilities (channels, modes, ranges, etc.)."""
        return {
            "channels": [],
            "nplc": [],
            "modes": {},
            "ranges": {}
        }

    def shutdown(self) -> None:
        """Stop acquisition and close the session."""
        try:
            self.stop_acquisition()
        finally:
            self.session.close()

    def _latest_rtt_ms(self) -> float | None:
        return getattr(self.session, "last_rtt_ms", None)
