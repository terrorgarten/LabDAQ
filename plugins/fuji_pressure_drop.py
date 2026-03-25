from __future__ import annotations

from typing import Any, Dict, List

from plugin_sdk.labdaq_plugin_sdk import BaseSignalPlugin, SampleChunk, register_plugin


@register_plugin("fuji_pressure_drop")
class FujiPressureDropPlugin(BaseSignalPlugin):
    """Convert a transmitter voltage to differential pressure for Fuji DPDT devices."""

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Pressure drop: DP = span * ((gain * V) - zero) / span_current",
            "inputs": [{"label": "Measured Voltage", "type": "signal"}],
            "outputs": [{"label": "Pressure Drop", "type": "signal"}],
            "params": [
                {
                    "name": "pressure_span",
                    "type": "float",
                    "default": 1500.0,
                    "label": "Pressure span",
                },
                {
                    "name": "current_gain_ma_per_v",
                    "type": "float",
                    "default": 100.0,
                    "label": "Current gain (mA/V)",
                },
                {
                    "name": "live_zero_ma",
                    "type": "float",
                    "default": 4.0,
                    "label": "Live zero (mA)",
                },
                {
                    "name": "live_span_ma",
                    "type": "float",
                    "default": 16.0,
                    "label": "Live span (mA)",
                },
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        if not config.get("inputs"):
            raise ValueError("fuji_pressure_drop plugin requires one input signal")
        if not config.get("outputs"):
            raise ValueError("fuji_pressure_drop plugin requires one output signal")

        self._input_signal = config["inputs"][0]
        self._output_signal = config["outputs"][0]["id"]
        self._pressure_span = float(self.params.get("pressure_span", 1500.0))
        self._current_gain = float(self.params.get("current_gain_ma_per_v", 100.0))
        self._live_zero = float(self.params.get("live_zero_ma", 4.0))
        self._live_span = float(self.params.get("live_span_ma", 16.0))

        if abs(self._live_span) < 1e-12:
            raise ValueError("live_span_ma must be non-zero")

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

        current_ma = self._current_gain * chunk.values
        pressure_values = self._pressure_span * ((current_ma - self._live_zero) / self._live_span)
        return [
            self.create_output_chunk(
                values=pressure_values,
                source_chunk=chunk,
                signal_id=self._output_signal,
                extra_meta={
                    "plugin": "fuji_pressure_drop",
                    "pressure_span": self._pressure_span,
                    "current_gain_ma_per_v": self._current_gain,
                    "live_zero_ma": self._live_zero,
                    "live_span_ma": self._live_span,
                },
            )
        ]
