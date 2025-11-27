from __future__ import annotations

from abc import ABC, abstractmethod

from src.core.bus.base import AbstractBus


class BaseSink(ABC):
    """Passive sink that consumes messages from the bus."""

    @abstractmethod
    def attach(self, bus: AbstractBus) -> None:
        """Subscribe to bus topics."""
        ...

    @abstractmethod
    def detach(self) -> None:
        """Unsubscribe and release any resources."""
        ...

