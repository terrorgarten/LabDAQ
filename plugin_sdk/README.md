# LabDAQ Plugin SDK

This folder is the detached SDK for writing LabDAQ plugins outside the repository.

## Intended Workflow

1. Download the built LabDAQ application.
2. Download this `plugin_sdk` folder.
3. Create your plugin as a single `.py` file using `labdaq_plugin_sdk.py`.
4. Verify it locally with `verify_plugin.py`.
5. Copy the plugin file into the application's `plugins` folder.
6. Start LabDAQ. The plugin type will appear automatically.

## Files In This Folder

- `labdaq_plugin_sdk.py`: Standalone SDK module that plugin files import.
- `verify_plugin.py`: CLI verifier for one plugin file or a whole folder.
- `verify_plugin.bat`: Windows convenience wrapper for the verifier.
- `example_plugin.py`: Minimal working example.
- `AGENTS.md`: Copy-paste context for conversational AI tools.

## Import Line

Use this exact import in plugin files:

```python
from labdaq_plugin_sdk import BaseSignalPlugin, register_plugin
```

## Verify A Plugin

Verify one file:

```bash
python verify_plugin.py my_plugin.py
```

Verify all plugin files in a folder:

```bash
python verify_plugin.py .
```

On Windows you can also use:

```bat
verify_plugin.bat my_plugin.py
```

## What The Verifier Checks

- The plugin file imports successfully.
- At least one plugin class is registered with `@register_plugin(...)`.
- `describe()` returns the expected schema shape.
- The plugin class can be instantiated from that schema.
- `input_signals` and `output_signals` return valid signal ID lists.

## Plugin Rules

Your plugin file should:

1. Register exactly the public plugin type with `@register_plugin("your_type")`.
2. Return a UI schema from `describe()`.
3. Expose `input_signals`.
4. Expose `output_signals`.
5. Implement `process(inputs)`.

## Minimal Example

```python
from labdaq_plugin_sdk import BaseSignalPlugin, register_plugin


@register_plugin("my_scale")
class MyScalePlugin(BaseSignalPlugin):
    @classmethod
    def describe(cls):
        return {
            "description": "Scale one signal by factor and offset.",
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
                extra_meta={"plugin": "my_scale", "factor": factor, "offset": offset},
            )
        ]
```

## After Verification

Copy the `.py` file into the deployed application's `plugins` folder:

```text
labdaq/
  labdaq.exe
  labdaq-cli.exe
  plugins/
    my_scale.py
```

LabDAQ will load it from there automatically.
