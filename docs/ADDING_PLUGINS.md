# Adding Plugins

LabDAQ plugins are normal Python files loaded at runtime from plugin folders. You do not need to rebuild the executable to add or edit a plugin. The built application always has a native plugin library in the top-level `plugins` folder next to the executable, and you can inspect or extend that set from the `Plugin Sources...` dialog in the Plugins tab.

The distribution also ships a detached `plugin_sdk` folder for writing plugins outside the repository. It contains:

- `labdaq_plugin_sdk.py`
- `verify_plugin.py`
- `example_plugin.py`
- `AGENTS.md`

## Basic Workflow

1. Open the installed `plugins` folder next to `labdaq.exe` if you want to edit the shipped plugin library directly, or create a separate folder for your local plugins such as `C:\LabDAQ\plugins-custom`.
2. Add any extra folder to `plugins.search_path` in the config or through the `Plugin Sources...` dialog in the Configuration UI.
3. Write a standalone plugin file using the SDK.
4. Run `python verify_plugin.py your_plugin.py` from the SDK folder.
5. Drop the verified `.py` plugin file into the application `plugins` folder or another configured plugin folder.
6. In the config, add a plugin entry under `plugins.global_plugins` using the plugin type registered by the script.

## Minimal Plugin Example

```python
from labdaq_plugin_sdk import BaseSignalPlugin, register_plugin


@register_plugin("my_plugin")
class MyPlugin(BaseSignalPlugin):
    @classmethod
    def describe(cls):
        return {
            "description": "Multiply one signal by a configurable factor.",
            "inputs": [{"label": "Input Signal", "type": "signal"}],
            "outputs": [{"label": "Output Signal", "type": "signal"}],
            "params": [{"name": "factor", "type": "float", "default": 1.0, "label": "Factor"}],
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
        return [
            self.create_output_chunk(
                values=chunk.values * factor,
                source_chunk=chunk,
                signal_id=self.output_signals[0],
                extra_meta={"plugin": "my_plugin", "factor": factor},
            )
        ]
```

## Required Pieces

- `@register_plugin("...")`: This is the public plugin type used in the config.
- `describe()`: Tells the configuration UI which inputs, outputs, and parameters to show.
- `input_signals`: Returns the configured upstream signal IDs.
- `output_signals`: Returns the configured output signal IDs.
- `process(inputs)`: Receives the latest `SampleChunk` objects and returns a list of output chunks.

## Config Example

```yaml
plugins:
  search_path:
    - C:\LabDAQ\plugins
  global_plugins:
    - id: scaled_temperature
      type: my_plugin
      inputs: [temperature_raw]
      outputs:
        - id: temperature_scaled
      params:
        factor: 2.0
```

## Notes

- Plugin files are trusted Python code and run inside the LabDAQ process.
- Plugins can import `numpy` and the LabDAQ plugin API from `labdaq_plugin_sdk`.
- `plugin_sdk/AGENTS.md` is written so users can paste it into conversational AI tools and ask for a single plugin file.
- If you keep helper modules in the same plugin folder, plugin scripts can import them normally.
- LabDAQ automatically scans the `plugins/` folder next to the executable.
- Built-in plugins included with LabDAQ use the same Python-plugin mechanism as external ones.
