from __future__ import annotations

import abc
from typing import Any, Callable, Iterable, Protocol


class Subscription(Protocol):
    def unsubscribe(self) -> None: ...


class AbstractBus(abc.ABC):
    """Abstract message bus for publishing and subscribing to data streams.

    The bus is type-agnostic for payloads to support both SampleChunk and SampleBatch,
    as well as other message types. Type checking happens at the handler level.
    """

    @abc.abstractmethod
    def publish(self, topic: str, payload: Any) -> None:
        """Publish a message to a topic."""
        ...

    @abc.abstractmethod
    def subscribe(
        self,
        topic: str | Iterable[str],
        callback: Callable[[str, Any], None],
        queue_size: int | None = None,
        drop_if_full: bool = True,
        name: str | None = None,
    ) -> Subscription:
        """Subscribe to topics matching a prefix.

        Args:
            topic: Topic prefix or prefixes to match
            callback: Handler function called for matching messages
            queue_size: Optional override for subscriber queue size
            drop_if_full: When True, messages may be dropped under backpressure.
                When False, publishers block until the subscriber queue has room.
            name: Optional subscriber label used in diagnostics/metrics.

        Returns:
            Subscription object that can be used to unsubscribe
        """
        ...

    @abc.abstractmethod
    def close(self) -> None:
        """Close the bus and release resources."""
        ...
