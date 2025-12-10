"""Base plugin interface and chain runner."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, List

from src.core.models import SampleChunk

logger = logging.getLogger(__name__)


class BaseSignalPlugin(ABC):
    """Abstract base for signal processing plugins.

    Plugins can transform batches, emit multiple outputs, or combine signals.
    Subclasses should be decorated with @register_plugin for auto-discovery.

    All plugins run in dedicated PluginWorker threads to avoid blocking acquisition.
    """

    def __init__(self, config: Dict[str, Any]) -> None:
        """Initialize with configuration dictionary (params from YAML)."""
        self.config = config
        self.params = config.get("params", {})

    @abstractmethod
    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        """Transform input chunk(s) and return one or more output chunks.

        Args:
            inputs: dict mapping input signal IDs to their latest chunks.

        Returns:
            List of output chunks (can have new signal_ids).

        Note:
            This method should be fast and non-blocking. Heavy computation
            should be optimized (e.g., using numpy vectorization).
        """
        pass

    @property
    @abstractmethod
    def input_signals(self) -> List[str]:
        """Return list of input signal IDs this plugin requires."""
        pass

    @property
    @abstractmethod
    def output_signals(self) -> List[str]:
        """Return list of output signal IDs this plugin produces."""
        pass

