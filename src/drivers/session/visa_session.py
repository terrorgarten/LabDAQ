from __future__ import annotations

from typing import Any, Optional

import logging
import pyvisa

from .base import InstrumentSession

logger = logging.getLogger(__name__)


class VisaSession(InstrumentSession):
    """PyVISA-based implementation of InstrumentSession."""

    def __init__(
            self,
            resource_name: str,
            rm: Optional[pyvisa.ResourceManager] = None,
            timeout_ms: int = 5000,
            chunk_size: int = 102400,
            encoding: str = "ascii",
    ):
        """
        resource_name: VISA resource string, e.g. "TCPIP0::...::INSTR"
        rm: optional existing ResourceManager; if None, a default one is created.
        """
        if rm is None:
            rm = pyvisa.ResourceManager()
        self._rm = rm
        self._resource_name = resource_name
        self._inst = rm.open_resource(resource_name)

        # Best-effort default configuration
        try:
            self._inst.timeout = timeout_ms
        except Exception as exc:
            logger.warning("Failed to set timeout for %s: %s", resource_name, exc)
        try:
            self._inst.chunk_size = chunk_size
        except Exception as exc:
            logger.warning("Failed to set chunk size for %s: %s", resource_name, exc)
        try:
            self._inst.encoding = encoding
        except Exception as exc:
            logger.warning("Failed to set encoding for %s: %s", resource_name, exc)

    @property
    def resource_name(self) -> str:
        return self._resource_name

    def write(self, cmd: str) -> None:
        self._inst.write(cmd)

    def read(self) -> str:
        return str(self._inst.read())

    def query(self, cmd: str) -> str:
        return str(self._inst.query(cmd))

    def query_binary_values(self, cmd: str, **kwargs: Any):
        return self._inst.query_binary_values(cmd, **kwargs)

    def close(self) -> None:
        try:
            self._inst.close()
        except Exception as exc:
            logger.warning("Failed to close VISA session %s: %s", self._resource_name, exc)

    # Convenience helper for ID query
    def ask_idn(self) -> str:
        try:
            return self.query("*IDN?")
        except Exception as exc:
            logger.error("Failed to query *IDN? for %s: %s", self._resource_name, exc)
            return ""
