from __future__ import annotations

import logging
from typing import Any, Dict, List

from src.core.models import SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin

logger = logging.getLogger(__name__)


@register_plugin("shunt_current")
class ShuntCurrentPlugin(BaseSignalPlugin):
    """Convert shunt voltage to current using Ohm's law (I = V / R).

    Config params:
        resistance_ohms: float - shunt resistance in ohms
        output_signal: str - ID for the output current signal
    """

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Convert shunt voltage to current using Ohm's law (I = V / R).",
            "inputs": [{"label": "Voltage Input", "type": "signal"}],
            "outputs": [{"label": "Current Output", "type": "signal"}],
            "params": [
                {
                    "name": "resistance_ohms",
                    "type": "float",
                    "default": 0.001,
                    "label": "Resistance (Ohms)",
                }
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        self._input_signal = config["inputs"][0]
        self._output_signal = config["outputs"][0]["id"]
        self._resistance = float(self.params.get("resistance_ohms", 0.001))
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

        # I = V / R
        current_values = chunk.values / self._resistance

        output_chunk = SampleChunk(
            signal_id=self._output_signal,
            t0=chunk.t0,
            dt=chunk.dt,
            values=current_values,
            mode=chunk.mode,
            meta={
                **chunk.meta,
                "derived_from": chunk.signal_id,
                "resistance_ohms": self._resistance,
            },
            rtt_ms=chunk.rtt_ms,
        )
        return [output_chunk]
