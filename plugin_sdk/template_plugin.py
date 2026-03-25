from labdaq_plugin_sdk import BaseSignalPlugin, register_plugin


@register_plugin("template_scale")
class TemplateScalePlugin(BaseSignalPlugin):
    """Example plugin that scales one input signal into one output signal."""

    @classmethod
    def describe(cls):
        return {
            "description": "Example plugin that multiplies one signal by a factor and adds an offset.",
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
        values = (chunk.values * factor) + offset

        return [
            self.create_output_chunk(
                values=values,
                source_chunk=chunk,
                signal_id=self.output_signals[0],
                extra_meta={
                    "plugin": "template_scale",
                    "factor": factor,
                    "offset": offset,
                },
            )
        ]
