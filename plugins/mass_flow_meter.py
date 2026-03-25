from __future__ import annotations

from typing import Any, Dict, List

from plugin_sdk.labdaq_plugin_sdk import BaseSignalPlugin, SampleChunk, register_plugin


@register_plugin("mass_flow_meter")
class MassFlowMeterPlugin(BaseSignalPlugin):
    """Convert a current signal to mass flow using a configurable live-zero formula."""

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        return {
            "description": "Mass flow: m = ((I - I0) / Ispan) * full_scale / 3600",
            "inputs": [{"label": "Measured Current", "type": "signal"}],
            "outputs": [{"label": "Mass Flow", "type": "signal"}],
            "params": [
                {
                    "name": "live_zero_current_a",
                    "type": "float",
                    "default": 0.004,
                    "label": "Live zero I0 (A)",
                },
                {
                    "name": "live_span_current_a",
                    "type": "float",
                    "default": 0.016,
                    "label": "Live span Ispan (A)",
                },
                {
                    "name": "full_scale_flow_per_hour",
                    "type": "float",
                    "default": 142.0,
                    "label": "Full-scale flow (/h)",
                },
            ],
        }

    def __init__(self, config: Dict[str, Any]) -> None:
        super().__init__(config)
        if not config.get("inputs"):
            raise ValueError("mass_flow_meter plugin requires one input signal")
        if not config.get("outputs"):
            raise ValueError("mass_flow_meter plugin requires one output signal")

        self._input_signal = config["inputs"][0]
        self._output_signal = config["outputs"][0]["id"]
        self._live_zero = float(self.params.get("live_zero_current_a", 0.004))
        self._live_span = float(self.params.get("live_span_current_a", 0.016))
        self._full_scale_per_hour = float(self.params.get("full_scale_flow_per_hour", 142.0))

        if abs(self._live_span) < 1e-12:
            raise ValueError("live_span_current_a must be non-zero")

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

        flow_values = ((chunk.values - self._live_zero) / self._live_span) * (
            self._full_scale_per_hour / 3600.0
        )
        return [
            self.create_output_chunk(
                values=flow_values,
                source_chunk=chunk,
                signal_id=self._output_signal,
                extra_meta={
                    "plugin": "mass_flow_meter",
                    "live_zero_current_a": self._live_zero,
                    "live_span_current_a": self._live_span,
                    "full_scale_flow_per_hour": self._full_scale_per_hour,
                    "units": "per_s",
                },
            )
        ]
