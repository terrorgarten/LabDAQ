"""Compatibility export module for configuration dialogs.

This keeps existing imports stable while dialog implementations live in
smaller per-dialog modules.
"""

from __future__ import annotations

from src.ui.device_config_dialog import DeviceConfigDialog
from src.ui.plot_config_dialog import PlotConfigDialog
from src.ui.plot_group_dialog import PlotGroupDialog
from src.ui.plugin_config_dialog import PluginConfigDialog
from src.ui.signal_config_dialog import SignalConfigDialog

__all__ = [
    "SignalConfigDialog",
    "DeviceConfigDialog",
    "PlotConfigDialog",
    "PluginConfigDialog",
    "PlotGroupDialog",
]
