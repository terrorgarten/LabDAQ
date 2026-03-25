# LabDAQ Plugin Authoring Context

Use this file as copy-paste context when asking an AI assistant to generate a LabDAQ plugin.

## Task

Generate exactly one standalone Python plugin file for LabDAQ.

## Output Requirements

- Return only one Python file.
- Do not return explanations before or after the code.
- Do not split code across multiple files.
- Do not use imports from the LabDAQ repository.
- Use only this public SDK import:

```python
from labdaq_plugin_sdk import BaseSignalPlugin, register_plugin
```

## Plugin Contract

The file must define a plugin class decorated like this:

```python
@register_plugin("public_plugin_type")
class MyPlugin(BaseSignalPlugin):
    ...
```

The class must implement:

1. `describe(cls)` returning a dict with keys:
   - `description`: short user-facing text
   - `inputs`: list of input descriptors
   - `outputs`: list of output descriptors
   - `params`: list of parameter descriptors
2. `input_signals` property returning a list of configured input signal IDs
3. `output_signals` property returning a list of configured output signal IDs
4. `process(inputs)` returning a list of output chunks

## UI Schema Format

Example:

```python
{
    "description": "Scale one signal by factor and offset.",
    "inputs": [{"label": "Input Signal", "type": "signal"}],
    "outputs": [{"label": "Output Signal", "type": "signal"}],
    "params": [
        {"name": "factor", "type": "float", "default": 1.0, "label": "Factor"},
        {"name": "offset", "type": "float", "default": 0.0, "label": "Offset"},
    ],
}
```

Supported param types:

- `float`
- `int`
- `bool`
- `str`
- `choice`

For `choice`, use:

```python
{
    "name": "mode",
    "type": "choice",
    "default": "linear",
    "label": "Mode",
    "choices": [
        {"value": "linear", "label": "Linear"},
        {"value": "sqrt", "label": "Square Root"},
    ],
}
```

## Runtime Data Model

`process(inputs)` receives a dict mapping input signal IDs to `SampleChunk` objects.

Useful fields on each chunk:

- `chunk.signal_id`
- `chunk.values`
- `chunk.t0`
- `chunk.dt`
- `chunk.mode`
- `chunk.meta`

Use `self.create_output_chunk(...)` to build outputs.

Example:

```python
return [
    self.create_output_chunk(
        values=new_values,
        source_chunk=chunk,
        signal_id=self.output_signals[0],
        extra_meta={"plugin": "my_plugin"},
    )
]
```

## Implementation Rules

- Keep the plugin in one file.
- Prefer simple, readable Python.
- Avoid external dependencies unless absolutely necessary.
- Treat missing inputs safely by returning `[]`.
- Convert user parameters explicitly, for example `float(self.params.get("factor", 1.0))`.
- Use stable, descriptive plugin type names.
- Keep metadata simple and operator-friendly.

## Response Template

The final response from the AI should be only the Python code for the plugin file.
