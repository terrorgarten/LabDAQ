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

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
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

        output_chunk = SampleChunk(
            signal_id=self._output_signal,
            t0=chunk.t0,
            dt=chunk.dt,
            values=scaled_values,
            mode=chunk.mode,
            meta={
                **chunk.meta,
                "derived_from": chunk.signal_id,
                "scale": self._scale,
                "offset": self._offset,
            },
            rtt_ms=chunk.rtt_ms,
        )
        return [output_chunk]
