from __future__ import annotations

from typing import Any, Dict, List

from plugin_sdk.labdaq_plugin_sdk import BaseSignalPlugin, SampleChunk, register_plugin


@register_plugin("level_gauge")
class LevelGaugePlugin(BaseSignalPlugin):
    """Convert measured resistance to liquid level for a cryogenic level gauge."""

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Level gauge: L = Lsensor * (1 - Rmeas / Rnc) + C",
            "inputs": [{"label": "Measured Resistance", "type": "signal"}],
            "outputs": [{"label": "Gauge Level", "type": "signal"}],
            "params": [
                {
                    "name": "sensor_length_m",
                    "type": "float",
                    "default": 1.0,
                    "label": "Sensor length Lsensor (m)",
                },
                {
                    "name": "reference_resistance_ohm",
                    "type": "float",
                    "default": 100.0,
                    "label": "Reference resistance Rnc (ohm)",
                },
                {
                    "name": "offset_m",
                    "type": "float",
                    "default": 0.0,
                    "label": "Offset C (m)",
                },
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        if not config.get("inputs"):
            raise ValueError("level_gauge plugin requires one input signal")
        if not config.get("outputs"):
            raise ValueError("level_gauge plugin requires one output signal")

        self._input_signal = config["inputs"][0]
        self._output_signal = config["outputs"][0]["id"]
        self._sensor_length = float(self.params.get("sensor_length_m", 1.0))
        self._reference_resistance = float(self.params.get("reference_resistance_ohm", 100.0))
        self._offset = float(self.params.get("offset_m", 0.0))

        if abs(self._reference_resistance) < 1e-12:
            raise ValueError("reference_resistance_ohm must be non-zero")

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

        level_values = self._sensor_length * (1.0 - (chunk.values / self._reference_resistance)) + self._offset
        return [
            self.create_output_chunk(
                values=level_values,
                source_chunk=chunk,
                signal_id=self._output_signal,
                extra_meta={
                    "plugin": "level_gauge",
                    "sensor_length_m": self._sensor_length,
                    "reference_resistance_ohm": self._reference_resistance,
                    "offset_m": self._offset,
                    "units": "m",
                },
            )
        ]
