from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable


class Subscription(ABC):
    """Handle for a bus subscription."""

    @abstractmethod
    def unsubscribe(self) -> None:
        """Stop receiving messages on this subscription."""
        ...


class AbstractBus(ABC):
    """
    Abstract message bus.

    Semantics:

    - publish(topic, message) sends a message to all subscribers whose
      topic_prefix matches the topic (topic.startswith(topic_prefix)).
    - subscribe(topic_prefix, handler) registers a handler that will be called
      asynchronously as handler(topic, message).
    - subscribe returns a Subscription which can be used to unsubscribe.
    - close() shuts down the bus and all subscriptions. After close(),
      publish() and subscribe() should raise RuntimeError.
    """

    @abstractmethod
    def publish(self, topic: str, message: Any) -> None:
        ...

    @abstractmethod
    def subscribe(
            self,
            topic_prefix: str,
            handler: Callable[[str, Any], None],
    ) -> Subscription:
        ...

    @abstractmethod
    def close(self) -> None:
        ...
