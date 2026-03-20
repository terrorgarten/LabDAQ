from __future__ import annotations

import json
import logging
import threading
from typing import Any, Callable

from src.core.services.common.contracts import (
    SERVICE_OBSERVABILITY_ENDPOINT,
    SERVICE_OBSERVABILITY_INGEST_ENDPOINT,
    SERVICE_WATCHDOG_ENDPOINT,
    ServiceEvent,
    ServiceHeartbeat,
)

logger = logging.getLogger(__name__)


def _topic_payload_frames(topic: str, payload: dict[str, Any]) -> list[bytes]:
    return [
        str(topic).encode("utf-8"),
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8"),
    ]


def _json_payload(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")


class ServiceObservabilityPublisher:
    """Publish service heartbeats/events into the observability ingress socket."""

    def __init__(
        self,
        *,
        endpoint: str = SERVICE_OBSERVABILITY_INGEST_ENDPOINT,
        sndhwm: int = 256,
        linger_ms: int = 0,
    ) -> None:
        self._endpoint = str(endpoint).strip()
        self._sndhwm = max(1, int(sndhwm))
        self._linger_ms = max(0, int(linger_ms))
        self._context: Any | None = None
        self._socket: Any | None = None
        self._available = False

    @property
    def endpoint(self) -> str:
        return self._endpoint

    @property
    def available(self) -> bool:
        return bool(self._available)

    def start(self) -> None:
        if self._socket is not None or not self._endpoint:
            return
        zmq = _resolve_zmq()
        context = zmq.Context()
        socket = context.socket(zmq.PUB)
        try:
            if hasattr(zmq, "SNDHWM"):
                socket.setsockopt(zmq.SNDHWM, self._sndhwm)
            if hasattr(zmq, "LINGER"):
                socket.setsockopt(zmq.LINGER, self._linger_ms)
            socket.connect(self._endpoint)
        except Exception:
            try:
                socket.close()
            finally:
                context.term()
            raise
        self._context = context
        self._socket = socket
        self._available = True

    def publish_heartbeat(self, heartbeat: ServiceHeartbeat) -> bool:
        return self._publish_frames(_topic_payload_frames(heartbeat.topic(), heartbeat.to_payload()))

    def publish_event(self, event: ServiceEvent) -> bool:
        return self._publish_frames(_topic_payload_frames(event.topic(), event.to_payload()))

    def close(self) -> None:
        socket = self._socket
        context = self._context
        self._socket = None
        self._context = None
        self._available = False
        if socket is not None:
            try:
                socket.close()
            except Exception:
                logger.debug("Failed closing service observability socket", exc_info=True)
        if context is not None:
            try:
                context.term()
            except Exception:
                logger.debug("Failed terminating service observability context", exc_info=True)

    def _publish_frames(self, frames: list[bytes]) -> bool:
        socket = self._socket
        if socket is None:
            try:
                self.start()
            except Exception:
                logger.debug("Failed starting service observability publisher", exc_info=True)
                return False
            socket = self._socket
            if socket is None:
                return False
        try:
            socket.send_multipart(frames)
            return True
        except Exception:
            logger.debug("Failed publishing service observability frame", exc_info=True)
            return False


class WatchdogHeartbeatPublisher:
    """Push watchdog-critical service heartbeats to the supervisor collector."""

    def __init__(
        self,
        *,
        endpoint: str = SERVICE_WATCHDOG_ENDPOINT,
        sndhwm: int = 8,
        linger_ms: int = 0,
    ) -> None:
        self._endpoint = str(endpoint).strip()
        self._sndhwm = max(1, int(sndhwm))
        self._linger_ms = max(0, int(linger_ms))
        self._context: Any | None = None
        self._socket: Any | None = None

    @property
    def endpoint(self) -> str:
        return self._endpoint

    def start(self) -> None:
        if self._socket is not None or not self._endpoint:
            return
        zmq = _resolve_zmq()
        context = zmq.Context()
        socket = context.socket(zmq.PUSH)
        try:
            if hasattr(zmq, "SNDHWM"):
                socket.setsockopt(zmq.SNDHWM, self._sndhwm)
            if hasattr(zmq, "LINGER"):
                socket.setsockopt(zmq.LINGER, self._linger_ms)
            socket.connect(self._endpoint)
        except Exception:
            try:
                socket.close()
            finally:
                context.term()
            raise
        self._context = context
        self._socket = socket

    def publish_heartbeat(self, heartbeat: ServiceHeartbeat) -> bool:
        socket = self._socket
        if socket is None:
            try:
                self.start()
            except Exception:
                logger.debug("Failed starting watchdog publisher", exc_info=True)
                return False
            socket = self._socket
            if socket is None:
                return False
        zmq = _resolve_zmq()
        try:
            socket.send(_json_payload(heartbeat.to_payload()), flags=getattr(zmq, "NOBLOCK", 0))
            return True
        except Exception:
            logger.debug("Failed publishing watchdog heartbeat", exc_info=True)
            return False

    def close(self) -> None:
        socket = self._socket
        context = self._context
        self._socket = None
        self._context = None
        if socket is not None:
            try:
                socket.close()
            except Exception:
                logger.debug("Failed closing watchdog socket", exc_info=True)
        if context is not None:
            try:
                context.term()
            except Exception:
                logger.debug("Failed terminating watchdog context", exc_info=True)


class SupervisorObservabilityBroker:
    """Relay-free transport proxy between service publishers and subscribers."""

    def __init__(
        self,
        *,
        ingress_endpoint: str = SERVICE_OBSERVABILITY_INGEST_ENDPOINT,
        egress_endpoint: str = SERVICE_OBSERVABILITY_ENDPOINT,
    ) -> None:
        self._ingress_endpoint = str(ingress_endpoint).strip()
        self._egress_endpoint = str(egress_endpoint).strip()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._context: Any | None = None
        self._xsub: Any | None = None
        self._xpub: Any | None = None

    @property
    def ingress_endpoint(self) -> str:
        return self._ingress_endpoint

    @property
    def egress_endpoint(self) -> str:
        return self._egress_endpoint

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        zmq = _resolve_zmq()
        self._context = zmq.Context()
        self._xsub = self._context.socket(zmq.XSUB)
        self._xpub = self._context.socket(zmq.XPUB)
        if hasattr(zmq, "LINGER"):
            self._xsub.setsockopt(zmq.LINGER, 0)
            self._xpub.setsockopt(zmq.LINGER, 0)
        self._xsub.bind(self._ingress_endpoint)
        self._xpub.bind(self._egress_endpoint)
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="service-observability-broker",
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        if self._xsub is not None:
            try:
                self._xsub.close()
            except Exception:
                logger.debug("Failed closing observability XSUB socket", exc_info=True)
            self._xsub = None
        if self._xpub is not None:
            try:
                self._xpub.close()
            except Exception:
                logger.debug("Failed closing observability XPUB socket", exc_info=True)
            self._xpub = None
        if self._context is not None:
            try:
                self._context.term()
            except Exception:
                logger.debug("Failed terminating observability broker context", exc_info=True)
            self._context = None

    def _run(self) -> None:
        zmq = _resolve_zmq()
        poller = zmq.Poller()
        if self._xsub is not None:
            poller.register(self._xsub, zmq.POLLIN)
        if self._xpub is not None:
            poller.register(self._xpub, zmq.POLLIN)
        while not self._stop_event.is_set():
            try:
                events = dict(poller.poll(100))
            except Exception:
                if self._stop_event.is_set():
                    return
                logger.debug("Observability broker poll failed", exc_info=True)
                continue
            if self._xsub is not None and events.get(self._xsub) == zmq.POLLIN:
                try:
                    self._xpub.send_multipart(self._xsub.recv_multipart())
                except Exception:
                    logger.debug("Observability broker forward failed xsub->xpub", exc_info=True)
            if self._xpub is not None and events.get(self._xpub) == zmq.POLLIN:
                try:
                    self._xsub.send_multipart(self._xpub.recv_multipart())
                except Exception:
                    logger.debug("Observability broker forward failed xpub->xsub", exc_info=True)


class SupervisorWatchdogCollector:
    """Receive watchdog heartbeats from managed services over ZMQ PUSH/PULL."""

    def __init__(
        self,
        *,
        endpoint: str = SERVICE_WATCHDOG_ENDPOINT,
        callback: Callable[[dict[str, Any]], None],
    ) -> None:
        self._endpoint = str(endpoint).strip()
        self._callback = callback
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._context: Any | None = None
        self._socket: Any | None = None

    @property
    def endpoint(self) -> str:
        return self._endpoint

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        zmq = _resolve_zmq()
        self._context = zmq.Context()
        self._socket = self._context.socket(zmq.PULL)
        if hasattr(zmq, "LINGER"):
            self._socket.setsockopt(zmq.LINGER, 0)
        if hasattr(zmq, "RCVTIMEO"):
            self._socket.setsockopt(zmq.RCVTIMEO, 250)
        self._socket.bind(self._endpoint)
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="supervisor-watchdog-collector",
            daemon=True,
        )
        self._thread.start()

    def close(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        if self._socket is not None:
            try:
                self._socket.close()
            except Exception:
                logger.debug("Failed closing watchdog collector socket", exc_info=True)
            self._socket = None
        if self._context is not None:
            try:
                self._context.term()
            except Exception:
                logger.debug("Failed terminating watchdog collector context", exc_info=True)
            self._context = None

    def _run(self) -> None:
        zmq = _resolve_zmq()
        again_exc = getattr(zmq, "Again", None)
        while not self._stop_event.is_set():
            socket = self._socket
            if socket is None:
                return
            try:
                payload = socket.recv()
            except Exception as exc:
                if again_exc is not None and isinstance(exc, again_exc):
                    continue
                if self._stop_event.is_set():
                    return
                logger.debug("Watchdog collector receive failed", exc_info=True)
                continue
            try:
                raw = json.loads(payload.decode("utf-8"))
            except Exception:
                logger.debug("Failed decoding watchdog heartbeat payload", exc_info=True)
                continue
            if not isinstance(raw, dict):
                continue
            try:
                self._callback(raw)
            except Exception:
                logger.debug("Watchdog heartbeat callback failed", exc_info=True)


def publish_watchdog_heartbeat_once(
    endpoint: str,
    heartbeat: ServiceHeartbeat,
    *,
    zmq_module: Any | None = None,
) -> bool:
    zmq = zmq_module or _resolve_zmq()
    context = zmq.Context()
    socket = context.socket(zmq.PUSH)
    try:
        if hasattr(zmq, "LINGER"):
            socket.setsockopt(zmq.LINGER, 0)
        socket.connect(str(endpoint))
        socket.send(_json_payload(heartbeat.to_payload()))
        return True
    except Exception:
        logger.debug("Failed publishing one-shot watchdog heartbeat", exc_info=True)
        return False
    finally:
        try:
            socket.close()
        except Exception:
            pass
        try:
            context.term()
        except Exception:
            pass


def _resolve_zmq() -> Any:
    try:
        import zmq  # type: ignore
    except Exception as exc:  # pragma: no cover
        raise RuntimeError("pyzmq is required for service transport") from exc
    return zmq


SupervisorStatusPublisher = ServiceObservabilityPublisher
