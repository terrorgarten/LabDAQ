"""Base plugin interface and chain runner."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

import numpy as np

from src.core.contracts import DataSource, SampleChunk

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

    def create_output_chunk(
        self,
        values: np.ndarray,
        source_chunk: SampleChunk,
        signal_id: Optional[str] = None,
        extra_meta: Optional[Dict[str, Any]] = None,
    ) -> SampleChunk:
        """Helper to create output chunk from source chunk with new values.

        This simplifies plugin implementations by copying timing and metadata
        from the source chunk while setting new values.

        Args:
            values: The new values array for the output chunk.
            source_chunk: The input chunk to copy timing/mode from.
            signal_id: Output signal ID (defaults to first output_signal).
            extra_meta: Additional metadata to merge with source meta.

        Returns:
            New SampleChunk with the provided values.
        """
        output_id = signal_id or (self.output_signals[0] if self.output_signals else "output")

        meta = {**source_chunk.meta, "derived_from": source_chunk.signal_id}
        if extra_meta:
            meta.update(extra_meta)

        return SampleChunk(
            signal_id=output_id,
            t0=source_chunk.t0,
            dt=source_chunk.dt,
            values=values,
            mode=source_chunk.mode,
            meta=meta,
            rtt_ms=source_chunk.rtt_ms,
            data_source=DataSource.plugin_output(
                plugin_id=self.config.get("id", self.__class__.__name__),
                output_id=output_id,
                upstream_signal_ids=(source_chunk.signal_id,),
            ),
        )

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        """Return a schema describing the plugin's configuration requirements.

        Returns:
            Dict with keys:
                - description: str
                - inputs: List[Dict] (each with 'label', 'type')
                - outputs: List[Dict] (each with 'label', 'type')
                - params: List[Dict] (each with 'name', 'type', 'default', 'label')

        Supported param types:
            - float: Numeric input with decimal precision
            - int: Integer numeric input
            - bool: Checkbox toggle
            - str: Text input field
            - choice: Dropdown selector with predefined options
                For choice type, include 'choices' list:
                [{"value": actual_value, "label": "Display Name"}, ...]
        """
        return {
            "description": cls.__doc__ or "No description available.",
            "inputs": [],  # Default: no specific input requirements (generic list)
            "outputs": [],  # Default: no specific output requirements
            "params": [],  # Default: no parameters
        }
