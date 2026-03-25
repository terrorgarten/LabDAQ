from __future__ import annotations

from pathlib import Path

import numpy as np

from src.core.models import ReadMode, SampleChunk
from src.plugins.registry import (
    create_plugin_instance,
    describe_plugin_sources,
    list_registered_plugins,
)


def test_external_plugin_folder_is_loaded_at_runtime(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "runtime_plugins"
    plugin_dir.mkdir()
    (plugin_dir / "double_scale.py").write_text(
        """
from labdaq_plugin_sdk import BaseSignalPlugin, register_plugin


@register_plugin("double_scale")
class DoubleScalePlugin(BaseSignalPlugin):
    @classmethod
    def describe(cls):
        return {
            "description": "Double a signal and add an offset.",
            "inputs": [{"label": "Source", "type": "signal"}],
            "outputs": [{"label": "Result", "type": "signal"}],
            "params": [{"name": "offset", "type": "float", "default": 0.0, "label": "Offset"}],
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
        offset = float(self.params.get("offset", 0.0))
        return [
            self.create_output_chunk(
                values=(chunk.values * 2.0) + offset,
                source_chunk=chunk,
                signal_id=self.output_signals[0],
                extra_meta={"plugin": "double_scale"},
            )
        ]
""".strip(),
        encoding="utf-8",
    )

    assert "double_scale" in list_registered_plugins([str(plugin_dir)])

    source_infos = describe_plugin_sources([str(plugin_dir)])
    custom_info = next(info for info in source_infos if info.path == plugin_dir)
    assert custom_info.exists is True
    assert "double_scale" in custom_info.plugin_types

    plugin = create_plugin_instance(
        "double_scale",
        {
            "id": "double_1",
            "type": "double_scale",
            "inputs": ["raw_signal"],
            "outputs": [{"id": "derived_signal", "kind": "time_series"}],
            "params": {"offset": 0.5},
        },
        search_paths=[str(plugin_dir)],
    )
    chunk = SampleChunk(
        signal_id="raw_signal",
        t0=1.0,
        dt=0.5,
        values=np.asarray([1.0, 2.0, 3.0]),
        mode=ReadMode.BUFFERED,
        meta={"source": "test"},
    )

    outputs = plugin.process({"raw_signal": chunk})

    assert len(outputs) == 1
    out = outputs[0]
    np.testing.assert_allclose(out.values, np.asarray([2.5, 4.5, 6.5]))
    assert out.signal_id == "derived_signal"
    assert out.meta["plugin"] == "double_scale"
    assert out.meta["derived_from"] == "raw_signal"
