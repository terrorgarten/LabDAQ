from __future__ import annotations

import logging
from typing import Any, Dict, List

from src.core.models import SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin

logger = logging.getLogger(__name__)


@register_plugin("scale")
class ScalePlugin(BaseSignalPlugin):
    """Simple scaling plugin: output = input * scale + offset.

    Config params:
        scale: float (default 1.0)
        offset: float (default 0.0)
        output_signal: str - ID for output
    """

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Scale a signal with output = input * scale + offset.",
            "inputs": [
                {"label": "Input Signal", "type": "signal"}
            ],
            "outputs": [
                {"label": "Scaled Output", "type": "signal"}
            ],
            "params": [
                {"name": "scale", "type": "float", "default": 1.0, "label": "Scale"},
                {"name": "offset", "type": "float", "default": 0.0, "label": "Offset"},
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        if not config.get("inputs"):
            raise ValueError("scale plugin requires one input signal")
        if not config.get("outputs"):
            raise ValueError("scale plugin requires one output signal")
        self._input_signal = config["inputs"][0]
        self._output_signal = config["outputs"][0]["id"]
        self._scale = float(self.params.get("scale", 1.0))
        self._offset = float(self.params.get("offset", 0.0))

    @property
    def input_signals(self) -> List[str]:
        return [self._input_signal]

    @property
    def output_signals(self) -> List[str]:
        return [self._output_signal]

    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        chunk = inputs.get(self._input_signal)
        if chunk is None:
            return []

        scaled_values = chunk.values * self._scale + self._offset

        output_chunk = self.create_output_chunk(
            values=scaled_values,
            source_chunk=chunk,
            signal_id=self._output_signal,
            extra_meta={
                "plugin": "scale",
                "scale": self._scale,
                "offset": self._offset,
            },
        )
        return [output_chunk]
