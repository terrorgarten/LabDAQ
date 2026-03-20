from __future__ import annotations

import json
import logging
import queue
import threading
from dataclasses import dataclass
from typing import Any

from src.core.services.common.contracts import (
    SERVICE_EVENT_TOPIC_PREFIX,
    SERVICE_OBSERVABILITY_ENDPOINT,
    SERVICE_STATUS_TOPIC_PREFIX,
    ServiceEvent,
    ServiceHeartbeat,
)
from src.core.services.common.runtime import emit_latest_only

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ServiceObservabilityMessage:
    topic: str
    kind: str
    payload: ServiceHeartbeat | ServiceEvent


class ServiceStatusSubscriber:
    def __init__(
        self,
        *,
        endpoint: str = SERVICE_OBSERVABILITY_ENDPOINT,
        queue_size: int = 256,
        subscribe_status: bool = True,
        subscribe_events: bool = True,
        latest_only: bool = True,
        zmq_module: Any | None = None,
    ) -> None:
        self.endpoint = str(endpoint).strip()
        self.message_queue: queue.Queue[ServiceObservabilityMessage] = queue.Queue(
            maxsize=max(8, int(queue_size))
        )
        self._subscribe_status = bool(subscribe_status)
        self._subscribe_events = bool(subscribe_events)
        self._latest_only = bool(latest_only)
        self._zmq_module = zmq_module
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._context: Any | None = None
        self._socket: Any | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        if not self.endpoint:
            raise ValueError("Service status subscriber requires a non-empty endpoint")
        zmq = self._resolve_zmq()
        self._context = zmq.Context()
        self._socket = self._context.socket(zmq.SUB)
        if hasattr(zmq, "RCVHWM"):
            self._socket.setsockopt(zmq.RCVHWM, max(64, self.message_queue.maxsize))
        if hasattr(zmq, "LINGER"):
            self._socket.setsockopt(zmq.LINGER, 0)
        if hasattr(zmq, "RCVTIMEO"):
            self._socket.setsockopt(zmq.RCVTIMEO, 250)
        if self._subscribe_status:
            self._socket.setsockopt(zmq.SUBSCRIBE, SERVICE_STATUS_TOPIC_PREFIX.encode("utf-8"))
        if self._subscribe_events:
            self._socket.setsockopt(zmq.SUBSCRIBE, SERVICE_EVENT_TOPIC_PREFIX.encode("utf-8"))
        self._socket.connect(self.endpoint)
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._receive_loop,
            daemon=True,
            name="service-status-subscriber",
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        if self._socket is not None:
            try:
                self._socket.close()
            except Exception:
                logger.debug("Failed closing service status socket", exc_info=True)
            self._socket = None
        if self._context is not None:
            try:
                self._context.term()
            except Exception:
                logger.debug("Failed terminating service status context", exc_info=True)
            self._context = None

    def _receive_loop(self) -> None:
        zmq = self._resolve_zmq()
        again_exc = getattr(zmq, "Again", None)
        while not self._stop_event.is_set():
            socket = self._socket
            if socket is None:
                return
            try:
                frames = socket.recv_multipart()
            except Exception as exc:
                if again_exc is not None and isinstance(exc, again_exc):
                    continue
                if self._stop_event.is_set():
                    return
                logger.warning("Service status subscriber receive failed: %s", exc)
                continue
            try:
                message = self._decode_frames(frames)
            except Exception as exc:
                logger.warning("Failed decoding service observability payload: %s", exc)
                continue
            if self._latest_only:
                emit_latest_only(self.message_queue, message)
            else:
                try:
                    self.message_queue.put_nowait(message)
                except queue.Full:
                    logger.debug("Dropping service observability message because queue is full")

    def _decode_frames(
        self,
        frames: list[bytes] | tuple[bytes, ...],
    ) -> ServiceObservabilityMessage:
        if len(frames) != 2:
            raise ValueError(f"Expected 2 frames, got {len(frames)}")
        topic = frames[0].decode("utf-8", errors="replace")
        payload_raw = json.loads(frames[1].decode("utf-8"))
        if not isinstance(payload_raw, dict):
            raise ValueError("Service observability payload must be an object")
        if topic.startswith(SERVICE_STATUS_TOPIC_PREFIX):
            return ServiceObservabilityMessage(
                topic=topic,
                kind="heartbeat",
                payload=ServiceHeartbeat.from_payload(payload_raw),
            )
        if topic.startswith(SERVICE_EVENT_TOPIC_PREFIX):
            return ServiceObservabilityMessage(
                topic=topic,
                kind="event",
                payload=ServiceEvent.from_payload(payload_raw),
            )
        raise ValueError(f"Unsupported service observability topic: {topic}")

    def _resolve_zmq(self) -> Any:
        if self._zmq_module is not None:
            return self._zmq_module
        try:
            import zmq  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise RuntimeError("pyzmq is required for service status subscriber") from exc
        return zmq
