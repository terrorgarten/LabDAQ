from labdaq_plugin_sdk import BaseSignalPlugin, register_plugin


@register_plugin("example_scale")
class ExampleScalePlugin(BaseSignalPlugin):
    @classmethod
    def describe(cls):
        return {
            "description": "Example plugin that scales one signal by a factor and offset.",
            "inputs": [{"label": "Input Signal", "type": "signal"}],
            "outputs": [{"label": "Output Signal", "type": "signal"}],
            "params": [
                {"name": "factor", "type": "float", "default": 1.0, "label": "Factor"},
                {"name": "offset", "type": "float", "default": 0.0, "label": "Offset"},
            ],
        }

    @property
    def input_signals(self):
        return [self.config["inputs"][0]]

    @property
    def output_signals(self):
        return [self.config["outputs"][0]["id"]]

    def process(self, inputs):
        chunk = inputs.get(self.input_signals[0])
        if chunk is None:
            return []
        factor = float(self.params.get("factor", 1.0))
        offset = float(self.params.get("offset", 0.0))
        return [
            self.create_output_chunk(
                values=(chunk.values * factor) + offset,
                source_chunk=chunk,
                signal_id=self.output_signals[0],
                extra_meta={"plugin": "example_scale", "factor": factor, "offset": offset},
            )
        ]

