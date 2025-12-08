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


class PluginChain:
    """Chain multiple signal processing plugins together."""

    def __init__(self, plugins: list[BaseSignalPlugin]):
        self.plugins = plugins

    def list_plugins(self) -> list[str]:
        """List the names of the plugins in the chain."""
        return [plugin.__class__.__name__ for plugin in self.plugins]

    def process(self, sample_chunk: SampleChunk) -> SampleChunk:
        """Process the input chunk through the plugin chain sequentially."""
        chunk = sample_chunk
        for plugin in self.plugins:
            chunk = plugin.process(chunk)
        return chunk
