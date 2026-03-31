from __future__ import annotations

import logging
from typing import Any

from src.core.contracts import SampleBatch
from src.core.services.acquisition.runtime.bus import AbstractBus, Subscription
from src.core.services.common.transport import (
    DATA_TOPIC_PREFIX,
    StreamDataEnvelope,
    serialize_stream_envelope,
)

logger = logging.getLogger(__name__)


class ZmqDataStreamPublisher:
    """Process-boundary data publisher bridging LocalBus to ZMQ topics."""

    def __init__(
        self,
        *,
        endpoint: str,
        topic_prefix: str = DATA_TOPIC_PREFIX,
        bind: bool = True,
        sndhwm: int = 1000,
        linger_ms: int = 0,
        subscriber_queue_size: int | None = None,
        zmq_module: Any | None = None,
    ) -> None:
        self.endpoint = str(endpoint).strip()
        self.topic_prefix = str(topic_prefix).strip() or DATA_TOPIC_PREFIX
        self.bind = bool(bind)
        self.sndhwm = max(1, int(sndhwm))
        self.linger_ms = max(0, int(linger_ms))
        self.subscriber_queue_size = (
            max(1, int(subscriber_queue_size)) if subscriber_queue_size is not None else None
        )
        self._zmq_module = zmq_module
        self._context: Any | None = None
        self._socket: Any | None = None
        self._subscription: Subscription | None = None
        self._seq = 0

    def stats(self) -> dict[str, object]:
        return {
            "endpoint": self.endpoint,
            "topic_prefix": self.topic_prefix,
            "bind": self.bind,
            "sndhwm": self.sndhwm,
            "linger_ms": self.linger_ms,
            "published_messages": self._seq,
            "attached": self._subscription is not None and self._socket is not None,
        }

    def attach(self, bus: AbstractBus) -> None:
        if not self.endpoint:
            raise ValueError("ZMQ publisher sink requires a non-empty endpoint")
        zmq = self._resolve_zmq()
        self._context = zmq.Context()
        self._socket = self._context.socket(zmq.PUB)
        self._socket.setsockopt(zmq.SNDHWM, self.sndhwm)
        self._socket.setsockopt(zmq.LINGER, self.linger_ms)
        if self.bind:
            self._socket.bind(self.endpoint)
        else:
            self._socket.connect(self.endpoint)
        queue_size = self.subscriber_queue_size or max(512, self.sndhwm)
        self._subscription = bus.subscribe(
            self.topic_prefix,
            self._handle_batch,
            queue_size=queue_size,
            drop_if_full=True,
            name="zmq-publisher",
        )
        logger.info(
            "ZmqDataStreamPublisher publishing topic_prefix=%s endpoint=%s bind=%s sndhwm=%d",
            self.topic_prefix,
            self.endpoint,
            self.bind,
            self.sndhwm,
        )

    def detach(self) -> None:
        if self._subscription is not None:
            self._subscription.unsubscribe()
            self._subscription = None
        if self._socket is not None:
            try:
                self._socket.close()
            except Exception:
                logger.debug("Failed closing ZMQ publisher socket", exc_info=True)
            self._socket = None
        if self._context is not None:
            try:
                self._context.term()
            except Exception:
                logger.debug("Failed terminating ZMQ context", exc_info=True)
            self._context = None

    def _handle_batch(self, topic: str, batch: SampleBatch) -> None:
        if self._socket is None:
            return
        self._seq += 1
        envelope = StreamDataEnvelope.from_sample_batch(batch, topic=topic)
        envelope = StreamDataEnvelope(
            signal_id=envelope.signal_id,
            topic=envelope.topic,
            t0=envelope.t0,
            dt=envelope.dt,
            values=envelope.values,
            mode=envelope.mode,
            kind=envelope.kind,
            meta=envelope.meta,
            rtt_ms=envelope.rtt_ms,
            data_source=envelope.data_source,
            seq=self._seq,
            schema_version=envelope.schema_version,
        )
        frames = serialize_stream_envelope(envelope)
        try:
            self._socket.send_multipart(frames)
        except Exception:
            logger.exception("Failed publishing ZMQ stream message topic=%s", topic)

    def _resolve_zmq(self) -> Any:
        if self._zmq_module is not None:
            return self._zmq_module
        try:
            import zmq  # type: ignore
        except Exception as exc:  # pragma: no cover - depends on environment
            raise RuntimeError(
                "pyzmq is required when stream.enabled is true. Install dependencies and retry."
            ) from exc
        return zmq
