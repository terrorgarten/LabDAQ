from __future__ import annotations

import logging
import socket
import threading
import time
from collections import deque
from typing import Any, Protocol


logger = logging.getLogger("src.core.services.psu.devices")


def _preview_text(value: str, *, max_len: int = 96) -> str:
    text = str(value or "").replace("\r", "\\r").replace("\n", "\\n")
    if len(text) <= max_len:
        return text
    return f"{text[: max_len - 3]}..."


class PsuProtocolError(RuntimeError):
    pass


class PsuCommunicationError(RuntimeError):
    pass


class PsuTransport(Protocol):
    def connect(self) -> None: ...

    def close(self) -> None: ...

    def write(self, command: str) -> None: ...

    def query(self, command: str) -> str: ...

    def comm_log_snapshot(self) -> list[str]: ...


class Sm15VisaTransport:
    """PyVISA transport for the Delta SM15K Ethernet adapter.

    Per the SM15K Ethernet and Sequencer Programming manual (firmware P0151):
    the device communicates over TCP port 8462 using SCPI-style commands
    terminated by LF (ASCII 0x0A).  The VISA resource string format is
    ``TCPIP0::<host>::<port>::SOCKET``.
    """

    def __init__(
        self,
        host: str,
        *,
        port: int = 8462,
        timeout_s: float = 2.0,
    ) -> None:
        self.host = str(host).strip()
        self.port = int(port)
        self.timeout_s = float(timeout_s)
        self._rm: Any = None
        self._inst: Any = None
        self._lock = threading.RLock()
        self._comm_log: deque[str] = deque(maxlen=200)

    def comm_log_snapshot(self) -> list[str]:
        return list(self._comm_log)

    def _log_comm(self, direction: str, text: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self._comm_log.append(f"{ts} {direction} {text}")

    @property
    def resource_name(self) -> str:
        return f"TCPIP0::{self.host}::{self.port}::SOCKET"

    def connect(self) -> None:
        with self._lock:
            if self._inst is not None:
                logger.info(
                    "SM15 VISA transport already connected resource=%s", self.resource_name
                )
                return
            self._log_comm("INFO", f"connect resource={self.resource_name}")
            logger.info(
                "SM15 VISA transport connect resource=%s timeout_s=%.2f",
                self.resource_name,
                self.timeout_s,
            )
            try:
                import pyvisa  # type: ignore
            except ImportError as exc:
                raise PsuCommunicationError(
                    "pyvisa is not installed; install with: pip install pyvisa pyvisa-py"
                ) from exc
            try:
                rm = pyvisa.ResourceManager()
                inst = rm.open_resource(self.resource_name)
                # SM15K manual specifies LF (0x0A) as the command terminator.
                inst.write_termination = "\n"
                inst.read_termination = "\n"
                inst.timeout = int(self.timeout_s * 1000)
                self._rm = rm
                self._inst = inst
                logger.info("SM15 VISA transport connected resource=%s", self.resource_name)
                self._log_comm("INFO", f"connected resource={self.resource_name}")
            except PsuCommunicationError:
                raise
            except Exception as exc:
                # Clean up any partially opened handles before re-raising.
                self._log_comm("ERR", f"connect_failed: {exc}")
                try:
                    if self._inst is not None:
                        self._inst.close()
                except Exception:
                    pass
                try:
                    if self._rm is not None:
                        self._rm.close()
                except Exception:
                    pass
                self._inst = None
                self._rm = None
                raise PsuCommunicationError(
                    f"connect_failed:{self.resource_name}:{exc}"
                ) from exc

    def close(self) -> None:
        with self._lock:
            if self._inst is not None or self._rm is not None:
                self._log_comm("INFO", f"close resource={self.resource_name}")
            try:
                if self._inst is not None:
                    self._inst.close()
            except Exception:
                logger.debug(
                    "SM15 VISA transport: error closing instrument resource", exc_info=True
                )
            finally:
                self._inst = None
            try:
                if self._rm is not None:
                    self._rm.close()
            except Exception:
                logger.debug(
                    "SM15 VISA transport: error closing resource manager", exc_info=True
                )
            finally:
                self._rm = None
        logger.info("SM15 VISA transport closed resource=%s", self.resource_name)
        self._log_comm("INFO", f"closed resource={self.resource_name}")

    def write(self, command: str) -> None:
        cmd = str(command).strip()
        if not cmd:
            raise PsuProtocolError("empty_command")
        with self._lock:
            if self._inst is None:
                raise PsuCommunicationError("transport_not_connected")
            logger.debug("SM15 TX resource=%s cmd=%s", self.resource_name, _preview_text(cmd))
            self._log_comm("TX", cmd)
            try:
                self._inst.write(cmd)
            except Exception as exc:
                self._log_comm("ERR", f"write_failed: {exc}")
                raise PsuCommunicationError(
                    f"write_failed:{self.resource_name}:cmd={cmd}:{exc}"
                ) from exc

    def query(self, command: str) -> str:
        cmd = str(command).strip()
        if not cmd:
            raise PsuProtocolError("empty_command")
        with self._lock:
            if self._inst is None:
                raise PsuCommunicationError("transport_not_connected")
            logger.debug("SM15 TX resource=%s cmd=%s", self.resource_name, _preview_text(cmd))
            self._log_comm("TX", cmd)
            try:
                response = str(self._inst.query(cmd)).rstrip("\r")
            except Exception as exc:
                self._log_comm("ERR", f"query_failed: {exc}")
                raise PsuCommunicationError(
                    f"query_failed:{self.resource_name}:cmd={cmd}:{exc}"
                ) from exc
        logger.debug(
            "SM15 RX resource=%s cmd=%s value=%s",
            self.resource_name,
            _preview_text(cmd),
            _preview_text(response),
        )
        self._log_comm("RX", _preview_text(response))
        return response


class Sm15Transport:
    """Raw-socket transport kept for testing and custom injection only.

    Production code uses :class:`Sm15VisaTransport`.  This implementation
    may not work with all SM15K firmware versions due to socket I/O
    buffering behaviour.
    """

    def __init__(
        self,
        host: str,
        *,
        port: int = 8462,
        timeout_s: float = 1.0,
        terminator: bytes = b"\n",
    ) -> None:
        self.host = str(host)
        self.port = int(port)
        self.timeout_s = float(timeout_s)
        self.terminator = bytes(terminator)
        self._sock: socket.socket | None = None
        self._lock = threading.RLock()
        self._comm_log: deque[str] = deque(maxlen=200)

    def comm_log_snapshot(self) -> list[str]:
        return list(self._comm_log)

    def _log_comm(self, direction: str, text: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self._comm_log.append(f"{ts} {direction} {text}")

    def _endpoint(self) -> str:
        return f"{self.host}:{self.port}"

    def connect(self) -> None:
        with self._lock:
            if self._sock is not None:
                return
            self._log_comm("INFO", f"connect endpoint={self._endpoint()}")
            logger.info(
                "SM15 socket transport connect endpoint=%s timeout_s=%.2f",
                self._endpoint(),
                self.timeout_s,
            )
            try:
                sock = socket.create_connection((self.host, self.port), timeout=self.timeout_s)
                sock.settimeout(self.timeout_s)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._sock = sock
                logger.info("SM15 socket transport connected endpoint=%s", self._endpoint())
                self._log_comm("INFO", f"connected endpoint={self._endpoint()}")
            except OSError as exc:
                self._sock = None
                self._log_comm("ERR", f"connect_failed: {exc}")
                raise PsuCommunicationError(
                    f"connect_failed:{self.host}:{self.port}:timeout={self.timeout_s}s:{exc}"
                ) from exc

    def close(self) -> None:
        with self._lock:
            if self._sock is not None:
                self._log_comm("INFO", f"close endpoint={self._endpoint()}")
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None
        logger.info("SM15 socket transport closed endpoint=%s", self._endpoint())
        self._log_comm("INFO", f"closed endpoint={self._endpoint()}")

    def write(self, command: str) -> None:
        payload = self._encode_command(command)
        with self._lock:
            if self._sock is None:
                raise PsuCommunicationError("transport_not_connected")
            logger.debug(
                "SM15 TX endpoint=%s cmd=%s", self._endpoint(), _preview_text(command)
            )
            self._log_comm("TX", command)
            try:
                self._sock.sendall(payload)
            except OSError as exc:
                self._log_comm("ERR", f"write_failed: {exc}")
                raise PsuCommunicationError(
                    f"write_failed:{self.host}:{self.port}:cmd={command}:{exc}"
                ) from exc

    def query(self, command: str) -> str:
        payload = self._encode_command(command)
        with self._lock:
            if self._sock is None:
                raise PsuCommunicationError("transport_not_connected")
            logger.debug(
                "SM15 TX endpoint=%s cmd=%s", self._endpoint(), _preview_text(command)
            )
            self._log_comm("TX", command)
            try:
                self._sock.sendall(payload)
                raw = self._recv_line()
            except OSError as exc:
                self._log_comm("ERR", f"query_failed: {exc}")
                raise PsuCommunicationError(
                    f"query_failed:{self.host}:{self.port}:cmd={command}:{exc}"
                ) from exc
        if not raw:
            raise PsuCommunicationError(
                f"empty_response:{self.host}:{self.port}:cmd={command}"
            )
        decoded = raw.decode("ascii", errors="replace").rstrip("\r\n")
        logger.debug(
            "SM15 RX endpoint=%s cmd=%s value=%s",
            self._endpoint(),
            _preview_text(command),
            _preview_text(decoded),
        )
        self._log_comm("RX", _preview_text(decoded))
        return decoded

    def _recv_line(self) -> bytes:
        """Read bytes from the socket until LF or timeout."""
        assert self._sock is not None
        buf = bytearray()
        while True:
            chunk = self._sock.recv(1)
            if not chunk:
                break
            buf += chunk
            if chunk == b"\n":
                break
        return bytes(buf)

    def _encode_command(self, command: str) -> bytes:
        cmd = str(command).strip()
        if not cmd:
            raise PsuProtocolError("empty_command")
        if "\n" in cmd or "\r" in cmd:
            raise PsuProtocolError("command_must_not_contain_linebreaks")
        return cmd.encode("ascii", errors="strict") + self.terminator
