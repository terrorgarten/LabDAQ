from __future__ import annotations

import importlib

from src.ui.configuration import ConfigEditorWidget


def test_main_window_module_imports() -> None:
    importlib.import_module("src.ui.main_window")


def test_configuration_editor_module_imports() -> None:
    importlib.import_module("src.ui.configuration.config_editor")


def test_configuration_editor_default_stream_is_enabled() -> None:
    assert ConfigEditorWidget._default_stream_config()["enabled"] is True
