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
    """Multiply two signals together (e.g., V * I = P for power calculation).

    Config params:
        match_tolerance_s: float - max time delta for pairing (default 0.02)
    """

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        self._inputs = config["inputs"]
        if len(self._inputs) != 2:
            raise ValueError("multiply plugin requires exactly 2 inputs")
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

        # OPTIMIZATION: For high-speed data (>100 samples), downsample before matching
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

        matched_times = []
        matched_values = []

        for i, ta in enumerate(times_a):
            deltas = np.abs(times_b - ta)
            min_idx = int(np.argmin(deltas))
            if deltas[min_idx] <= self._tolerance:
                matched_times.append(ta)
                product = float(values_a[i]) * float(values_b[min_idx])
                matched_values.append(product)

        if not matched_times:
            return []

        output_values = np.array(matched_values, dtype=float)
        output_times = np.array(matched_times, dtype=float)

        if len(output_times) > 1:
            dts = np.diff(output_times)
            dt = float(np.mean(dts)) if np.std(dts) < 0.001 else None
        else:
            dt = None

        output_chunk = SampleChunk(
            signal_id=self._output_signal,
            t0=output_times[0],
            dt=dt,
            values=output_values,
            mode=ReadMode.SINGLE,
            meta={
                "derived_from": [self._signal_a, self._signal_b],
                "operation": "multiply",
            },
            rtt_ms=None,
        )
        return [output_chunk]

    def _make_timestamps(self, chunk: SampleChunk) -> np.ndarray:
        count = chunk.values.size if chunk.values.ndim == 1 else chunk.values.shape[0]
        if chunk.dt and chunk.dt > 0:
            return chunk.t0 + np.arange(count, dtype=float) * chunk.dt
        return np.full(count, chunk.t0, dtype=float)
