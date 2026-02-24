from __future__ import annotations

import logging
from typing import Any, Dict, List

import numpy as np

from src.core.models import SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin

logger = logging.getLogger(__name__)


@register_plugin("pt_100_current")
class Pt100CurrentPlugin(BaseSignalPlugin):
    """Convert PT100 voltage readout to current using I = V / R."""

    _DEFAULT_RESISTANCE = 1992.7

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Convert PT100 voltage readout to current using I = V / R.",
            "inputs": [
                {"label": "PT100 Voltage", "type": "signal"}
            ],
            "outputs": [
                {"label": "PT100 Current", "type": "signal"}
            ],
            "params": [
                {
                    "name": "resistance_ohms",
                    "type": "float",
                    "default": cls._DEFAULT_RESISTANCE,
                    "label": "Resistance (Ohms)",
                }
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        if not config.get("inputs"):
            raise ValueError("pt_100_current plugin requires one input signal")
        if not config.get("outputs"):
            raise ValueError("pt_100_current plugin requires one output signal")
        self._input_signal = config["inputs"][0]
        self._output_signal = config["outputs"][0]["id"]
        self._resistance = float(self.params.get("resistance_ohms", self._DEFAULT_RESISTANCE))
        if self._resistance <= 0:
            raise ValueError("resistance_ohms must be positive")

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

        current_values = np.asarray(chunk.values, dtype=float) / self._resistance

        output_chunk = self.create_output_chunk(
            values=current_values,
            source_chunk=chunk,
            signal_id=self._output_signal,
            extra_meta={
                "plugin": "pt_100_current",
                "resistance_ohms": self._resistance,
            },
        )
        return [output_chunk]

