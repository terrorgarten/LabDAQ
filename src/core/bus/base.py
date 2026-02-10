from __future__ import annotations

import abc
from typing import Any, Callable, Protocol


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
        topic: str,
        callback: Callable[[str, Any], None],
        queue_size: int | None = None,
    ) -> Subscription:
        """Subscribe to topics matching a prefix.

        Args:
            topic: Topic prefix to match
            callback: Handler function called for matching messages
            queue_size: Optional override for subscriber queue size

        Returns:
            Subscription object that can be used to unsubscribe
        """
        ...

    @abc.abstractmethod
    def close(self) -> None:
        """Close the bus and release resources."""
        ...
