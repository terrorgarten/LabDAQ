from __future__ import annotations

import logging
from typing import Any, Dict, List

import numpy as np

from src.core.models import SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin

logger = logging.getLogger(__name__)


@register_plugin("cryofan_rpm")
class CryofanRpmPlugin(BaseSignalPlugin):
    """Convert cryofan voltage readout to RPM using a fixed scale factor."""

    _DEFAULT_SCALE = 5500.0

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Convert cryofan voltage readout to RPM (value * 5500).",
            "inputs": [
                {"label": "Cryofan Voltage", "type": "signal"}
            ],
            "outputs": [
                {"label": "Cryofan RPM", "type": "signal"}
            ],
            "params": [
                {
                    "name": "scale",
                    "type": "float",
                    "default": cls._DEFAULT_SCALE,
                    "label": "Voltage to RPM scale",
                }
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        if not config.get("inputs"):
            raise ValueError("cryofan_rpm plugin requires one input signal")
        if not config.get("outputs"):
            raise ValueError("cryofan_rpm plugin requires one output signal")
        self._input_signal = config["inputs"][0]
        self._output_signal = config["outputs"][0]["id"]
        self._scale = float(self.params.get("scale", self._DEFAULT_SCALE))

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

        values = np.asarray(chunk.values, dtype=float) * self._scale

        output_chunk = self.create_output_chunk(
            values=values,
            source_chunk=chunk,
            signal_id=self._output_signal,
            extra_meta={
                "plugin": "cryofan_rpm",
                "scale": self._scale,
            },
        )
        return [output_chunk]

