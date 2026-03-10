from __future__ import annotations

import logging
from typing import Any, Dict, List

import numpy as np

from src.core.models import SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import register_plugin

logger = logging.getLogger(__name__)


@register_plugin("pt100_temp")
class Pt100TempPlugin(BaseSignalPlugin):
    """Convert voltage and current (or fixed current) to Temperature (K) using PT-100 calibration.

    Calculates R = V / I, then applies CERN cryolab calibration for Platinum RTD.
    """

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Convert voltage and current to Temperature (K) using PT-100 calibration.",
            "inputs": [
                {"label": "Voltage Signal", "type": "signal"},
                {"label": "Current Signal (Optional)", "type": "signal"},
            ],
            "outputs": [{"label": "Temperature Output", "type": "signal"}],
            "params": [
                {
                    "name": "fixed_current",
                    "type": "float",
                    "default": 0.001,
                    "label": "Fixed Current (A)",
                },
                {
                    "name": "use_fixed_current",
                    "type": "bool",
                    "default": False,
                    "label": "Use Fixed Current",
                },
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        self._voltage_signal = config["inputs"][0]
        # Current signal is optional in our logic, but config might provide it if selected
        self._current_signal = config["inputs"][1] if len(config["inputs"]) > 1 else None

        self._output_signal = config["outputs"][0]["id"]

        self._fixed_current = float(self.params.get("fixed_current", 0.001))
        self._use_fixed = bool(self.params.get("use_fixed_current", False))

    @property
    def input_signals(self) -> List[str]:
        sigs = [self._voltage_signal]
        if self._current_signal and not self._use_fixed:
            sigs.append(self._current_signal)
        return sigs

    @property
    def output_signals(self) -> List[str]:
        return [self._output_signal]

    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        v_chunk = inputs.get(self._voltage_signal)
        if v_chunk is None:
            return []

        # Determine Current
        if self._use_fixed:
            current_vals = np.full_like(v_chunk.values, self._fixed_current)
            v_chunk_vals = v_chunk.values
        else:
            if not self._current_signal:
                return []

            i_chunk = inputs.get(self._current_signal)
            if i_chunk is None:
                return []

            # Simple length check alignment
            if i_chunk.values.size != v_chunk.values.size:
                n = min(v_chunk.values.size, i_chunk.values.size)
                current_vals = i_chunk.values[:n]
                v_chunk_vals = v_chunk.values[:n]
            else:
                current_vals = i_chunk.values
                v_chunk_vals = v_chunk.values

        # Avoid division by zero
        valid_mask = np.abs(current_vals) > 1e-9

        # Calculate Resistance where valid: R = V / I
        r_values = np.divide(
            v_chunk_vals, current_vals, where=valid_mask, out=np.full_like(v_chunk_vals, np.nan)
        )

        # Calculate Temperature
        final_values = calculate_pt100_temperature(r_values)

        output_chunk = SampleChunk(
            signal_id=self._output_signal,
            t0=v_chunk.t0,
            dt=v_chunk.dt,
            values=final_values,
            mode=v_chunk.mode,
            meta={**v_chunk.meta, "derived_from": v_chunk.signal_id, "plugin": "pt100_temp"},
            rtt_ms=v_chunk.rtt_ms,
        )
        return [output_chunk]


def calculate_pt100_temperature(r_values: np.ndarray) -> np.ndarray:
    """Calculate temperature from resistance using PT-100 calibration (CERN cryolab)."""
    # Initialize result array with NaNs
    temp_values = np.full_like(r_values, np.nan)

    # Filter valid R range (0.1 to 500 Ohm)
    # Also handle NaNs in input r_values by using np.nan > 0.1 which is False, but explicit check is safer
    r_valid_mask = ~np.isnan(r_values) & (r_values > 0.1) & (r_values < 500.0)

    # Calculate Temperature: T = sum(Kn * (ln(R)^n))
    Kn = np.array([9.35055, 39.4229, -35.1221, 21.4523, -6.1763, 0.849805, -0.0262748])

    valid_r = r_values[r_valid_mask]
    if valid_r.size > 0:
        log_r = np.log(valid_r)
        t_calc = np.zeros_like(valid_r)
        for i in range(7):
            t_calc += Kn[i] * (log_r**i)
        temp_values[r_valid_mask] = t_calc

    # Filter valid T range (1 to 400 K)
    t_valid_mask = (temp_values >= 1.0) & (temp_values <= 400.0)
    final_values = np.where(t_valid_mask, temp_values, np.nan)

    return final_values


@register_plugin("pt100_resistance")
class Pt100ResistancePlugin(BaseSignalPlugin):
    """Convert resistance to Temperature (K) using PT-100 calibration.

    Takes resistance directly as input and applies CERN cryolab calibration for Platinum RTD.
    """

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Convert resistance to Temperature (K) using PT-100 calibration.",
            "inputs": [{"label": "Resistance Signal", "type": "signal"}],
            "outputs": [{"label": "Temperature Output", "type": "signal"}],
            "params": [],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        self._resistance_signal = config["inputs"][0]
        self._output_signal = config["outputs"][0]["id"]

    @property
    def input_signals(self) -> List[str]:
        return [self._resistance_signal]

    @property
    def output_signals(self) -> List[str]:
        return [self._output_signal]

    def process(self, inputs: Dict[str, SampleChunk]) -> List[SampleChunk]:
        r_chunk = inputs.get(self._resistance_signal)
        if r_chunk is None:
            return []

        # Get resistance values
        r_values = r_chunk.values

        # Calculate Temperature
        temp_values = calculate_pt100_temperature(r_values)

        output_chunk = SampleChunk(
            signal_id=self._output_signal,
            t0=r_chunk.t0,
            dt=r_chunk.dt,
            values=temp_values,
            mode=r_chunk.mode,
            meta={**r_chunk.meta, "derived_from": r_chunk.signal_id, "plugin": "pt100_resistance"},
            rtt_ms=r_chunk.rtt_ms,
        )
        return [output_chunk]
