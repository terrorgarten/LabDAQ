from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, List

from .base import AbstractBus, Subscription


@dataclass
class _LocalSubscriptionState:
    name: str
    topic_prefixes: tuple[str, ...]
    handler: Callable[[str, Any], None]
    queue: "queue.Queue[tuple[str, Any] | None]"
    thread: threading.Thread
    active: bool
    drop_if_full: bool
    matched: int = 0
    enqueued: int = 0
    dropped: int = 0
    blocked_puts: int = 0
    max_queue_depth: int = 0


@dataclass(frozen=True)
class SubscriberStats:
    name: str
    topic_prefixes: tuple[str, ...]
    drop_if_full: bool
    queue_size: int
    queue_capacity: int
    matched: int
    enqueued: int
    dropped: int
    blocked_puts: int
    max_queue_depth: int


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
    reliable_published: int
    enqueued: int
    dropped: int
    subscriber_count: int
    subscribers: tuple[SubscriberStats, ...] = ()


class LocalBus(AbstractBus):
    """Single-process bus implementation using threads and queues.

    Each subscription has its own worker thread and queue.
    """

    # Configurable queue size for internal subscribers. Small queues keep UI-style
    # observers responsive; larger queues help batch-oriented internal processors.
    DEFAULT_QUEUE_SIZE = 500  # Reduced from 1000 for better backpressure

    def __init__(self, default_queue_size: int | None = None) -> None:
        self._subs: List[_LocalSubscriptionState] = []
        self._lock = threading.Lock()
        self._closed = False
        self._published = 0
        self._reliable_published = 0
        self._enqueued = 0
        self._dropped = 0
        self._last_drop_log = 0.0
        self._default_queue_size = default_queue_size or self.DEFAULT_QUEUE_SIZE
        self._next_subscriber_id = 1

    def publish(self, topic: str, message: Any) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("Bus is closed")
            subs = list(self._subs)
            self._published += 1

        delivered_to_all_reliable = True
        for state in subs:
            if not state.active:
                continue
            if not self._topic_matches(state, topic):
                continue
            self._record_match(state)
            delivered = self._enqueue_message(state, topic, message)
            if delivered:
                self._record_enqueue(state)
                continue
            if state.drop_if_full:
                self._record_drop(state)
                continue
            delivered_to_all_reliable = False

        if delivered_to_all_reliable:
            with self._lock:
                self._reliable_published += 1

    def subscribe(
        self,
        topic_prefix: str | Iterable[str],
        handler: Callable[[str, Any], None],
        queue_size: int | None = None,
        drop_if_full: bool = True,
        name: str | None = None,
    ) -> Subscription:
        with self._lock:
            if self._closed:
                raise RuntimeError("Bus is closed")

            effective_queue_size = queue_size or self._default_queue_size
            topic_prefixes = self._normalize_topic_prefixes(topic_prefix)
            q: "queue.Queue[tuple[str, Any] | None]" = queue.Queue(maxsize=effective_queue_size)
            subscriber_id = self._next_subscriber_id
            self._next_subscriber_id += 1
            subscriber_name = str(name).strip() if name else f"subscriber-{subscriber_id}"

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
                name=subscriber_name,
                topic_prefixes=topic_prefixes,
                handler=handler,
                queue=q,
                thread=t,
                active=True,
                drop_if_full=bool(drop_if_full),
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
            subs = list(self._subs)
            return BusStats(
                published=self._published,
                reliable_published=self._reliable_published,
                enqueued=self._enqueued,
                dropped=self._dropped,
                subscriber_count=len(self._subs),
                subscribers=tuple(self._snapshot_subscriber_stats(subs)),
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

    @staticmethod
    def _normalize_topic_prefixes(topic_prefix: str | Iterable[str]) -> tuple[str, ...]:
        if isinstance(topic_prefix, str):
            prefixes = (topic_prefix,)
        else:
            prefixes = tuple(str(item) for item in topic_prefix)
        cleaned = tuple(prefix for prefix in prefixes if prefix)
        if not cleaned:
            raise ValueError("At least one non-empty topic prefix is required")
        return cleaned

    @staticmethod
    def _topic_matches(state: _LocalSubscriptionState, topic: str) -> bool:
        return any(topic.startswith(prefix) for prefix in state.topic_prefixes)

    def _enqueue_message(
        self,
        state: _LocalSubscriptionState,
        topic: str,
        message: Any,
    ) -> bool:
        while state.active:
            try:
                if state.drop_if_full:
                    state.queue.put((topic, message), block=False)
                else:
                    state.queue.put((topic, message), timeout=0.1)
                return True
            except queue.Full:
                if state.drop_if_full:
                    return False
                self._record_blocked_put(state)
                with self._lock:
                    if self._closed:
                        return False
        return False

    def _record_drop(self, state: _LocalSubscriptionState) -> None:
        now = time.monotonic()
        with self._lock:
            self._dropped += 1
            state.dropped += 1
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

    def _record_match(self, state: _LocalSubscriptionState) -> None:
        with self._lock:
            state.matched += 1

    def _record_enqueue(self, state: _LocalSubscriptionState) -> None:
        queue_depth = self._safe_qsize(state.queue)
        with self._lock:
            self._enqueued += 1
            state.enqueued += 1
            if queue_depth > state.max_queue_depth:
                state.max_queue_depth = queue_depth

    def _record_blocked_put(self, state: _LocalSubscriptionState) -> None:
        with self._lock:
            state.blocked_puts += 1

    @staticmethod
    def _safe_qsize(q: "queue.Queue[tuple[str, Any] | None]") -> int:
        try:
            return int(q.qsize())
        except Exception:
            return 0

    def _snapshot_subscriber_stats(
        self,
        subs: Iterable[_LocalSubscriptionState],
    ) -> list[SubscriberStats]:
        snapshots: list[SubscriberStats] = []
        for state in subs:
            snapshots.append(
                SubscriberStats(
                    name=state.name,
                    topic_prefixes=state.topic_prefixes,
                    drop_if_full=state.drop_if_full,
                    queue_size=self._safe_qsize(state.queue),
                    queue_capacity=int(state.queue.maxsize),
                    matched=state.matched,
                    enqueued=state.enqueued,
                    dropped=state.dropped,
                    blocked_puts=state.blocked_puts,
                    max_queue_depth=state.max_queue_depth,
                )
            )
        return snapshots
