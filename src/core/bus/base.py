from __future__ import annotations

import abc
from typing import Callable, Protocol

from src.core.models import SampleChunk


class Subscription(Protocol):
    def unsubscribe(self) -> None: ...


class AbstractBus(abc.ABC):
    @abc.abstractmethod
    def publish(self, topic: str, payload: SampleChunk) -> None: ...

    @abc.abstractmethod
    def subscribe(self, topic: str, callback: Callable[[str, SampleChunk], None]) -> Subscription: ...

    @abc.abstractmethod
    def close(self) -> None: ...
