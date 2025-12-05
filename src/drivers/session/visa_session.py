from __future__ import annotations

from typing import Any, Optional

import logging
import pyvisa
from pyvisa.errors import VisaIOError

from .base import InstrumentSession
from .exceptions import (
    SessionConnectionError,
    SessionCommunicationError,
    SessionConfigurationError,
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

        try:
            self._inst = self._rm.open_resource(resource_name)
        except VisaIOError as exc:
            if exc.error_code == pyvisa.constants.StatusCode.error_resource_not_found:
                raise SessionNotFoundError(
                    f"Device not found at '{resource_name}'. "
                    f"Please verify the device is connected and the resource address is correct."
                ) from exc
            elif exc.error_code == pyvisa.constants.StatusCode.error_timeout:
                raise SessionTimeoutError(
                    f"Timeout while connecting to '{resource_name}'. "
                    f"Device may be unresponsive or the address may be incorrect."
                    f"Also verify that no other application (such as NI MAX) is holding the resource session open."
                ) from exc
            else:
                raise SessionConnectionError(
                    f"Failed to connect to '{resource_name}': {exc}"
                ) from exc
        except Exception as exc:
            raise SessionConnectionError(
                f"Unexpected error connecting to '{resource_name}': {exc}"
            ) from exc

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
        except Exception as exc:
            raise SessionCommunicationError(
                f"Unexpected error writing to '{self._resource_name}': {exc}"
            ) from exc
        else:
            self._set_last_rtt_seconds(timer.elapsed_seconds)

    def read(self) -> str:
        try:
            with measure_rtt() as timer:
                result = str(self._inst.read())
        except VisaIOError as exc:
            if exc.error_code == pyvisa.constants.StatusCode.error_timeout:
                raise SessionTimeoutError(
                    f"Timeout reading from '{self._resource_name}'"
                ) from exc
            else:
                raise SessionCommunicationError(
                    f"Failed to read from '{self._resource_name}': {exc}"
                ) from exc
        except Exception as exc:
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
        except Exception as exc:
            raise SessionCommunicationError(
                f"Unexpected error querying '{self._resource_name}': {exc}"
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
        except Exception as exc:
            raise SessionCommunicationError(
                f"Unexpected error querying binary values from '{self._resource_name}': {exc}"
            ) from exc
        else:
            self._set_last_rtt_seconds(timer.elapsed_seconds)
            return resp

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
