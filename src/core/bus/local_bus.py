from __future__ import annotations

import queue
import threading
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


class LocalBus(AbstractBus):
    """
    Single-process bus implementation using threads and queues.

    - Each subscription has its own worker thread and queue.
    - publish() enqueues messages to all matching subscriptions.
    """

    def __init__(self) -> None:
        self._subs: List[_LocalSubscriptionState] = []
        self._lock = threading.Lock()
        self._closed = False

    def publish(self, topic: str, message: Any) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("Bus is closed")
            subs = list(self._subs)

        for state in subs:
            if not state.active:
                continue
            if topic.startswith(state.topic_prefix):
                # queue item is (topic, message)
                try:
                    state.queue.put((topic, message), block=False)
                except queue.Full:
                    # In MVP: drop if subscriber is too slow. Later this could log or backpressure.
                    # TODO
                    pass

    def subscribe(
            self,
            topic_prefix: str,
            handler: Callable[[str, Any], None],
    ) -> Subscription:
        with self._lock:
            if self._closed:
                raise RuntimeError("Bus is closed")

            q: "queue.Queue[tuple[str, Any] | None]" = queue.Queue(maxsize=1000)

            def worker_loop() -> None:
                while True:
                    item = q.get()
                    if item is None:
                        break
                    topic, msg = item
                    handler(topic, msg)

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

        # Stop all workers
        for state in subs:
            if state.active:
                try:
                    state.queue.put(None, block=False)
                except queue.Full:
                    state.queue.put(None)
        for state in subs:
            state.thread.join(timeout=1.0)

    def _unsubscribe(self, state: _LocalSubscriptionState) -> None:
        with self._lock:
            if state not in self._subs and not state.active:
                return
            if state in self._subs:
                self._subs.remove(state)
            state.active = False
        # send sentinel to stop worker thread
        state.queue.put(None)
        state.thread.join(timeout=1.0)
