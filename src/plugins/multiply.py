from __future__ import annotations

import logging
from typing import Any, Dict, List

import numpy as np

from src.core.models import ReadMode, SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin

logger = logging.getLogger(__name__)


@register_plugin("multiply")
class MultiplyPlugin(BaseSignalPlugin):
    """Multiply two signals together (e.g., V * I = P for power calculation)."""

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Multiply two signals together (e.g., V * I = P).",
            "inputs": [
                {"label": "Signal A", "type": "signal"},
                {"label": "Signal B", "type": "signal"},
            ],
            "outputs": [
                {"label": "Product Output", "type": "signal"}
            ],
            "params": [
                {
                    "name": "match_tolerance_s",
                    "type": "float",
                    "default": 0.02,
                    "label": "Match tolerance (s)",
                }
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        self._inputs = config.get("inputs", [])
        if len(self._inputs) != 2:
            raise ValueError("multiply plugin requires exactly 2 inputs")
        if not config.get("outputs"):
            raise ValueError("multiply plugin requires one output signal")
        self._signal_a = self._inputs[0]
        self._signal_b = self._inputs[1]
        self._output_signal = config["outputs"][0]["id"]
        self._tolerance = float(self.params.get("match_tolerance_s", 0.02))
        self._buffer: Dict[str, SampleChunk] = {}

    @property
    def input_signals(self) -> List[str]:
        return self._inputs

    @property
    def output_signals(self) -> List[str]:
        return [self._output_signal]

    def _make_timestamps(self, chunk: SampleChunk) -> np.ndarray:
        count = chunk.values.size if chunk.values.ndim == 1 else chunk.values.shape[0]
        if chunk.dt and chunk.dt > 0:
            return chunk.t0 + np.arange(count, dtype=float) * chunk.dt
        return np.full(count, chunk.t0, dtype=float)

    def _build_output_chunk(
        self,
        source_chunk: SampleChunk,
        values: np.ndarray,
    ) -> SampleChunk:
        return self.create_output_chunk(
            values=values,
            source_chunk=source_chunk,
            signal_id=self._output_signal,
            extra_meta={
                "plugin": "multiply",
                "derived_from": [self._signal_a, self._signal_b],
                "operation": "multiply",
            },
        )

    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        for sig_id, chunk in inputs.items():
            if sig_id in self._inputs:
                self._buffer[sig_id] = chunk

        if len(self._buffer) < 2:
            return []

        chunk_a = self._buffer.get(self._signal_a)
        chunk_b = self._buffer.get(self._signal_b)

        if chunk_a is None or chunk_b is None:
            return []

        times_a = self._make_timestamps(chunk_a)
        times_b = self._make_timestamps(chunk_b)

        max_match_points = 200
        if times_a.size > max_match_points:
            step_a = max(1, times_a.size // max_match_points)
            times_a = times_a[::step_a]
            values_a = chunk_a.values[::step_a]
        else:
            values_a = chunk_a.values

        if times_b.size > max_match_points:
            step_b = max(1, times_b.size // max_match_points)
            times_b = times_b[::step_b]
            values_b = chunk_b.values[::step_b]
        else:
            values_b = chunk_b.values

        matched_values = []

        for i, ta in enumerate(times_a):
            deltas = np.abs(times_b - ta)
            min_idx = int(np.argmin(deltas))
            if deltas[min_idx] <= self._tolerance:
                product = float(values_a[i]) * float(values_b[min_idx])
                matched_values.append(product)

        if not matched_values:
            return []

        output_values = np.array(matched_values, dtype=float)
        output_chunk = self._build_output_chunk(chunk_a, output_values)
        output_chunk.t0 = chunk_a.t0
        output_chunk.dt = chunk_a.dt
        output_chunk.mode = ReadMode.SINGLE
        return [output_chunk]
