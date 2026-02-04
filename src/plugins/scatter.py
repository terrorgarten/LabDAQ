from __future__ import annotations

import logging
from typing import Any, Dict, List

import numpy as np

from src.core.models import ReadMode, SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin

logger = logging.getLogger(__name__)


@register_plugin("voltage_current_scatter")
class VoltageCurrentScatterPlugin(BaseSignalPlugin):
    """Combine voltage and current signals into scatter data for IV curves.

    Config params:
        output_signal: str - ID for the scatter output
        match_tolerance_s: float - max time delta for pairing (default 0.02)
    """

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Combine voltage and current signals into scatter data for IV curves.",
            "inputs": [
                {"label": "Voltage Signal", "type": "signal"},
                {"label": "Current Signal", "type": "signal"}
            ],
            "outputs": [
                {"label": "Scatter Output", "type": "signal"}
            ],
            "params": [
                {"name": "match_tolerance_s", "type": "float", "default": 0.02, "label": "Match Tolerance (s)"}
            ]
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        self._inputs = config["inputs"]
        if len(self._inputs) != 2:
            raise ValueError("voltage_current_scatter requires exactly 2 inputs")
        self._voltage_signal = self._inputs[0]
        self._current_signal = self._inputs[1]
        self._output_signal = config["outputs"][0]["id"]
        self._tolerance = float(self.params.get("match_tolerance_s", 0.02))

        # Mini buffer for temporal alignment
        self._buffer: Dict[str, SampleChunk] = {}

    @property
    def input_signals(self) -> List[str]:
        return self._inputs

    @property
    def output_signals(self) -> List[str]:
        return [self._output_signal]

    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        # Update buffer with latest chunks
        for sig_id, chunk in inputs.items():
            if sig_id in self._inputs:
                self._buffer[sig_id] = chunk

        # Check if we have both signals
        if len(self._buffer) < 2:
            return []

        v_chunk = self._buffer.get(self._voltage_signal)
        i_chunk = self._buffer.get(self._current_signal)

        if v_chunk is None or i_chunk is None:
            return []

        # Extract timestamps
        v_times = self._make_timestamps(v_chunk)
        i_times = self._make_timestamps(i_chunk)

        # OPTIMIZATION: For high-speed data (>100 samples), downsample before matching
        # to avoid O(N²) complexity explosion
        max_match_points = 200
        if v_times.size > max_match_points:
            # Downsample voltage signal
            step_v = max(1, v_times.size // max_match_points)
            v_times = v_times[::step_v]
            v_values = v_chunk.values[::step_v]
        else:
            v_values = v_chunk.values

        if i_times.size > max_match_points:
            # Downsample current signal
            step_i = max(1, i_times.size // max_match_points)
            i_times = i_times[::step_i]
            i_values = i_chunk.values[::step_i]
        else:
            i_values = i_chunk.values

        # Match nearest timestamps within tolerance
        matched_pairs = []
        for i, vt in enumerate(v_times):
            # Find nearest current timestamp
            deltas = np.abs(i_times - vt)
            min_idx = int(np.argmin(deltas))
            if deltas[min_idx] <= self._tolerance:
                # Output format: [timestamp, X (current), Y (voltage)]
                matched_pairs.append((vt, i_values[min_idx], v_values[i]))

        if not matched_pairs:
            return []

        # Build scatter output: [timestamp, current, voltage] rows
        matched_array = np.array(matched_pairs, dtype=float)

        output_chunk = SampleChunk(
            signal_id=self._output_signal,
            t0=matched_array[0, 0],
            dt=None,  # scatter has irregular spacing
            values=matched_array,  # shape (N, 3)
            mode=ReadMode.SINGLE,
            meta={
                "kind": "scatter",
                "columns": ["timestamp", "current", "voltage"],
                "sources": [self._voltage_signal, self._current_signal],
            },
            rtt_ms=None,
        )
        return [output_chunk]

    def _make_timestamps(self, chunk: SampleChunk) -> np.ndarray:
        count = chunk.values.size if chunk.values.ndim == 1 else chunk.values.shape[0]
        if chunk.dt and chunk.dt > 0:
            return chunk.t0 + np.arange(count, dtype=float) * chunk.dt
        return np.full(count, chunk.t0, dtype=float)
