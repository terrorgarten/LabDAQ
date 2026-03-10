from __future__ import annotations

import logging
from typing import Any, Optional

import pyvisa
from pyvisa.errors import VisaIOError

from .base import InstrumentSession
from .exceptions import (
    SessionCommunicationError,
    SessionConnectionError,
    SessionError,
    SessionNotFoundError,
    SessionTimeoutError,
)
from .timing import measure_rtt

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
        super().__init__()
        self._rm = rm if rm is not None else pyvisa.ResourceManager()
        self._resource_name = resource_name
        self._timeout_ms = int(timeout_ms)
        self._chunk_size = int(chunk_size)
        self._encoding = str(encoding)
        self._is_socket_resource = "SOCKET" in resource_name.upper()
        self._inst = None
        self._open_resource()

    def _open_resource(self) -> None:
        try:
            self._inst = self._rm.open_resource(self._resource_name)
        except VisaIOError as exc:
            if exc.error_code == pyvisa.constants.StatusCode.error_resource_not_found:
                raise SessionNotFoundError(
                    f"Device not found at '{self._resource_name}'. "
                    f"Please verify the device is connected and the resource address is correct."
                ) from exc
            elif exc.error_code == pyvisa.constants.StatusCode.error_timeout:
                raise SessionTimeoutError(
                    f"Timeout while connecting to '{self._resource_name}'. "
                    f"Device may be unresponsive or the address may be incorrect."
                    f"Also verify that no other application (such as NI MAX) is holding the resource session open."
                ) from exc
            else:
                raise SessionConnectionError(
                    f"Failed to connect to '{self._resource_name}': {exc}"
                ) from exc
        except (pyvisa.errors.Error, OSError, ValueError) as exc:
            raise SessionConnectionError(
                f"Unexpected error connecting to '{self._resource_name}': {exc}"
            ) from exc
        self._apply_session_settings()

    def _apply_session_settings(self) -> None:
        try:
            self._inst.timeout = self._timeout_ms
        except (AttributeError, TypeError, ValueError, pyvisa.errors.Error, OSError) as exc:
            logger.warning("Failed to set VISA timeout for %s: %s", self._resource_name, exc)
        try:
            self._inst.chunk_size = self._chunk_size
        except (AttributeError, TypeError, ValueError, pyvisa.errors.Error, OSError) as exc:
            logger.warning("Failed to set VISA chunk_size for %s: %s", self._resource_name, exc)
        try:
            self._inst.encoding = self._encoding
        except (AttributeError, TypeError, ValueError, pyvisa.errors.Error, OSError) as exc:
            logger.warning("Failed to set VISA encoding for %s: %s", self._resource_name, exc)

        # Set appropriate termination for SOCKET connections
        # Many instruments (like Lake Shore) using raw socket connections expect \n
        if self._is_socket_resource:
            try:
                self._inst.read_termination = "\n"
                self._inst.write_termination = "\n"
                logger.debug(
                    "Set termination to \\n for SOCKET connection: %s", self._resource_name
                )
            except (AttributeError, TypeError, ValueError, pyvisa.errors.Error, OSError) as exc:
                logger.warning(
                    "Failed to set termination for SOCKET %s: %s", self._resource_name, exc
                )

    @property
    def resource_name(self) -> str:
        return self._resource_name

    @property
    def read_termination(self) -> Optional[str]:
        """Get the read termination character(s)."""
        try:
            return self._inst.read_termination
        except (AttributeError, pyvisa.errors.Error):
            return None

    @read_termination.setter
    def read_termination(self, value: Optional[str]) -> None:
        """Set the read termination character(s)."""
        try:
            self._inst.read_termination = value
        except (AttributeError, pyvisa.errors.Error) as exc:
            logger.warning("Failed to set read_termination for %s: %s", self._resource_name, exc)

    @property
    def write_termination(self) -> Optional[str]:
        """Get the write termination character(s)."""
        try:
            return self._inst.write_termination
        except (AttributeError, pyvisa.errors.Error):
            return None

    @write_termination.setter
    def write_termination(self, value: Optional[str]) -> None:
        """Set the write termination character(s)."""
        try:
            self._inst.write_termination = value
        except (AttributeError, pyvisa.errors.Error) as exc:
            logger.warning("Failed to set write_termination for %s: %s", self._resource_name, exc)

    def write(self, cmd: str) -> None:
        try:
            with measure_rtt() as timer:
                self._inst.write(cmd)
        except VisaIOError as exc:
            if exc.error_code == pyvisa.constants.StatusCode.error_timeout:
                raise SessionTimeoutError(
                    f"Timeout writing command to '{self._resource_name}'"
                ) from exc
            else:
                raise SessionCommunicationError(
                    f"Failed to write to '{self._resource_name}': {exc}"
                ) from exc
        except (pyvisa.errors.Error, OSError, ValueError, TypeError) as exc:
            raise SessionCommunicationError(
                f"Unexpected error writing to '{self._resource_name}' (cmd={cmd!r}): {exc}"
            ) from exc
        else:
            self._set_last_rtt_seconds(timer.elapsed_seconds)

    def read(self) -> str:
        try:
            with measure_rtt() as timer:
                result = str(self._inst.read())
        except VisaIOError as exc:
            if exc.error_code == pyvisa.constants.StatusCode.error_timeout:
                raise SessionTimeoutError(f"Timeout reading from '{self._resource_name}'") from exc
            else:
                raise SessionCommunicationError(
                    f"Failed to read from '{self._resource_name}': {exc}"
                ) from exc
        except (pyvisa.errors.Error, OSError, ValueError, TypeError) as exc:
            raise SessionCommunicationError(
                f"Unexpected error reading from '{self._resource_name}': {exc}"
            ) from exc
        else:
            self._set_last_rtt_seconds(timer.elapsed_seconds)
            return result

    def query(self, cmd: str) -> str:
        try:
            with measure_rtt() as timer:
                resp = str(self._inst.query(cmd))
        except VisaIOError as exc:
            if exc.error_code == pyvisa.constants.StatusCode.error_timeout:
                raise SessionTimeoutError(
                    f"Timeout querying '{self._resource_name}' with command '{cmd}'"
                ) from exc
            else:
                raise SessionCommunicationError(
                    f"Failed to query '{self._resource_name}': {exc}"
                ) from exc
        except (pyvisa.errors.Error, OSError, ValueError, TypeError) as exc:
            raise SessionCommunicationError(
                f"Unexpected error querying '{self._resource_name}' (cmd={cmd!r}): {exc}"
            ) from exc
        else:
            self._set_last_rtt_seconds(timer.elapsed_seconds)
            return resp

    def query_binary_values(self, cmd: str, **kwargs: Any):
        try:
            with measure_rtt() as timer:
                resp = self._inst.query_binary_values(cmd, **kwargs)
        except VisaIOError as exc:
            if exc.error_code == pyvisa.constants.StatusCode.error_timeout:
                raise SessionTimeoutError(
                    f"Timeout querying binary values from '{self._resource_name}'"
                ) from exc
            else:
                raise SessionCommunicationError(
                    f"Failed to query binary values from '{self._resource_name}': {exc}"
                ) from exc
        except (pyvisa.errors.Error, OSError, ValueError, TypeError) as exc:
            raise SessionCommunicationError(
                f"Unexpected error querying binary values from '{self._resource_name}' (cmd={cmd!r}): {exc}"
            ) from exc
        else:
            self._set_last_rtt_seconds(timer.elapsed_seconds)
            return resp

    def close(self) -> None:
        if self._inst is None:
            return
        try:
            self._inst.close()
        except (pyvisa.errors.Error, OSError, AttributeError) as exc:
            logger.warning("Failed to close VISA session %s: %s", self._resource_name, exc)
        finally:
            self._inst = None

    def reconnect(self) -> None:
        logger.warning("Reopening VISA session for %s", self._resource_name)
        self.close()
        self._open_resource()

    # Convenience helper for ID query
    def ask_idn(self) -> str:
        try:
            return self.query("*IDN?")
        except SessionError as exc:
            logger.warning("Failed to query *IDN? for %s: %s", self._resource_name, exc)
            return ""
