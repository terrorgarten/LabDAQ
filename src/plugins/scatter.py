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
    """Combine voltage and current into robust scatter data for IV curves.

    Config params:
        output_signal: str - ID for the scatter output
        match_tolerance_s: float - max |dt| for nearest-neighbor pairing (default 0.02)
        max_buffer_points: int - per-signal pending buffer size cap (default 5000)
    """

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Combine voltage and current into IV scatter points (X=current, Y=voltage).",
            "inputs": [
                {"label": "Voltage Signal", "type": "signal"},
                {"label": "Current Signal", "type": "signal"},
            ],
            "outputs": [{"label": "Scatter Output", "type": "signal"}],
            "params": [
                {
                    "name": "match_tolerance_s",
                    "type": "float",
                    "default": 0.02,
                    "label": "Match Tolerance (s)",
                },
                {
                    "name": "max_buffer_points",
                    "type": "int",
                    "default": 5000,
                    "label": "Max Pending Points Per Signal",
                },
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        self._inputs = config["inputs"]
        if len(self._inputs) != 2:
            raise ValueError("voltage_current_scatter requires exactly 2 inputs")
        self._voltage_signal = self._inputs[0]
        self._current_signal = self._inputs[1]
        self._output_signal = config["outputs"][0]["id"]
        self._tolerance = max(0.0, float(self.params.get("match_tolerance_s", 0.02)))
        self._max_buffer_points = max(1, int(self.params.get("max_buffer_points", 5000)))

        # Rolling sorted buffers for robust asynchronous alignment.
        self._voltage_times = np.array([], dtype=np.float64)
        self._voltage_values = np.array([], dtype=np.float64)
        self._current_times = np.array([], dtype=np.float64)
        self._current_values = np.array([], dtype=np.float64)

    @property
    def input_signals(self) -> List[str]:
        return self._inputs

    @property
    def output_signals(self) -> List[str]:
        return [self._output_signal]

    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        # Add newly arrived samples into per-signal rolling buffers.
        for sig_id, chunk in inputs.items():
            if sig_id == self._voltage_signal:
                self._append_signal_samples(signal="voltage", chunk=chunk)
            elif sig_id == self._current_signal:
                self._append_signal_samples(signal="current", chunk=chunk)

        # Nothing to match yet.
        if self._voltage_times.size == 0 or self._current_times.size == 0:
            self._trim_pending_buffers()
            return []

        matched_array = self._match_pending_samples()
        # Drop points that can no longer match anything from the opposite stream.
        self._trim_stale_by_tolerance()
        self._trim_pending_buffers()

        if matched_array.size == 0:
            return []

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
                "match_method": "nearest_time_one_to_one",
                "match_tolerance_s": self._tolerance,
            },
            rtt_ms=None,
        )
        return [output_chunk]

    def _append_signal_samples(self, signal: str, chunk: SampleChunk) -> None:
        times = self._make_timestamps(chunk)
        values = np.asarray(chunk.values, dtype=np.float64).reshape(-1)
        count = min(times.size, values.size)
        if count <= 0:
            return
        times = times[:count]
        values = values[:count]

        finite_mask = np.isfinite(times) & np.isfinite(values)
        if not np.any(finite_mask):
            return
        times = times[finite_mask]
        values = values[finite_mask]

        if times.size == 0:
            return

        if np.any(np.diff(times) < 0):
            order = np.argsort(times, kind="stable")
            times = times[order]
            values = values[order]

        if signal == "voltage":
            self._voltage_times, self._voltage_values = self._append_sorted(
                self._voltage_times,
                self._voltage_values,
                times,
                values,
            )
        else:
            self._current_times, self._current_values = self._append_sorted(
                self._current_times,
                self._current_values,
                times,
                values,
            )

    @staticmethod
    def _append_sorted(
        existing_times: np.ndarray,
        existing_values: np.ndarray,
        new_times: np.ndarray,
        new_values: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray]:
        if existing_times.size == 0:
            return new_times, new_values
        if new_times.size == 0:
            return existing_times, existing_values

        if new_times[0] >= existing_times[-1]:
            return (
                np.concatenate((existing_times, new_times)),
                np.concatenate((existing_values, new_values)),
            )

        merged_times = np.concatenate((existing_times, new_times))
        merged_values = np.concatenate((existing_values, new_values))
        order = np.argsort(merged_times, kind="stable")
        return merged_times[order], merged_values[order]

    def _match_pending_samples(self) -> np.ndarray:
        v_times = self._voltage_times
        v_values = self._voltage_values
        i_times = self._current_times
        i_values = self._current_values

        if v_times.size == 0 or i_times.size == 0:
            return np.empty((0, 3), dtype=np.float64)

        right_idx = np.searchsorted(i_times, v_times, side="left")
        left_idx = right_idx - 1

        left_ok = left_idx >= 0
        right_ok = right_idx < i_times.size

        left_dt = np.full(v_times.size, np.inf, dtype=np.float64)
        right_dt = np.full(v_times.size, np.inf, dtype=np.float64)
        left_dt[left_ok] = np.abs(v_times[left_ok] - i_times[left_idx[left_ok]])
        right_dt[right_ok] = np.abs(v_times[right_ok] - i_times[right_idx[right_ok]])

        v_left = np.flatnonzero(left_ok & (left_dt <= self._tolerance))
        v_right = np.flatnonzero(right_ok & (right_dt <= self._tolerance))

        if v_left.size == 0 and v_right.size == 0:
            return np.empty((0, 3), dtype=np.float64)

        candidate_v_parts: list[np.ndarray] = []
        candidate_i_parts: list[np.ndarray] = []
        candidate_dt_parts: list[np.ndarray] = []

        if v_left.size:
            candidate_v_parts.append(v_left)
            candidate_i_parts.append(left_idx[v_left])
            candidate_dt_parts.append(left_dt[v_left])
        if v_right.size:
            candidate_v_parts.append(v_right)
            candidate_i_parts.append(right_idx[v_right])
            candidate_dt_parts.append(right_dt[v_right])

        cand_v = np.concatenate(candidate_v_parts)
        cand_i = np.concatenate(candidate_i_parts)
        cand_dt = np.concatenate(candidate_dt_parts)

        if cand_v.size == 0:
            return np.empty((0, 3), dtype=np.float64)

        # Greedy global assignment by smallest |dt| first.
        # Tie-break by newer of the two timestamps for deterministic ordering.
        cand_ts = np.maximum(v_times[cand_v], i_times[cand_i])
        order = np.lexsort((cand_ts, cand_dt))

        used_v = np.zeros(v_times.size, dtype=bool)
        used_i = np.zeros(i_times.size, dtype=bool)
        match_v_idx: list[int] = []
        match_i_idx: list[int] = []

        for pos in order:
            v_idx = int(cand_v[pos])
            i_idx = int(cand_i[pos])
            if used_v[v_idx] or used_i[i_idx]:
                continue
            used_v[v_idx] = True
            used_i[i_idx] = True
            match_v_idx.append(v_idx)
            match_i_idx.append(i_idx)

        if not match_v_idx:
            return np.empty((0, 3), dtype=np.float64)

        matched_v = np.asarray(match_v_idx, dtype=np.int64)
        matched_i = np.asarray(match_i_idx, dtype=np.int64)

        pair_ts = 0.5 * (v_times[matched_v] + i_times[matched_i])
        pair_current = i_values[matched_i]
        pair_voltage = v_values[matched_v]

        matched = np.column_stack((pair_ts, pair_current, pair_voltage))
        time_order = np.argsort(matched[:, 0], kind="stable")
        matched = matched[time_order]

        keep_v = np.ones(v_times.size, dtype=bool)
        keep_i = np.ones(i_times.size, dtype=bool)
        keep_v[matched_v] = False
        keep_i[matched_i] = False
        self._voltage_times = v_times[keep_v]
        self._voltage_values = v_values[keep_v]
        self._current_times = i_times[keep_i]
        self._current_values = i_values[keep_i]

        return matched

    def _trim_stale_by_tolerance(self) -> None:
        if self._voltage_times.size and self._current_times.size:
            min_v_time_to_keep = self._current_times[-1] - self._tolerance
            min_i_time_to_keep = self._voltage_times[-1] - self._tolerance

            keep_v = self._voltage_times >= min_v_time_to_keep
            keep_i = self._current_times >= min_i_time_to_keep
            self._voltage_times = self._voltage_times[keep_v]
            self._voltage_values = self._voltage_values[keep_v]
            self._current_times = self._current_times[keep_i]
            self._current_values = self._current_values[keep_i]

    def _trim_pending_buffers(self) -> None:
        if self._voltage_times.size > self._max_buffer_points:
            self._voltage_times = self._voltage_times[-self._max_buffer_points :]
            self._voltage_values = self._voltage_values[-self._max_buffer_points :]
        if self._current_times.size > self._max_buffer_points:
            self._current_times = self._current_times[-self._max_buffer_points :]
            self._current_values = self._current_values[-self._max_buffer_points :]

    def _make_timestamps(self, chunk: SampleChunk) -> np.ndarray:
        count = chunk.values.size if chunk.values.ndim == 1 else chunk.values.shape[0]
        if chunk.dt and chunk.dt > 0:
            return chunk.t0 + np.arange(count, dtype=float) * chunk.dt
        return np.full(count, chunk.t0, dtype=float)
