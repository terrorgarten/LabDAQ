from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, List

from .base import AbstractBus, Subscription


@dataclass
class _LocalSubscriptionState:
    topic_prefix: str
    handler: Callable[[str, Any], None]
    queue: "queue.Queue[tuple[str, Any] | None]"
    thread: threading.Thread
    active: bool


class LocalSubscription(Subscription):
    """Concrete subscription for LocalBus."""

    def __init__(self, bus: "LocalBus", state: _LocalSubscriptionState) -> None:
        self._bus = bus
        self._state = state
        self._lock = threading.Lock()
        self._unsubscribed = False

    def unsubscribe(self) -> None:
        with self._lock:
            if self._unsubscribed:
                return
            self._unsubscribed = True
        self._bus._unsubscribe(self._state)


@dataclass(frozen=True)
class BusStats:
    published: int
    enqueued: int
    dropped: int
    subscriber_count: int


class LocalBus(AbstractBus):
    """Single-process bus implementation using threads and queues.

    Each subscription has its own worker thread and queue.
    """

    # Configurable queue size for subscribers - small for UI sinks (mailbox pattern)
    # Larger for CSV sinks that may batch writes
    DEFAULT_QUEUE_SIZE = 500  # Reduced from 1000 for better backpressure

    def __init__(self, default_queue_size: int | None = None) -> None:
        self._subs: List[_LocalSubscriptionState] = []
        self._lock = threading.Lock()
        self._closed = False
        self._published = 0
        self._enqueued = 0
        self._dropped = 0
        self._last_drop_log = 0.0
        self._default_queue_size = default_queue_size or self.DEFAULT_QUEUE_SIZE

    def publish(self, topic: str, message: Any) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("Bus is closed")
            subs = list(self._subs)
            self._published += 1

        for state in subs:
            if not state.active:
                continue
            if topic.startswith(state.topic_prefix):
                try:
                    state.queue.put((topic, message), block=False)
                    with self._lock:
                        self._enqueued += 1
                except queue.Full:
                    now = time.monotonic()
                    with self._lock:
                        self._dropped += 1
                        dropped = self._dropped
                        last_log = self._last_drop_log
                        if now - last_log > 5.0:
                            self._last_drop_log = now

                    if now - last_log > 5.0:
                        import logging

                        logging.getLogger(__name__).warning(
                            "LocalBus dropped messages due to full queue (dropped=%d)",
                            dropped,
                        )

    def subscribe(
            self,
            topic_prefix: str,
            handler: Callable[[str, Any], None],
            queue_size: int | None = None,
    ) -> Subscription:
        with self._lock:
            if self._closed:
                raise RuntimeError("Bus is closed")

            effective_queue_size = queue_size or self._default_queue_size
            q: "queue.Queue[tuple[str, Any] | None]" = queue.Queue(maxsize=effective_queue_size)

            def worker_loop() -> None:
                import logging
                log = logging.getLogger(__name__)
                while True:
                    item = q.get()
                    if item is None:
                        break
                    topic, msg = item
                    try:
                        handler(topic, msg)
                    except Exception:
                        log.exception("LocalBus subscriber handler raised; topic=%s", topic)

            t = threading.Thread(target=worker_loop, daemon=True)
            state = _LocalSubscriptionState(
                topic_prefix=topic_prefix,
                handler=handler,
                queue=q,
                thread=t,
                active=True,
            )
            self._subs.append(state)
            t.start()

        return LocalSubscription(self, state)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            subs = list(self._subs)
            self._subs.clear()

        for state in subs:
            if state.active:
                try:
                    state.queue.put(None, block=False)
                except queue.Full:
                    try:
                        state.queue.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        state.queue.put(None, block=False)
                    except queue.Full:
                        state.queue.put(None, timeout=0.2)
        for state in subs:
            state.thread.join(timeout=1.0)

    def stats(self) -> BusStats:
        with self._lock:
            return BusStats(
                published=self._published,
                enqueued=self._enqueued,
                dropped=self._dropped,
                subscriber_count=len(self._subs),
            )

    def _unsubscribe(self, state: _LocalSubscriptionState) -> None:
        with self._lock:
            if state not in self._subs and not state.active:
                return
            if state in self._subs:
                self._subs.remove(state)
            state.active = False
        try:
            state.queue.put(None, block=False)
        except queue.Full:
            try:
                state.queue.get_nowait()
            except queue.Empty:
                pass
            state.queue.put(None, block=False)
        state.thread.join(timeout=1.0)
