"""Example built-in plugins demonstrating single-input and multi-input patterns."""
from __future__ import annotations

import logging
from typing import Any, Dict, List

import numpy as np

from src.core.models import ReadMode, SampleChunk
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


@register_plugin("voltage_current_scatter")
class VoltageCurrentScatterPlugin(BaseSignalPlugin):
    """Combine voltage and current signals into scatter data for IV curves.

    Config params:
        output_signal: str - ID for the scatter output
        match_tolerance_s: float - max time delta for pairing (default 0.02)
    """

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
                matched_pairs.append((vt, v_values[i], i_values[min_idx]))

        if not matched_pairs:
            return []

        # Build scatter output: [timestamp, voltage, current] rows
        matched_array = np.array(matched_pairs, dtype=float)

        output_chunk = SampleChunk(
            signal_id=self._output_signal,
            t0=matched_array[0, 0],
            dt=None,  # scatter has irregular spacing
            values=matched_array,  # shape (N, 3)
            mode=ReadMode.SINGLE,
            meta={
                "kind": "scatter",
                "columns": ["timestamp", "voltage", "current"],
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
            meta={**chunk.meta, "scaled_by": self._scale, "offset_by": self._offset},
            rtt_ms=chunk.rtt_ms,
        )
        return [output_chunk]

