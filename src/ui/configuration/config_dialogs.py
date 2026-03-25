"""Compatibility export module for configuration dialogs.

This keeps existing imports stable while dialog implementations live in
smaller per-dialog modules.
"""

from __future__ import annotations

from .device_config_dialog import DeviceConfigDialog
from .plot_config_dialog import PlotConfigDialog
from .plot_group_dialog import PlotGroupDialog
from .plugin_config_dialog import PluginConfigDialog
from .plugin_source_dialog import PluginSourceDialog
from .signal_config_dialog import SignalConfigDialog

__all__ = [
    "SignalConfigDialog",
    "DeviceConfigDialog",
    "PlotConfigDialog",
    "PluginConfigDialog",
    "PluginSourceDialog",
    "PlotGroupDialog",
]
