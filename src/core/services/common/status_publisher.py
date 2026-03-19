from __future__ import annotations

import json
import logging
from typing import Any

from src.core.services.common.contracts import (
    SERVICE_EVENT_TOPIC_PREFIX,
    SERVICE_OBSERVABILITY_ENDPOINT,
    SERVICE_STATUS_TOPIC_PREFIX,
    ServiceEvent,
    ServiceHeartbeat,
)

logger = logging.getLogger(__name__)


def _topic_payload_frames(topic: str, payload: dict[str, Any]) -> list[bytes]:
    return [
        str(topic).encode("utf-8"),
        json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8"),
    ]


class SupervisorStatusPublisher:
    """Supervisor-owned PUB socket for service heartbeats and events."""

    def __init__(
        self,
        *,
        endpoint: str = SERVICE_OBSERVABILITY_ENDPOINT,
        bind: bool = True,
        sndhwm: int = 256,
        linger_ms: int = 0,
    ) -> None:
        self._endpoint = str(endpoint)
        self._bind = bool(bind)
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
        if self._socket is not None:
            return
        try:
            import zmq  # type: ignore
        except Exception as exc:  # pragma: no cover - dependency/environment specific
            logger.warning("Supervisor status publisher disabled: pyzmq unavailable (%s)", exc)
            return

        context = zmq.Context()
        socket = context.socket(zmq.PUB)
        try:
            if hasattr(zmq, "SNDHWM"):
                socket.setsockopt(zmq.SNDHWM, self._sndhwm)
            if hasattr(zmq, "LINGER"):
                socket.setsockopt(zmq.LINGER, self._linger_ms)
            if self._bind:
                socket.bind(self._endpoint)
            else:
                socket.connect(self._endpoint)
        except Exception as exc:
            try:
                socket.close()
            finally:
                context.term()
            logger.warning(
                "Supervisor status publisher disabled: failed to open endpoint %s (%s)",
                self._endpoint,
                exc,
            )
            return
        self._context = context
        self._socket = socket
        self._available = True
        logger.info(
            "Supervisor status publisher started endpoint=%s bind=%s topics=%s/%s",
            self._endpoint,
            self._bind,
            SERVICE_STATUS_TOPIC_PREFIX,
            SERVICE_EVENT_TOPIC_PREFIX,
        )

    def publish_heartbeat(self, heartbeat: ServiceHeartbeat) -> None:
        self._publish_frames(_topic_payload_frames(heartbeat.topic(), heartbeat.to_payload()))

    def publish_event(self, event: ServiceEvent) -> None:
        self._publish_frames(_topic_payload_frames(event.topic(), event.to_payload()))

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
                logger.debug("Failed closing supervisor status socket", exc_info=True)
        if context is not None:
            try:
                context.term()
            except Exception:
                logger.debug("Failed terminating supervisor status context", exc_info=True)

    def _publish_frames(self, frames: list[bytes]) -> None:
        socket = self._socket
        if socket is None:
            return
        try:
            socket.send_multipart(frames)
        except Exception:
            logger.debug("Failed publishing service status/event frame", exc_info=True)
