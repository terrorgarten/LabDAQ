from __future__ import annotations

import logging
from typing import Optional

from src.core.bus.base import AbstractBus, Subscription
from src.core.models import SampleChunk

from .base import BaseSink

logger = logging.getLogger(__name__)


class LogSink(BaseSink):
    """Logs every SampleChunk it receives."""

    def __init__(self, topic_prefix: str = "data.") -> None:
        self.topic_prefix = topic_prefix
        self._subscription: Optional[Subscription] = None

    def attach(self, bus: AbstractBus) -> None:
        if self._subscription is not None:
            return

        def handler(topic: str, chunk: SampleChunk) -> None:
            logger.info(
                "[LogSink] %s: %s samples mode=%s", topic, len(chunk.values), chunk.mode.value
            )

        self._subscription = bus.subscribe(self.topic_prefix, handler, name="log-sink")

    def detach(self) -> None:
        if self._subscription:
            self._subscription.unsubscribe()
            self._subscription = None
