from __future__ import annotations

import copy
import logging
import re
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pyvisa
from PyQt5 import QtCore, QtWidgets

from src.core.config.models import (
    DEFAULT_NOTIFICATION_FROM_ADDR,
    DEFAULT_NOTIFICATION_SMTP_HOST,
    DEFAULT_NOTIFICATION_SMTP_PORT,
    DEFAULT_NOTIFICATION_SMTP_USE_STARTTLS,
)
from src.core.contracts import ReadMode, ReadSettings
from src.drivers.registry import (
    discover_driver_cls,
    get_driver_class,
    get_driver_name,
)
from src.drivers.session.factory import create_session
from src.plugins.registry import describe_plugin_sources, get_default_plugin_dir
from src.ui.common_controls import (
    FormattedDoubleSpinBox,
    FormattedSpinBox,
    create_help_label,
    format_number_with_spaces,
    setup_table_shortcuts,
)
from src.ui.main_window_helpers import _build_default_device_id
from src.ui.theme import configure_table_modern

from .config_dialogs import (
    DeviceConfigDialog,
    PlotConfigDialog,
    PlotGroupDialog,
    PluginConfigDialog,
    PluginSourceDialog,
    SignalConfigDialog,
)
from .config_widgets import (
    CsvConfigWidget,
    DebugUiConfigWidget,
    NotificationsConfigWidget,
)
from .plot_group_dialog import _plot_signature, infer_plot_group_id

logger = logging.getLogger(__name__)


@dataclass
class ReferenceRewriteStats:
    curves_updated: int = 0
    curves_removed: int = 0
    plugin_inputs_updated: int = 0
    plugin_inputs_removed: int = 0


class ConfigEditorWidget(QtWidgets.QWidget):
    config_changed = QtCore.pyqtSignal()
    scan_requested = QtCore.pyqtSignal()

    @staticmethod
    def _default_notifications_config() -> Dict[str, Any]:
        return {
            "enabled": False,
            "recipients": [],
            "cooldown_s": 1800.0,
            "subject_prefix": "[LabDAQ]",
            "events": {
                "acquisition_error": True,
                "acquisition_halted": True,
                "device_stopped_responding": False,
                "device_unable_to_restart": True,
            },
            "smtp": {
                "host": DEFAULT_NOTIFICATION_SMTP_HOST,
                "port": DEFAULT_NOTIFICATION_SMTP_PORT,
                "use_starttls": DEFAULT_NOTIFICATION_SMTP_USE_STARTTLS,
                "username": None,
                "from_addr": DEFAULT_NOTIFICATION_FROM_ADDR,
                "timeout_s": 10.0,
            },
        }

    @staticmethod
    def _default_stream_config() -> Dict[str, Any]:
        return {
            "enabled": True,
            "endpoint": "tcp://127.0.0.1:5556",
            "topic_prefix": "data.",
            "bind": True,
            "sndhwm": 1000,
            "linger_ms": 0,
        }

    @classmethod
    def _normalize_stream_config(
        cls,
        stream_config: Dict[str, Any] | None,
        *,
        csv_enabled: bool,
        ui_enabled: bool,
    ) -> Dict[str, Any]:
        normalized = cls._default_stream_config()
        if isinstance(stream_config, dict):
            normalized.update(copy.deepcopy(stream_config))
        if csv_enabled or ui_enabled:
            normalized["enabled"] = True
            if not str(normalized.get("endpoint") or "").strip():
                normalized["endpoint"] = "tcp://127.0.0.1:5556"
            if not str(normalized.get("topic_prefix") or "").strip():
                normalized["topic_prefix"] = "data."
        return normalized

    def __init__(self):
        super().__init__()
        self.devices: List[Dict[str, Any]] = []
        self.signals: List[Dict[str, Any]] = []
        self.plots: List[Dict[str, Any]] = []
        self.plugins: List[Dict[str, Any]] = []
        self.plugin_search_paths: List[str] = []
        self.config_source_path: Optional[Path] = None
        self.plot_groups: List[Dict[str, Any]] = []  # New: plot groups for multi-window UI
        self._runtime_locked = False
        self.csv_config: Dict[str, Any] = {
            "enabled": True,
            "directory": "data",
            "filename": "labdaq.csv",
            "flush_every": 50,
            "topic_prefix": "data.",
        }
        self.stream_config: Dict[str, Any] = self._default_stream_config()
        self.notifications_config: Dict[str, Any] = self._default_notifications_config()
        self._setup_ui()

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.summary_label = QtWidgets.QLabel()
        self.summary_label.setStyleSheet(
            "padding: 6px 10px; color: #AAB6C8; background-color: #1C2433; border: 1px solid #2E3A51;"
        )
        self.summary_label.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed
        )
        layout.addWidget(self.summary_label)

        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(False)
        layout.addWidget(self.tabs)

        # --- Devices Tab ---
        dev_tab = QtWidgets.QWidget()
        dev_layout = QtWidgets.QVBoxLayout(dev_tab)
        dev_layout.setSpacing(12)
        dev_layout.setContentsMargins(12, 12, 12, 12)

        self.device_table = QtWidgets.QTableWidget()
        self.device_table.setColumnCount(4)
        self.device_table.setHorizontalHeaderLabels(["ID", "Resource", "Driver", "Web IO"])
        self.device_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.device_table.setEditTriggers(
            QtWidgets.QAbstractItemView.NoEditTriggers
        )  # Disable in-place editing
        self.device_table.doubleClicked.connect(self._edit_device)
        configure_table_modern(self.device_table)
        # Set resize modes per column for better UX
        self.device_table.horizontalHeader().setSectionResizeMode(
            0, QtWidgets.QHeaderView.ResizeToContents
        )  # ID
        self.device_table.horizontalHeader().setSectionResizeMode(
            1, QtWidgets.QHeaderView.Stretch
        )  # Resource
        self.device_table.horizontalHeader().setSectionResizeMode(
            2, QtWidgets.QHeaderView.ResizeToContents
        )  # Driver
        self.device_table.horizontalHeader().setSectionResizeMode(
            3, QtWidgets.QHeaderView.Fixed
        )  # Web IO - fixed width
        self.device_table.setColumnWidth(3, 120)  # Set adequate width for "Open Web" button
        # Set uniform row height to accommodate buttons properly
        self.device_table.verticalHeader().setDefaultSectionSize(44)
        dev_layout.addWidget(self.device_table)

        dev_btns = QtWidgets.QHBoxLayout()
        dev_btns.setSpacing(8)
        self.btn_add_dev = QtWidgets.QPushButton("Add Device")
        self.btn_add_dev.clicked.connect(self._add_device)
        self.btn_edit_dev = QtWidgets.QPushButton("Edit Device")
        self.btn_edit_dev.clicked.connect(self._edit_device)
        self.btn_remove_dev = QtWidgets.QPushButton("Remove Device")
        self.btn_remove_dev.clicked.connect(self._remove_device)

        dev_btns.addWidget(self.btn_add_dev)
        dev_btns.addWidget(self.btn_edit_dev)
        dev_btns.addWidget(self.btn_remove_dev)

        self.btn_test_devs = QtWidgets.QPushButton("Test All Devices")
        self.btn_test_devs.clicked.connect(self._test_all_devices)
        dev_btns.addWidget(self.btn_test_devs)

        self.btn_scan = QtWidgets.QPushButton("Scan for Devices")
        self.btn_scan.clicked.connect(self.scan_requested.emit)
        dev_btns.addWidget(self.btn_scan)

        dev_layout.addLayout(dev_btns)

        # Help text at bottom
        dev_help = create_help_label(
            "Configure your measurement devices (DMMs, DAQs, etc.). "
            "Use 'Scan for Devices' to automatically detect VISA resources, or add manually. Lakeshores via Ethernet need to be added manually."
        )
        dev_layout.addWidget(dev_help)

        self.tabs.addTab(dev_tab, "Devices")

        # --- Signals Tab ---
        sig_tab = QtWidgets.QWidget()
        sig_layout = QtWidgets.QVBoxLayout(sig_tab)
        sig_layout.setSpacing(12)
        sig_layout.setContentsMargins(12, 12, 12, 12)

        self.signal_table = QtWidgets.QTableWidget()
        self.signal_table.setColumnCount(8)
        self.signal_table.setHorizontalHeaderLabels(
            ["ID", "Device", "Driver", "Channel", "Read Mode", "Batch", "Rate (Hz)", "Options"]
        )
        self.signal_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.signal_table.setEditTriggers(
            QtWidgets.QAbstractItemView.NoEditTriggers
        )  # Disable in-place editing
        self.signal_table.doubleClicked.connect(self._edit_signal)
        configure_table_modern(self.signal_table)
        self.signal_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeToContents
        )
        self.signal_table.horizontalHeader().setStretchLastSection(True)
        sig_layout.addWidget(self.signal_table)

        sig_btns = QtWidgets.QHBoxLayout()
        sig_btns.setSpacing(8)
        self.btn_add_sig = QtWidgets.QPushButton("Add Signal")
        self.btn_add_sig.clicked.connect(self._add_signal)
        self.btn_edit_sig = QtWidgets.QPushButton("Edit Signal")
        self.btn_edit_sig.clicked.connect(self._edit_signal)
        self.btn_remove_sig = QtWidgets.QPushButton("Remove Signal")
        self.btn_remove_sig.clicked.connect(self._remove_signal)

        sig_btns.addWidget(self.btn_add_sig)
        sig_btns.addWidget(self.btn_edit_sig)
        sig_btns.addWidget(self.btn_remove_sig)

        self.btn_add_all_channels = QtWidgets.QPushButton("Add All Channels")
        self.btn_add_all_channels.clicked.connect(self._add_all_channels)
        sig_btns.addWidget(self.btn_add_all_channels)

        self.btn_test_all = QtWidgets.QPushButton("Test Signals")
        self.btn_test_all.clicked.connect(self._test_all_channels)
        sig_btns.addWidget(self.btn_test_all)

        sig_layout.addLayout(sig_btns)

        # Help text at bottom
        sig_help = create_help_label(
            "Define measurement signals by selecting device channels and configuring measurement parameters. "
            "Use 'Add All Channels' to quickly add all available channels from your devices."
        )
        sig_layout.addWidget(sig_help)

        self.tabs.addTab(sig_tab, "Signals")

        # --- Plugins Tab ---
        plugin_tab = QtWidgets.QWidget()
        plugin_layout = QtWidgets.QVBoxLayout(plugin_tab)
        plugin_layout.setSpacing(12)
        plugin_layout.setContentsMargins(12, 12, 12, 12)

        self.plugin_sources_label = QtWidgets.QLabel()
        self.plugin_sources_label.setWordWrap(True)
        self.plugin_sources_label.setTextFormat(QtCore.Qt.RichText)
        self.plugin_sources_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.plugin_sources_label.setStyleSheet(
            "padding: 8px 12px; color: #D7E0EF; background-color: #252526; border: 1px solid #3E3E42; border-radius: 4px;"
        )
        plugin_layout.addWidget(self.plugin_sources_label)

        self.plugin_table = QtWidgets.QTableWidget()
        self.plugin_table.setColumnCount(3)
        self.plugin_table.setHorizontalHeaderLabels(["Type", "Inputs", "Outputs"])
        self.plugin_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.plugin_table.setEditTriggers(
            QtWidgets.QAbstractItemView.NoEditTriggers
        )  # Disable in-place editing
        self.plugin_table.doubleClicked.connect(self._edit_plugin)
        configure_table_modern(self.plugin_table)
        self.plugin_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeToContents
        )
        self.plugin_table.horizontalHeader().setStretchLastSection(True)
        plugin_layout.addWidget(self.plugin_table)

        plugin_btns = QtWidgets.QHBoxLayout()
        plugin_btns.setSpacing(8)
        self.btn_add_plugin = QtWidgets.QPushButton("Add Plugin")
        self.btn_add_plugin.clicked.connect(self._add_plugin)
        self.btn_edit_plugin = QtWidgets.QPushButton("Edit Plugin")
        self.btn_edit_plugin.clicked.connect(self._edit_plugin)
        self.btn_dup_plugin = QtWidgets.QPushButton("Duplicate Plugin")
        self.btn_dup_plugin.clicked.connect(self._duplicate_plugin)
        self.btn_plugin_sources = QtWidgets.QPushButton("Plugin Sources...")
        self.btn_plugin_sources.clicked.connect(self._open_plugin_sources_dialog)
        self.btn_remove_plugin = QtWidgets.QPushButton("Remove Plugin")
        self.btn_remove_plugin.clicked.connect(self._remove_plugin)

        plugin_btns.addWidget(self.btn_add_plugin)
        plugin_btns.addWidget(self.btn_edit_plugin)
        plugin_btns.addWidget(self.btn_dup_plugin)
        plugin_btns.addWidget(self.btn_remove_plugin)
        plugin_btns.addStretch(1)
        plugin_btns.addWidget(self.btn_plugin_sources)
        plugin_layout.addLayout(plugin_btns)

        self.tabs.addTab(plugin_tab, "Plugins")

        # --- Plots Tab ---
        plot_tab = QtWidgets.QWidget()
        plot_layout = QtWidgets.QVBoxLayout(plot_tab)
        plot_layout.setSpacing(12)
        plot_layout.setContentsMargins(12, 12, 12, 12)

        self.plot_table = QtWidgets.QTableWidget()
        self.plot_table.setColumnCount(4)
        self.plot_table.setHorizontalHeaderLabels(["Title", "X Label", "Y Label", "Signals"])
        self.plot_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.plot_table.setEditTriggers(
            QtWidgets.QAbstractItemView.NoEditTriggers
        )  # Disable in-place editing
        self.plot_table.doubleClicked.connect(self._edit_plot)
        configure_table_modern(self.plot_table)
        self.plot_table.horizontalHeader().setSectionResizeMode(
            0, QtWidgets.QHeaderView.ResizeToContents
        )
        self.plot_table.horizontalHeader().setSectionResizeMode(
            1, QtWidgets.QHeaderView.ResizeToContents
        )
        self.plot_table.horizontalHeader().setSectionResizeMode(
            2, QtWidgets.QHeaderView.ResizeToContents
        )
        self.plot_table.horizontalHeader().setSectionResizeMode(
            3, QtWidgets.QHeaderView.Stretch
        )
        plot_layout.addWidget(self.plot_table)

        plot_btns = QtWidgets.QHBoxLayout()
        plot_btns.setSpacing(8)
        self.btn_add_plot = QtWidgets.QPushButton("Add Plot")
        self.btn_add_plot.clicked.connect(self._add_plot)
        self.btn_edit_plot = QtWidgets.QPushButton("Edit Plot")
        self.btn_edit_plot.clicked.connect(self._edit_plot)
        self.btn_dup_plot = QtWidgets.QPushButton("Duplicate Plot")
        self.btn_dup_plot.clicked.connect(self._duplicate_plot)
        self.btn_remove_plot = QtWidgets.QPushButton("Remove Plot")
        self.btn_remove_plot.clicked.connect(self._remove_plot)

        plot_btns.addWidget(self.btn_add_plot)
        plot_btns.addWidget(self.btn_edit_plot)
        plot_btns.addWidget(self.btn_dup_plot)
        plot_btns.addWidget(self.btn_remove_plot)

        self.btn_auto_plot = QtWidgets.QPushButton("Auto-Generate Plots")
        self.btn_auto_plot.clicked.connect(self._auto_generate_plots)
        plot_btns.addWidget(self.btn_auto_plot)

        plot_layout.addLayout(plot_btns)

        # Global UI Settings - Enhanced for Long Runs
        ui_settings_group = QtWidgets.QGroupBox("Global UI Settings")
        ui_settings_layout = QtWidgets.QFormLayout(ui_settings_group)
        ui_settings_layout.setSpacing(8)

        # Window Size
        self.window_seconds_spin = FormattedSpinBox()
        self.window_seconds_spin.setRange(60, 259200)  # Up to 72 hours
        self.window_seconds_spin.setValue(60)
        self.window_seconds_spin.setSuffix(" s")
        self.window_seconds_spin.setToolTip("Time window displayed in plots (60s to 259200s = 72h)")
        self.window_seconds_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Window Size:", self.window_seconds_spin)

        # Refresh Rate
        self.refresh_hz_spin = FormattedDoubleSpinBox()
        self.refresh_hz_spin.setRange(0.1, 120.0)
        self.refresh_hz_spin.setValue(30)
        self.refresh_hz_spin.setSuffix(" Hz")
        self.refresh_hz_spin.setToolTip(
            "UI update rate. Lower = less CPU (10 Hz recommended for long runs)"
        )
        self.refresh_hz_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Refresh Rate:", self.refresh_hz_spin)

        # Max Points (Storage Buffer)
        self.max_points_spin = FormattedSpinBox()
        self.max_points_spin.setRange(1000, 500000)
        self.max_points_spin.setValue(10000)
        self.max_points_spin.setSingleStep(1000)
        self.max_points_spin.setToolTip(
            "Maximum points stored in memory per signal\n"
            "1000-10000: Short runs (<3h @ 1Hz)\n"
            "10000-100000: Long runs (3-24h @ 1Hz)\n"
            "100000-500000: Very long runs (24-72h @ 1Hz)"
        )
        self.max_points_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Max Points (Storage):", self.max_points_spin)

        # Display Points (Rendering)
        self.display_points_spin = FormattedSpinBox()
        self.display_points_spin.setRange(100, 10000)
        self.display_points_spin.setValue(2000)
        self.display_points_spin.setSingleStep(100)
        self.display_points_spin.setToolTip(
            "Points actually rendered in UI\n"
            "CRITICAL: Keep at 2000 or less for smooth performance\n"
            "Data is automatically decimated from storage buffer"
        )
        self.display_points_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Display Points (Render):", self.display_points_spin)

        # Ingest Decimation
        self.ingest_nth_spin = QtWidgets.QSpinBox()
        self.ingest_nth_spin.setRange(1, 100)
        self.ingest_nth_spin.setValue(1)
        self.ingest_nth_spin.setToolTip(
            "Subsample data on ingestion (every Nth point)\n"
            "1 = Keep all points (default)\n"
            "5-10 = Good for very fast sampling or very long runs\n"
            "Reduces memory usage"
        )
        self.ingest_nth_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Ingest Every Nth:", self.ingest_nth_spin)

        # Queue Size
        self.queue_size_spin = QtWidgets.QSpinBox()
        self.queue_size_spin.setRange(1, 64)
        self.queue_size_spin.setValue(8)
        self.queue_size_spin.setToolTip(
            "Cross-process mailbox depth for UI updates\n"
            "8 = Recommended starting point\n"
            "12-16 = Safer for bursty multi-device runs\n"
            "Use higher values only when the debug metrics show the mailbox hitting its limit"
        )
        self.queue_size_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Queue Size:", self.queue_size_spin)

        # Decimation Mode
        self.decimation_combo = QtWidgets.QComboBox()
        self.decimation_combo.addItem("MinMax (Envelope)", "minmax")
        self.decimation_combo.addItem("LTTB (Best Visual)", "lttb")
        self.decimation_combo.addItem("Average (Smooth)", "average")
        self.decimation_combo.addItem("Nth Point (Fast)", "nth")
        self.decimation_combo.addItem("Raw (No Decimation)", "raw")
        self.decimation_combo.setCurrentIndex(0)  # minmax default
        self.decimation_combo.setToolTip(
            "Decimation algorithm for display:\n"
            "MinMax: Preserves envelope (best for noisy signals)\n"
            "LTTB: Best visual fidelity for smooth data\n"
            "Average: Smooths trends\n"
            "Nth: Simple, fast\n"
            "Raw: No decimation (only for slow signals)"
        )
        self.decimation_combo.currentIndexChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Decimation:", self.decimation_combo)

        # Preset Buttons
        preset_layout = QtWidgets.QHBoxLayout()
        preset_layout.setSpacing(4)

        self.btn_preset_short = QtWidgets.QPushButton("Short Run")
        self.btn_preset_short.setToolTip("1 hour @ 1Hz: window=3600s, max=10k, display=2k")
        self.btn_preset_short.clicked.connect(lambda: self._apply_ui_preset("short"))
        preset_layout.addWidget(self.btn_preset_short)

        self.btn_preset_medium = QtWidgets.QPushButton("Medium Run")
        self.btn_preset_medium.setToolTip("12 hours @ 1Hz: window=43200s, max=50k, display=2k")
        self.btn_preset_medium.clicked.connect(lambda: self._apply_ui_preset("medium"))
        preset_layout.addWidget(self.btn_preset_medium)

        self.btn_preset_long = QtWidgets.QPushButton("Long Run (24h)")
        self.btn_preset_long.setToolTip(
            "Rolling 24h window, indefinite run: refresh=5Hz, ingest_nth=2, queue=8"
        )
        self.btn_preset_long.clicked.connect(lambda: self._apply_ui_preset("long"))
        preset_layout.addWidget(self.btn_preset_long)

        self.btn_preset_verylong = QtWidgets.QPushButton("Very Long (72h)")
        self.btn_preset_verylong.setToolTip(
            "Rolling 72h window, indefinite run: refresh=3Hz, ingest_nth=4, queue=12"
        )
        self.btn_preset_verylong.clicked.connect(lambda: self._apply_ui_preset("verylong"))
        preset_layout.addWidget(self.btn_preset_verylong)

        ui_settings_layout.addRow("Presets:", preset_layout)

        plot_layout.addWidget(ui_settings_group)

        # Help text at bottom
        plot_help = create_help_label(
            "Configure plots for real-time data visualization. Each plot can display multiple signals as curves. "
            "Use 'Auto-Generate Plots' to create a plot for each signal automatically."
        )
        plot_layout.addWidget(plot_help)

        self.tabs.addTab(plot_tab, "Plots")

        # --- Plot Groups Tab ---
        groups_tab = QtWidgets.QWidget()
        groups_layout = QtWidgets.QVBoxLayout(groups_tab)
        groups_layout.setSpacing(12)
        groups_layout.setContentsMargins(12, 12, 12, 12)

        self.groups_table = QtWidgets.QTableWidget()
        self.groups_table.setColumnCount(4)
        self.groups_table.setHorizontalHeaderLabels(["ID", "Name", "Plots", "Enabled"])
        self.groups_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.groups_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.groups_table.doubleClicked.connect(self._edit_group)
        configure_table_modern(self.groups_table)
        self.groups_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeToContents
        )
        self.groups_table.horizontalHeader().setStretchLastSection(True)
        groups_layout.addWidget(self.groups_table)

        groups_btns = QtWidgets.QHBoxLayout()
        groups_btns.setSpacing(8)
        self.btn_add_group = QtWidgets.QPushButton("Add Group")
        self.btn_add_group.clicked.connect(self._add_group)
        self.btn_edit_group = QtWidgets.QPushButton("Edit Group")
        self.btn_edit_group.clicked.connect(self._edit_group)
        self.btn_dup_group = QtWidgets.QPushButton("Duplicate Group")
        self.btn_dup_group.clicked.connect(self._duplicate_group)
        self.btn_remove_group = QtWidgets.QPushButton("Remove Group")
        self.btn_remove_group.clicked.connect(self._remove_group)

        groups_btns.addWidget(self.btn_add_group)
        groups_btns.addWidget(self.btn_edit_group)
        groups_btns.addWidget(self.btn_dup_group)
        groups_btns.addWidget(self.btn_remove_group)

        self.btn_auto_group = QtWidgets.QPushButton("Auto-Group by Device")
        self.btn_auto_group.setToolTip("Automatically create plot groups, one per device")
        self.btn_auto_group.clicked.connect(self._auto_create_groups_by_device)
        groups_btns.addWidget(self.btn_auto_group)

        self.btn_single_group = QtWidgets.QPushButton("Add All Plots to Single Group")
        self.btn_single_group.setToolTip("Create one group with all plots (default behavior)")
        self.btn_single_group.clicked.connect(self._create_single_default_group)
        groups_btns.addWidget(self.btn_single_group)

        self.btn_add_ungrouped = QtWidgets.QPushButton("Add Ungrouped Plots to New Group")
        self.btn_add_ungrouped.setToolTip("Create a new group from plots not currently assigned to any group")
        self.btn_add_ungrouped.clicked.connect(self._add_ungrouped_plots_to_new_group)
        groups_btns.addWidget(self.btn_add_ungrouped)

        groups_layout.addLayout(groups_btns)

        # Help text at bottom
        info_label = create_help_label(
            "Plot Groups allow you to organize plots into separate UI windows, "
            "each running in its own process for better performance."
        )
        groups_layout.addWidget(info_label)

        self.tabs.addTab(groups_tab, "Groups")

        # --- CSV Output Tab ---
        self.csv_widget = CsvConfigWidget(self.csv_config)
        self.tabs.addTab(self.csv_widget, "CSV Output")
        self.csv_widget.enabled_cb.toggled.connect(lambda _: self.config_changed.emit())
        self.csv_widget.dir_edit.textChanged.connect(lambda _: self.config_changed.emit())
        self.csv_widget.file_edit.textChanged.connect(lambda _: self.config_changed.emit())
        self.csv_widget.auto_timestamp_cb.toggled.connect(lambda _: self.config_changed.emit())

        # --- Notifications Tab ---
        self.notifications_widget = NotificationsConfigWidget(self.notifications_config)
        self.notifications_widget.config_changed.connect(lambda: self.config_changed.emit())
        self.tabs.addTab(self.notifications_widget, "Notifications")

        # --- Debug Tab ---
        self.debug_ui_widget = DebugUiConfigWidget({})
        self.debug_ui_widget.config_changed.connect(lambda: self.config_changed.emit())
        self.tabs.addTab(self.debug_ui_widget, "Debug")

        # Setup shortcuts for tables
        setup_table_shortcuts(self.device_table, self._edit_device, self._remove_device)
        setup_table_shortcuts(self.signal_table, self._edit_signal, self._remove_signal)
        setup_table_shortcuts(self.plugin_table, self._edit_plugin, self._remove_plugin)
        setup_table_shortcuts(self.plot_table, self._edit_plot, self._remove_plot)
        setup_table_shortcuts(self.groups_table, self._edit_group, self._remove_group)
        self._bind_selection_state_handlers()
        self._refresh_summary_banner()

    def _bind_selection_state_handlers(self) -> None:
        for table in (
            self.device_table,
            self.signal_table,
            self.plugin_table,
            self.plot_table,
            self.groups_table,
        ):
            table.itemSelectionChanged.connect(self._update_action_buttons_state)
        self._update_action_buttons_state()

    def _refresh_summary_banner(self) -> None:
        channel_signals = len(self.signals)
        plugin_signals = 0
        for plugin in self.plugins:
            outputs = plugin.get("outputs", [])
            if not isinstance(outputs, list):
                continue
            for output in outputs:
                if isinstance(output, dict) and self._normalize_id(output.get("id", "")):
                    plugin_signals += 1
        total_signals = channel_signals + plugin_signals
        self.summary_label.setText(
            "Devices: {devices}  |  Signals:  channels: {channel_signals}  plugins: {plugin_signals}  total: {total_signals}  |  Plugins: {plugins}  |  "
            "Plots: {plots}  |  Groups: {groups}".format(
                devices=len(self.devices),
                channel_signals=channel_signals,
                plugin_signals=plugin_signals,
                total_signals=total_signals,
                plugins=len(self.plugins),
                plots=len(self.plots),
                groups=len(self.plot_groups),
            )
        )

    def _update_action_buttons_state(self) -> None:
        editable = not self._runtime_locked
        has_devices = len(self.devices) > 0
        has_signals = len(self.signals) > 0
        has_plugins = len(self.plugins) > 0
        has_plots = len(self.plots) > 0
        has_dev_selection = self.device_table.currentRow() >= 0
        has_sig_selection = self.signal_table.currentRow() >= 0
        has_plugin_selection = self.plugin_table.currentRow() >= 0
        has_plot_selection = self.plot_table.currentRow() >= 0
        has_group_selection = self.groups_table.currentRow() >= 0

        self.btn_edit_dev.setEnabled(editable and has_dev_selection)
        self.btn_remove_dev.setEnabled(editable and has_dev_selection)
        self.btn_test_devs.setEnabled(editable and has_devices)

        self.btn_edit_sig.setEnabled(editable and has_sig_selection)
        self.btn_remove_sig.setEnabled(editable and has_sig_selection)
        self.btn_add_all_channels.setEnabled(editable and has_devices)
        self.btn_test_all.setEnabled(editable and has_signals)

        self.btn_edit_plugin.setEnabled(editable and has_plugin_selection)
        self.btn_dup_plugin.setEnabled(editable and has_plugin_selection)
        self.btn_remove_plugin.setEnabled(editable and has_plugin_selection)
        self.btn_plugin_sources.setEnabled(True)

        self.btn_edit_plot.setEnabled(editable and has_plot_selection)
        self.btn_dup_plot.setEnabled(editable and has_plot_selection)
        self.btn_remove_plot.setEnabled(editable and has_plot_selection)
        self.btn_auto_plot.setEnabled(editable and (has_signals or has_plugins))

        self.btn_edit_group.setEnabled(editable and has_group_selection)
        self.btn_dup_group.setEnabled(editable and has_group_selection)
        self.btn_remove_group.setEnabled(editable and has_group_selection)
        self.btn_auto_group.setEnabled(editable and has_plots)
        self.btn_single_group.setEnabled(editable and has_plots)

    def set_runtime_locked(self, locked: bool) -> None:
        locked = bool(locked)
        if self._runtime_locked == locked:
            return
        self._runtime_locked = locked
        self._apply_runtime_lock_state()

    def _apply_runtime_lock_state(self) -> None:
        editable = not self._runtime_locked
        controls = [
            self.btn_add_dev,
            self.btn_edit_dev,
            self.btn_remove_dev,
            self.btn_test_devs,
            self.btn_scan,
            self.btn_add_sig,
            self.btn_edit_sig,
            self.btn_remove_sig,
            self.btn_add_all_channels,
            self.btn_test_all,
            self.btn_add_plugin,
            self.btn_edit_plugin,
            self.btn_dup_plugin,
            self.btn_remove_plugin,
            self.btn_add_plot,
            self.btn_edit_plot,
            self.btn_dup_plot,
            self.btn_remove_plot,
            self.btn_auto_plot,
            self.btn_add_group,
            self.btn_edit_group,
            self.btn_dup_group,
            self.btn_remove_group,
            self.btn_auto_group,
            self.btn_single_group,
        ]
        for control in controls:
            control.setEnabled(editable)

        global_controls = [
            self.window_seconds_spin,
            self.refresh_hz_spin,
            self.max_points_spin,
            self.display_points_spin,
            self.ingest_nth_spin,
            self.queue_size_spin,
            self.decimation_combo,
            self.btn_preset_short,
            self.btn_preset_medium,
            self.btn_preset_long,
            self.btn_preset_verylong,
            self.csv_widget,
            self.notifications_widget,
            self.debug_ui_widget,
        ]
        for control in global_controls:
            control.setEnabled(editable)
        self._update_action_buttons_state()

    def _ensure_editable(self) -> bool:
        if not self._runtime_locked:
            return True
        QtWidgets.QMessageBox.warning(
            self,
            "Acquisition Running",
            "Configuration editing is locked while acquisition is active. Stop acquisition to modify configuration.",
        )
        return False

    def _current_global_ui_defaults(self) -> Dict[str, Any]:
        return {
            "refresh_hz": self.refresh_hz_spin.value(),
            "window_seconds": self.window_seconds_spin.value(),
            "max_points": self.max_points_spin.value(),
            "queue_size": self.queue_size_spin.value(),
        }

    @staticmethod
    def _normalize_id(value: str) -> str:
        return str(value or "").strip()

    @staticmethod
    def _dedupe_preserve_order(values: List[str]) -> List[str]:
        seen: set[str] = set()
        deduped: List[str] = []
        for value in values:
            if value in seen:
                continue
            seen.add(value)
            deduped.append(value)
        return deduped

    def _collect_reserved_signal_ids(self, *, exclude_plugin_index: int | None = None) -> set[str]:
        reserved = {self._normalize_id(sig.get("id", "")) for sig in self.signals}
        for idx, plugin in enumerate(self.plugins):
            if exclude_plugin_index is not None and idx == exclude_plugin_index:
                continue
            for output in plugin.get("outputs", []):
                out_id = self._normalize_id(output.get("id", ""))
                if out_id:
                    reserved.add(out_id)
        reserved.discard("")
        return reserved

    def _generate_plugin_id(
        self,
        plugin_type: str,
        *,
        preferred: str | None = None,
        exclude_plugin_index: int | None = None,
    ) -> str:
        existing_ids = {
            self._normalize_id(plugin.get("id", ""))
            for idx, plugin in enumerate(self.plugins)
            if exclude_plugin_index is None or idx != exclude_plugin_index
        }
        existing_ids.discard("")
        preferred_id = self._normalize_id(preferred or "")
        if preferred_id and preferred_id not in existing_ids:
            return preferred_id

        safe_type = re.sub(r"[^a-zA-Z0-9]+", "_", self._normalize_id(plugin_type).lower()).strip(
            "_"
        )
        base = f"plugin_{safe_type or 'item'}"
        candidate = base
        suffix = 2
        while candidate in existing_ids:
            candidate = f"{base}_{suffix}"
            suffix += 1
        return candidate

    def _is_signal_id_available(
        self, signal_id: str, *, ignore_signal_index: int | None = None
    ) -> bool:
        candidate = self._normalize_id(signal_id)
        if not candidate:
            return False
        for idx, signal in enumerate(self.signals):
            if ignore_signal_index is not None and idx == ignore_signal_index:
                continue
            if self._normalize_id(signal.get("id", "")) == candidate:
                return False
        for plugin in self.plugins:
            for output in plugin.get("outputs", []):
                if self._normalize_id(output.get("id", "")) == candidate:
                    return False
        return True

    def _is_group_id_available(
        self,
        group_id: str,
        *,
        ignore_group_index: int | None = None,
    ) -> bool:
        candidate = self._normalize_id(group_id)
        if not candidate:
            return False
        for idx, group in enumerate(self.plot_groups):
            if ignore_group_index is not None and idx == ignore_group_index:
                continue
            if self._normalize_id(group.get("id", "")) == candidate:
                return False
        return True

    def _apply_device_id_rename(self, old_id: str, new_id: str) -> None:
        for signal in self.signals:
            if signal.get("device") == old_id:
                signal["device"] = new_id

    @staticmethod
    def _build_output_rename_map(
        old_outputs: List[Dict[str, Any]],
        new_outputs: List[Dict[str, Any]],
    ) -> Dict[str, Optional[str]]:
        old_ids = [str(out.get("id", "")).strip() for out in old_outputs]
        new_ids = [str(out.get("id", "")).strip() for out in new_outputs]
        rename_map: Dict[str, Optional[str]] = {}
        for i in range(max(len(old_ids), len(new_ids))):
            old_id = old_ids[i] if i < len(old_ids) else ""
            new_id = new_ids[i] if i < len(new_ids) else ""
            if old_id and old_id != new_id:
                rename_map[old_id] = new_id or None
        return rename_map

    def _rewrite_signal_references(
        self, rename_map: Dict[str, Optional[str]]
    ) -> ReferenceRewriteStats:
        normalized_map: Dict[str, Optional[str]] = {}
        for old_id, new_id in rename_map.items():
            old_norm = self._normalize_id(old_id)
            if not old_norm:
                continue
            if isinstance(new_id, str):
                new_norm = self._normalize_id(new_id)
                normalized_map[old_norm] = new_norm or None
            else:
                normalized_map[old_norm] = None

        stats = ReferenceRewriteStats()
        if not normalized_map:
            return stats

        def rewrite_curves(curves: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            rewritten: List[Dict[str, Any]] = []
            for curve in curves:
                signal_id = self._normalize_id(curve.get("signal_id", ""))
                if signal_id in normalized_map:
                    mapped = normalized_map[signal_id]
                    if not mapped:
                        stats.curves_removed += 1
                        continue
                    if mapped != signal_id:
                        updated = dict(curve)
                        updated["signal_id"] = mapped
                        rewritten.append(updated)
                        stats.curves_updated += 1
                        continue
                rewritten.append(curve)
            return rewritten

        for plot in self.plots:
            plot["curves"] = rewrite_curves(list(plot.get("curves", [])))

        for group in self.plot_groups:
            for plot in group.get("plots", []):
                plot["curves"] = rewrite_curves(list(plot.get("curves", [])))

        for plugin in self.plugins:
            rewritten_inputs: List[str] = []
            for signal_id in plugin.get("inputs", []):
                signal_norm = self._normalize_id(signal_id)
                if signal_norm in normalized_map:
                    mapped = normalized_map[signal_norm]
                    if not mapped:
                        stats.plugin_inputs_removed += 1
                        continue
                    if mapped != signal_norm:
                        rewritten_inputs.append(mapped)
                        stats.plugin_inputs_updated += 1
                        continue
                rewritten_inputs.append(signal_norm)
            plugin["inputs"] = self._dedupe_preserve_order([sid for sid in rewritten_inputs if sid])

        return stats

    def _normalize_and_validate_plugin_config(
        self,
        plugin_cfg: Dict[str, Any],
        *,
        exclude_plugin_index: int | None = None,
        preferred_plugin_id: str | None = None,
    ) -> Optional[Dict[str, Any]]:
        normalized = copy.deepcopy(plugin_cfg)
        normalized["type"] = self._normalize_id(normalized.get("type", ""))
        normalized["id"] = self._generate_plugin_id(
            normalized["type"],
            preferred=preferred_plugin_id,
            exclude_plugin_index=exclude_plugin_index,
        )
        normalized["inputs"] = self._dedupe_preserve_order(
            [
                self._normalize_id(sig_id)
                for sig_id in normalized.get("inputs", [])
                if self._normalize_id(sig_id)
            ]
        )

        outputs = []
        output_ids: List[str] = []
        for output in normalized.get("outputs", []):
            out_id = self._normalize_id(output.get("id", ""))
            if not out_id:
                QtWidgets.QMessageBox.warning(
                    self,
                    "Validation Error",
                    "Plugin output signal IDs cannot be empty.",
                )
                return None
            output_entry = dict(output)
            output_entry["id"] = out_id
            outputs.append(output_entry)
            output_ids.append(out_id)
        if len(set(output_ids)) != len(output_ids):
            QtWidgets.QMessageBox.warning(
                self,
                "Validation Error",
                "Plugin output signal IDs must be unique.",
            )
            return None

        reserved = self._collect_reserved_signal_ids(exclude_plugin_index=exclude_plugin_index)
        collisions = [out_id for out_id in output_ids if out_id in reserved]
        if collisions:
            collision_text = ", ".join(sorted(set(collisions)))
            QtWidgets.QMessageBox.warning(
                self,
                "Validation Error",
                f"Plugin output signal ID(s) already exist: {collision_text}",
            )
            return None

        normalized["outputs"] = outputs
        return normalized

    def set_devices(self, devices: List[Dict[str, Any]]):
        if self._runtime_locked:
            logger.warning("Ignoring device list update while runtime lock is active")
            return
        self.devices = [
            self._normalize_device_entry(device)
            for device in (devices or [])
            if isinstance(device, dict)
        ]
        self._refresh_device_table()

    def _normalize_device_entry(self, device: Dict[str, Any]) -> Dict[str, Any]:
        normalized = dict(device or {})
        normalized["id"] = self._normalize_id(normalized.get("id", ""))
        normalized["resource"] = self._normalize_id(normalized.get("resource", ""))

        driver = self._normalize_id(
            normalized.get("driver", "") or normalized.get("driver_hint", "")
        )
        normalized["driver"] = driver
        normalized["driver_hint"] = self._normalize_id(normalized.get("driver_hint", "") or driver)

        session_backend = self._normalize_id(
            normalized.get("session_backend", "") or normalized.get("session", "") or "auto"
        ).lower()
        if session_backend not in {"auto", "visa", "mock"}:
            session_backend = "auto"
        normalized["session_backend"] = session_backend

        options = normalized.get("options")
        normalized["options"] = dict(options) if isinstance(options, dict) else {}

        session_options = normalized.get("session_options")
        if not isinstance(session_options, dict):
            nested = normalized["options"].get("session_options")
            session_options = dict(nested) if isinstance(nested, dict) else {}
        normalized["session_options"] = dict(session_options)
        return normalized

    def _serialize_device_entry(self, device: Dict[str, Any]) -> Dict[str, Any]:
        serialized = dict(device or {})
        if serialized.get("driver_hint") == serialized.get("driver"):
            serialized.pop("driver_hint", None)

        backend = str(serialized.get("session_backend", "")).strip().lower()
        if backend in {"", "auto", "visa"}:
            serialized.pop("session_backend", None)
        else:
            serialized["session_backend"] = backend

        if not isinstance(serialized.get("session_options"), dict) or not serialized.get(
            "session_options"
        ):
            serialized.pop("session_options", None)
        return serialized

    def _add_device(self):
        if not self._ensure_editable():
            return
        dlg = DeviceConfigDialog(self)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            device_cfg = self._normalize_device_entry(dlg.get_config())
            if not device_cfg["id"]:
                used_ids = {
                    self._normalize_id(existing.get("id", ""))
                    for existing in self.devices
                    if self._normalize_id(existing.get("id", ""))
                }
                device_cfg["id"] = _build_default_device_id(
                    device_cfg.get("driver", "unknown"),
                    device_cfg.get("resource", ""),
                    used_ids,
                )
            if any(
                self._normalize_id(dev.get("id", "")) == device_cfg["id"] for dev in self.devices
            ):
                QtWidgets.QMessageBox.warning(
                    self,
                    "Validation Error",
                    f"Device ID '{device_cfg['id']}' already exists.",
                )
                return
            self.devices.append(device_cfg)
            self._refresh_device_table()
            self.config_changed.emit()

    def _edit_device(self):
        if not self._ensure_editable():
            return
        row = self.device_table.currentRow()
        if row < 0:
            return

        dev = self.devices[row]
        old_device_id = self._normalize_id(dev.get("id", ""))
        dlg = DeviceConfigDialog(self, dev)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            updated = self._normalize_device_entry(dlg.get_config())
            if not updated["id"]:
                used_ids = {
                    self._normalize_id(existing.get("id", ""))
                    for idx, existing in enumerate(self.devices)
                    if idx != row and self._normalize_id(existing.get("id", ""))
                }
                updated["id"] = _build_default_device_id(
                    updated.get("driver", "unknown"),
                    updated.get("resource", ""),
                    used_ids,
                )
            if any(
                idx != row and self._normalize_id(existing.get("id", "")) == updated["id"]
                for idx, existing in enumerate(self.devices)
            ):
                QtWidgets.QMessageBox.warning(
                    self,
                    "Validation Error",
                    f"Device ID '{updated['id']}' already exists.",
                )
                return
            self.devices[row] = updated
            if old_device_id and old_device_id != updated["id"]:
                self._apply_device_id_rename(old_device_id, updated["id"])
            self._refresh_device_table()
            self._refresh_signal_table()
            self.config_changed.emit()

    def _refresh_device_table(self):
        self.device_table.setRowCount(len(self.devices))
        for i, dev in enumerate(self.devices):
            self.device_table.setItem(i, 0, QtWidgets.QTableWidgetItem(dev.get("id", "")))
            resource = dev.get("resource", "")
            self.device_table.setItem(i, 1, QtWidgets.QTableWidgetItem(resource))
            self.device_table.setItem(i, 2, QtWidgets.QTableWidgetItem(dev.get("driver", "")))

            # Web IO Button - only show if device is TCP/IP connected and driver supports web UI
            match = re.search(r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})", resource)
            driver_name = dev.get("driver", "")
            driver_cls = get_driver_class(driver_name) if driver_name else None

            # Check if driver supports web UI
            supports_web = False
            if driver_cls:
                try:
                    supports_web = driver_cls.supports_web_ui()
                except Exception:
                    # If driver doesn't have the method, assume False
                    supports_web = False

            if match and supports_web:
                ip = match.group(1)
                url = f"http://{ip}"

                # Simple container with no padding
                container = QtWidgets.QWidget()
                container_layout = QtWidgets.QHBoxLayout(container)
                container_layout.setContentsMargins(2, 0, 2, 0)  # Zero vertical margins
                container_layout.setAlignment(QtCore.Qt.AlignVCenter)  # Center button vertically

                btn = QtWidgets.QPushButton("Open Web UI", container)
                btn.setToolTip(f"Open web interface at {url}")
                btn.clicked.connect(lambda checked, u=url: webbrowser.open(u))
                btn.setMaximumHeight(28)  # Limit height to fit within row
                btn.setStyleSheet(
                    "QPushButton { padding: 4px 8px; min-height: 0px; }"
                )  # Reduce padding significantly

                container_layout.addWidget(btn)
                self.device_table.setCellWidget(i, 3, container)
            else:
                self.device_table.setItem(i, 3, QtWidgets.QTableWidgetItem(""))
        self._refresh_summary_banner()
        self._update_action_buttons_state()

    def _test_all_devices(self):
        if not self._ensure_editable():
            return
        if not self.devices:
            QtWidgets.QMessageBox.information(self, "Info", "No devices configured.")
            return

        results = []
        suggestions = []  # Track devices with wrong driver
        rm = None
        try:
            rm = pyvisa.ResourceManager()
        except Exception as exc:
            logger.debug("Could not pre-create VISA resource manager for device tests: %s", exc)

        progress = QtWidgets.QProgressDialog(
            "Testing devices...", "Cancel", 0, len(self.devices), self
        )
        progress.setWindowTitle("Device Test")
        progress.setWindowModality(QtCore.Qt.WindowModal)
        progress.setWindowFlags(progress.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        progress.show()

        try:
            for i, dev_config in enumerate(self.devices):
                if progress.wasCanceled():
                    break

                dev_id = dev_config.get("id", "unknown")
                progress.setLabelText(f"Testing {dev_id}...")
                QtWidgets.QApplication.processEvents()

                resource = dev_config.get("resource")
                driver_name = dev_config.get("driver")

                if not resource or not driver_name:
                    results.append(f"{dev_id}: FAILED - Missing resource or driver")
                    continue

                session = None
                try:
                    # Create session for testing
                    session = create_session(
                        resource,
                        backend=dev_config.get("session_backend") or dev_config.get("session"),
                        rm=rm,
                        timeout_ms=2000,
                        driver_hint=driver_name,
                        session_options=dev_config.get("session_options"),
                    )

                    # Get IDN
                    try:
                        idn = session.query("*IDN?").strip()
                    except Exception as e:
                        results.append(f"{dev_id}: FAILED - Cannot query *IDN?")
                        results.append(f"  Error: {e}")
                        continue

                    # Check if configured driver is correct
                    configured_cls = get_driver_class(driver_name)
                    if not configured_cls:
                        results.append(f"{dev_id}: FAILED - Driver '{driver_name}' not found")
                        continue

                    # Test if configured driver detects the device
                    driver_matches = False
                    try:
                        driver_matches = configured_cls.detect(session)
                    except Exception as e:
                        logger.debug(f"Driver detect failed for {driver_name}: {e}")

                    if driver_matches:
                        # Driver is correct
                        results.append(f"{dev_id}: OK")
                        results.append(f"  IDN: {idn}")
                    else:
                        # Driver doesn't match - try to discover correct one
                        correct_cls = discover_driver_cls(session, driver_hint=None)

                        if correct_cls:
                            correct_name = get_driver_name(correct_cls)
                            if correct_name:
                                results.append(f"{dev_id}: WRONG DRIVER")
                                results.append(f"  Configured: {driver_name}")
                                results.append(f"  Detected: {correct_name}")
                                results.append(f"  IDN: {idn}")
                                suggestions.append((i, dev_id, driver_name, correct_name, idn))
                            else:
                                results.append(f"{dev_id}: WRONG DRIVER")
                                results.append(f"  Driver '{driver_name}' doesn't match device")
                                results.append(f"  IDN: {idn}")
                        else:
                            results.append(f"{dev_id}: WRONG DRIVER")
                            results.append(f"  Driver '{driver_name}' doesn't match device")
                            results.append(f"  IDN: {idn}")
                            results.append("  No compatible driver found")

                except Exception as e:
                    results.append(f"{dev_id}: FAILED - {e}")
                finally:
                    if session is not None:
                        try:
                            session.close()
                        except Exception:
                            pass

                progress.setValue(i + 1)
        finally:
            progress.close()
            if rm is not None:
                try:
                    rm.close()
                except Exception:
                    pass

        # Build message text
        result_text = "\n".join(results)

        # If there are suggestions, offer to fix them
        if suggestions:
            result_text += "\n\n" + "=" * 50 + "\n"
            result_text += f"Found {len(suggestions)} device(s) with incorrect driver.\n"
            result_text += "Would you like to automatically update these drivers?\n"
            result_text += "=" * 50

            msg_box = QtWidgets.QMessageBox(self)
            msg_box.setWindowTitle("Device Test Results")
            msg_box.setText(result_text)
            msg_box.setIcon(QtWidgets.QMessageBox.Warning)
            msg_box.setStandardButtons(QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
            msg_box.setDefaultButton(QtWidgets.QMessageBox.Yes)
            msg_box.button(QtWidgets.QMessageBox.Yes).setText("Fix Drivers")
            msg_box.button(QtWidgets.QMessageBox.No).setText("Keep Current")

            result = msg_box.exec_()
            if result == QtWidgets.QMessageBox.Yes:
                # Apply the fixes
                for idx, _dev_id, _old_driver, new_driver, _idn in suggestions:
                    self.devices[idx]["driver"] = new_driver
                self._refresh_device_table()
                self.config_changed.emit()
                QtWidgets.QMessageBox.information(
                    self, "Drivers Updated", f"Updated {len(suggestions)} driver(s) successfully."
                )
        else:
            # No driver mismatches - just show results
            msg_box = QtWidgets.QMessageBox(self)
            msg_box.setWindowTitle("Device Test Results")
            msg_box.setText(result_text)
            msg_box.setIcon(QtWidgets.QMessageBox.Information)
            msg_box.setStandardButtons(QtWidgets.QMessageBox.Ok)
            msg_box.exec_()

    def _test_device_connection(self, dev_config: Dict[str, Any]):
        # Deprecated, kept for reference if needed but not used in UI
        pass

    def _refresh_signal_table(self):
        self.signal_table.setRowCount(len(self.signals))
        for i, sig in enumerate(self.signals):
            # Column 0: Signal ID
            self.signal_table.setItem(i, 0, QtWidgets.QTableWidgetItem(sig.get("id", "")))

            # Column 1: Device ID
            device_id = sig.get("device", "")
            self.signal_table.setItem(i, 1, QtWidgets.QTableWidgetItem(device_id))

            # Column 2: Driver name
            driver_name = ""
            device = next((d for d in self.devices if d.get("id") == device_id), None)
            if device:
                driver_name = device.get("driver", "")
            self.signal_table.setItem(i, 2, QtWidgets.QTableWidgetItem(driver_name))

            # Column 3: Channel
            self.signal_table.setItem(i, 3, QtWidgets.QTableWidgetItem(str(sig.get("channel", ""))))

            read = dict(sig.get("read", {}) or {})
            opts = dict(read.get("options", {}) or {})

            # Column 4: Read mode
            self.signal_table.setItem(i, 4, QtWidgets.QTableWidgetItem(str(read.get("mode", ""))))

            # Column 5: Batch size
            batch = read.get("batch_size")
            if batch is not None and batch != "":
                batch_text = format_number_with_spaces(batch)
            else:
                batch_text = ""
            self.signal_table.setItem(i, 5, QtWidgets.QTableWidgetItem(batch_text))

            # Column 6: Rate
            rate = read.get("rate_hz")
            if rate is not None and rate != "":
                rate_text = format_number_with_spaces(rate)
            else:
                rate_text = ""
            self.signal_table.setItem(i, 6, QtWidgets.QTableWidgetItem(rate_text))

            # Column 7: Generic options summary from driver schema values.
            self.signal_table.setItem(
                i, 7, QtWidgets.QTableWidgetItem(self._format_signal_options_summary(opts))
            )
        self._refresh_summary_banner()
        self._update_action_buttons_state()

    def _format_signal_options_summary(self, options: Dict[str, Any], max_items: int = 4) -> str:
        if not isinstance(options, dict) or not options:
            return ""

        parts: List[str] = []
        for key in sorted(options.keys(), key=lambda value: str(value).casefold()):
            if len(parts) >= max_items:
                break
            value = options.get(key)
            if isinstance(value, bool):
                rendered = "true" if value else "false"
            elif value is None:
                rendered = "null"
            elif isinstance(value, (int, float)):
                rendered = format_number_with_spaces(value)
            elif isinstance(value, (list, tuple)):
                rendered = f"[{len(value)}]"
            else:
                rendered = str(value)
            if len(rendered) > 24:
                rendered = f"{rendered[:21]}..."
            parts.append(f"{key}={rendered}")

        if len(options) > max_items:
            parts.append("...")
        return ", ".join(parts)

    def _refresh_plot_table(self):
        self.plot_table.setRowCount(len(self.plots))
        for i, plot in enumerate(self.plots):
            self.plot_table.setItem(i, 0, QtWidgets.QTableWidgetItem(plot.get("title", "")))
            self.plot_table.setItem(i, 1, QtWidgets.QTableWidgetItem(plot.get("x_axis_label", "")))
            self.plot_table.setItem(i, 2, QtWidgets.QTableWidgetItem(plot.get("y_axis_label", "")))
            signal_ids = [
                self._normalize_id(curve.get("signal_id", ""))
                for curve in plot.get("curves", [])
                if self._normalize_id(curve.get("signal_id", ""))
            ]
            signals_text = ", ".join(signal_ids) if signal_ids else "-"
            signals_item = QtWidgets.QTableWidgetItem(signals_text)
            if signal_ids:
                signals_item.setToolTip(f"{len(signal_ids)} signal(s): {signals_text}")
            self.plot_table.setItem(i, 3, signals_item)
        self._refresh_summary_banner()
        self._update_action_buttons_state()

    def _refresh_plugin_table(self):
        self.plugin_table.setRowCount(len(self.plugins))
        for i, plugin in enumerate(self.plugins):
            self.plugin_table.setItem(i, 0, QtWidgets.QTableWidgetItem(plugin.get("type", "")))
            inputs = ", ".join(plugin.get("inputs", []))
            self.plugin_table.setItem(i, 1, QtWidgets.QTableWidgetItem(inputs))
            outputs = ", ".join([o.get("id", "") for o in plugin.get("outputs", [])])
            self.plugin_table.setItem(i, 2, QtWidgets.QTableWidgetItem(outputs))
        self._refresh_summary_banner()
        self._update_action_buttons_state()

    def _refresh_plugin_search_path_list(self) -> None:
        system_library = self._plugin_system_library_path()
        extra_count = len(self.plugin_search_paths)
        source_infos = describe_plugin_sources(self._resolved_plugin_search_paths())
        plugin_count = len({plugin for info in source_infos for plugin in info.plugin_types})
        summary_html = (
            f"<b>Plugin Library</b> &nbsp; "
            f"<span style='color:#9D9D9D;'>types</span> <b>{plugin_count}</b> &nbsp; "
            f"<span style='color:#9D9D9D;'>extra sources</span> <b>{extra_count}</b><br>"
            f"<span style='color:#9D9D9D;'>system</span> "
            f"<span style=\"font-family:'Consolas','Courier New',monospace; color:#DCDCAA;\">{system_library}</span>"
        )
        tooltip_lines = [
            f"System library: {system_library}",
            f"Loaded plugin types: {plugin_count}",
            f"Extra sources: {extra_count}",
        ]
        if self.plugin_search_paths:
            tooltip_lines.append("Configured extra sources:")
            tooltip_lines.extend(f"  • {path}" for path in self.plugin_search_paths)
        self.plugin_sources_label.setText(summary_html)
        self.plugin_sources_label.setToolTip("\n".join(tooltip_lines))
        self._update_action_buttons_state()

    def set_config_source_path(self, path: str | Path | None) -> None:
        self.config_source_path = Path(path) if path else None
        self._refresh_plugin_search_path_list()

    def _plugin_system_library_path(self) -> str:
        return str(get_default_plugin_dir())

    def _resolved_plugin_search_paths(self) -> List[str]:
        resolved: List[str] = []
        seen: set[str] = set()
        base_dir = self.config_source_path.parent if self.config_source_path is not None else None
        for raw_path in self.plugin_search_paths:
            candidate = Path(raw_path).expanduser()
            if not candidate.is_absolute() and base_dir is not None:
                candidate = (base_dir / candidate).resolve(strict=False)
            key = str(candidate.resolve(strict=False)).casefold()
            if key in seen:
                continue
            seen.add(key)
            resolved.append(str(candidate))
        return resolved

    def _get_all_signal_ids(self) -> List[str]:
        ids = [
            self._normalize_id(s.get("id", ""))
            for s in self.signals
            if self._normalize_id(s.get("id", ""))
        ]
        for p in self.plugins:
            for o in p.get("outputs", []):
                out_id = self._normalize_id(o.get("id", ""))
                if out_id:
                    ids.append(out_id)
        return self._dedupe_preserve_order(ids)

    def _add_plugin(self):
        if not self._ensure_editable():
            return
        available = self._get_all_signal_ids()
        dlg = PluginConfigDialog(
            self,
            available_signals=available,
            search_paths=self._resolved_plugin_search_paths(),
        )
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            plugin_cfg = self._normalize_and_validate_plugin_config(dlg.get_config())
            if plugin_cfg is None:
                return
            self.plugins.append(plugin_cfg)
            self._refresh_plugin_table()
            self.config_changed.emit()

    def _edit_plugin(self):
        if not self._ensure_editable():
            return
        row = self.plugin_table.currentRow()
        if row < 0:
            return

        plugin = copy.deepcopy(self.plugins[row])
        available = self._get_all_signal_ids()
        dlg = PluginConfigDialog(
            self,
            plugin,
            available_signals=available,
            search_paths=self._resolved_plugin_search_paths(),
        )
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            updated_plugin = self._normalize_and_validate_plugin_config(
                dlg.get_config(),
                exclude_plugin_index=row,
                preferred_plugin_id=plugin.get("id"),
            )
            if updated_plugin is None:
                return
            rename_map = self._build_output_rename_map(
                plugin.get("outputs", []),
                updated_plugin.get("outputs", []),
            )
            self.plugins[row] = updated_plugin
            self._rewrite_signal_references(rename_map)
            self._refresh_plugin_table()
            self._refresh_plot_table()
            self._refresh_groups_table()
            self.config_changed.emit()

    def _duplicate_plugin(self):
        if not self._ensure_editable():
            return
        row = self.plugin_table.currentRow()
        if row < 0:
            return

        plugin = copy.deepcopy(self.plugins[row])
        plugin["id"] = self._generate_plugin_id(plugin.get("type", "plugin"))
        reserved = self._collect_reserved_signal_ids()
        generated_ids: set[str] = set()
        for out in plugin.get("outputs", []):
            base_out_id = f"{self._normalize_id(out.get('id', 'output'))}_copy"
            candidate = base_out_id
            suffix = 2
            while candidate in reserved or candidate in generated_ids:
                candidate = f"{base_out_id}_{suffix}"
                suffix += 1
            out["id"] = candidate
            generated_ids.add(candidate)
        normalized_plugin = self._normalize_and_validate_plugin_config(plugin)
        if normalized_plugin is None:
            return
        self.plugins.append(normalized_plugin)
        self._refresh_plugin_table()
        self.config_changed.emit()

    def _remove_plugin(self):
        if not self._ensure_editable():
            return
        row = self.plugin_table.currentRow()
        if row >= 0:
            plugin = self.plugins[row]
            rename_map = {
                self._normalize_id(o.get("id", "")): None for o in plugin.get("outputs", [])
            }
            self.plugins.pop(row)
            self._rewrite_signal_references(rename_map)
            self._refresh_plugin_table()
            self._refresh_plot_table()
            self._refresh_groups_table()
            self.config_changed.emit()

    def _test_all_channels(self):
        if not self._ensure_editable():
            return
        if not self.signals:
            QtWidgets.QMessageBox.information(self, "Info", "No signals configured.")
            return

        # Group signals by device
        dev_signals = {}
        for sig in self.signals:
            dev_id = sig["device"]
            if dev_id not in dev_signals:
                dev_signals[dev_id] = []
            dev_signals[dev_id].append(sig)

        results = []
        rm = None
        try:
            rm = pyvisa.ResourceManager()
        except Exception as exc:
            logger.debug("Could not pre-create VISA resource manager for channel tests: %s", exc)

        progress = QtWidgets.QProgressDialog(
            "Initializing test...", "Cancel", 0, len(dev_signals), self
        )
        progress.setWindowTitle("Channel Test")
        progress.setWindowModality(QtCore.Qt.WindowModal)
        progress.setWindowFlags(progress.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        progress.setMinimumWidth(400)
        progress.show()

        try:
            for i, (dev_id, signals) in enumerate(dev_signals.items()):
                if progress.wasCanceled():
                    break

                progress.setLabelText(f"Testing device {dev_id} ({len(signals)} channels)...")
                QtWidgets.QApplication.processEvents()

                # Find device config
                dev_conf = next((d for d in self.devices if d["id"] == dev_id), None)
                if not dev_conf:
                    results.append(f"{dev_id}: Device config not found")
                    continue

                try:
                    # Instantiate driver
                    cls = get_driver_class(dev_conf.get("driver", ""))
                    if not cls:
                        results.append(f"{dev_id}: Driver not found")
                        continue

                    session = create_session(
                        dev_conf["resource"],
                        backend=dev_conf.get("session_backend") or dev_conf.get("session"),
                        rm=rm,
                        timeout_ms=2000,
                        driver_hint=dev_conf.get("driver"),
                        session_options=dev_conf.get("session_options"),
                    )
                    driver = cls(dev_id, session)

                    # Configure channels
                    settings = {}
                    for s in signals:
                        # Reconstruct ReadSettings
                        read_conf = s.get("read", {})
                        # Fix: Deep copy and inject channel
                        opts = copy.deepcopy(read_conf.get("options", {}))
                        opts["channel"] = s["channel"]

                        # Fix: Key by signal ID to avoid collision
                        # But drivers expect channel ID as key!
                        # We use channel ID, if multiple signals share channel, last one wins for test
                        chan_id = str(s["channel"])
                        settings[chan_id] = ReadSettings(
                            mode=ReadMode(read_conf.get("mode", "single")),
                            rate_hz=read_conf.get("rate_hz", 1.0),
                            batch_size=read_conf.get("batch_size", 1),
                            options=opts,
                        )

                    driver.configure_channels(settings)

                    # Ensure device is in a clean state before starting
                    try:
                        driver.session.write(":ABOR")
                        driver.session.write("*CLS")
                    except Exception:
                        pass

                    driver.start_acquisition()

                    # Read one sample
                    data = driver.read()

                    driver.shutdown()

                    # Verify data
                    passed = 0
                    for _ch, chunk in data.items():
                        if len(chunk.values) > 0 and not np.all(np.isnan(chunk.values)):
                            passed += 1

                    if passed == len(signals):
                        results.append(f"{dev_id}: Success ({passed}/{len(signals)} channels)")
                    else:
                        results.append(f"{dev_id}: Failed ({passed}/{len(signals)} channels read)")

                except Exception as e:
                    results.append(f"{dev_id}: Failed - {str(e)}")

                progress.setValue(i + 1)

        finally:
            progress.close()
            if rm is not None:
                try:
                    rm.close()
                except Exception:
                    pass

        QtWidgets.QMessageBox.information(self, "Test Results", "\n".join(results))

    def _add_signal(self):
        if not self._ensure_editable():
            return
        if not self.devices:
            QtWidgets.QMessageBox.warning(
                self, "No Devices", "Please add or scan for devices first."
            )
            return

        try:
            dlg = SignalConfigDialog(self.devices, self)
            if dlg.exec_() == QtWidgets.QDialog.Accepted:
                signal_cfg = dlg.get_config()
                signal_cfg["id"] = self._normalize_id(signal_cfg.get("id", ""))
                if not self._is_signal_id_available(signal_cfg["id"]):
                    QtWidgets.QMessageBox.warning(
                        self,
                        "Validation Error",
                        f"Signal ID '{signal_cfg['id']}' already exists.",
                    )
                    return
                self.signals.append(signal_cfg)
                self._refresh_signal_table()
                self.config_changed.emit()
        except Exception as e:
            logger.exception(f"Error creating signal dialog: {e}")
            QtWidgets.QMessageBox.critical(
                self,
                "Error",
                f"Failed to open signal configuration dialog:\n{str(e)}\n\nPlease check the logs for details.",
            )

    def _edit_signal(self):
        if not self._ensure_editable():
            return
        row = self.signal_table.currentRow()
        if row < 0:
            return

        try:
            sig = self.signals[row]
            old_signal_id = self._normalize_id(sig.get("id", ""))
            logger.debug(f"Editing signal: {sig.get('id')}, current config: {sig}")
            dlg = SignalConfigDialog(self.devices, self, sig)
            if dlg.exec_() == QtWidgets.QDialog.Accepted:
                new_config = dlg.get_config()
                new_config["id"] = self._normalize_id(new_config.get("id", ""))
                if not self._is_signal_id_available(new_config["id"], ignore_signal_index=row):
                    QtWidgets.QMessageBox.warning(
                        self,
                        "Validation Error",
                        f"Signal ID '{new_config['id']}' already exists.",
                    )
                    return
                logger.debug(f"New config from dialog: {new_config}")
                self.signals[row] = new_config
                if old_signal_id and old_signal_id != new_config["id"]:
                    self._rewrite_signal_references({old_signal_id: new_config["id"]})
                self._refresh_signal_table()
                self._refresh_plot_table()
                self._refresh_groups_table()
                self._refresh_plugin_table()
                self.config_changed.emit()
            else:
                logger.debug("Signal edit cancelled")
        except Exception as e:
            logger.exception(f"Error editing signal: {e}")
            QtWidgets.QMessageBox.critical(
                self,
                "Error",
                f"Failed to edit signal configuration:\n{str(e)}\n\nPlease check the logs for details.",
            )

    def _cleanup_signal_references(self, signal_id: str):
        """Remove references to a signal from plots and plugins."""
        self._rewrite_signal_references({self._normalize_id(signal_id): None})

    def _remove_signal(self):
        if not self._ensure_editable():
            return
        row = self.signal_table.currentRow()
        if row >= 0:
            sig_id = self.signals[row]["id"]
            self.signals.pop(row)
            self._cleanup_signal_references(sig_id)
            self._refresh_signal_table()
            self._refresh_plot_table()
            self._refresh_groups_table()
            self._refresh_plugin_table()
            self.config_changed.emit()

    def _build_default_signal_options_from_schema(self, driver_cls) -> Dict[str, Any]:
        options: Dict[str, Any] = {}
        try:
            signal_def = driver_cls.get_signal_config_definition()
        except Exception:
            return options

        for param in signal_def.parameters or []:
            if not param.check_visibility(options):
                continue

            value = param.default
            if value is None:
                parent_val = options.get(param.dependency) if param.dependency else None
                available = param.get_available_options(parent_val)
                if available:
                    value = available[0].value
            if value is None:
                continue

            options[param.name] = value
        return options

    def _add_all_channels(self):
        if not self._ensure_editable():
            return
        if not self.devices:
            QtWidgets.QMessageBox.warning(
                self, "No Devices", "Please add or scan for devices first."
            )
            return

        count = 0
        for dev in self.devices:
            driver_name = dev.get("driver")
            if not driver_name:
                continue

            try:
                cls = get_driver_class(driver_name)
                if not cls:
                    continue
                signal_def = cls.get_signal_config_definition()
                channels = list(signal_def.channels or [])
                if not channels:
                    caps = cls.get_capabilities()
                    channels = list(caps.get("channels", []))

                for ch in channels:
                    # Check if signal already exists for this device/channel
                    exists = False
                    for s in self.signals:
                        if s.get("device") == dev["id"] and str(s.get("channel")) == str(ch):
                            exists = True
                            break

                    if not exists:
                        # Create default signal config
                        sig_id = f"{dev['id']}_ch{ch}"
                        # Sanitize ID
                        sig_id = sig_id.replace(" ", "_").replace("-", "_").lower()
                        if not self._is_signal_id_available(sig_id):
                            base_sig_id = sig_id
                            suffix = 2
                            while not self._is_signal_id_available(f"{base_sig_id}_{suffix}"):
                                suffix += 1
                            sig_id = f"{base_sig_id}_{suffix}"

                        # Build per-signal defaults from driver schema only.
                        options = self._build_default_signal_options_from_schema(cls)

                        new_sig = {
                            "id": sig_id,
                            "device": dev["id"],
                            "channel": str(ch),
                            "unit": "",
                            "read": {
                                "mode": "single",
                                "rate_hz": 1.0,
                                "batch_size": 1,
                                "options": options,
                            },
                            "plugins": [],
                        }

                        self.signals.append(new_sig)
                        count += 1
            except Exception as e:
                logger.error(f"Error adding channels for device {dev['id']}: {e}")

        if count > 0:
            self._refresh_signal_table()
            self.config_changed.emit()
            QtWidgets.QMessageBox.information(self, "Success", f"Added {count} new signals.")
        else:
            QtWidgets.QMessageBox.information(self, "Info", "No new channels found to add.")

    def _remove_device(self):
        if not self._ensure_editable():
            return
        row = self.device_table.currentRow()
        if row >= 0:
            dev_id = self.devices[row]["id"]

            # Find signals to remove
            removed_signal_ids = [s["id"] for s in self.signals if s["device"] == dev_id]

            # Remove associated signals
            self.signals = [s for s in self.signals if s["device"] != dev_id]

            # Cleanup references
            for sig_id in removed_signal_ids:
                self._cleanup_signal_references(sig_id)

            # Refresh plots table just in case (though visible columns don't show curves)
            self._refresh_plot_table()
            self._refresh_groups_table()
            self._refresh_plugin_table()

            self.devices.pop(row)
            self._refresh_device_table()
            self._refresh_signal_table()
            self.config_changed.emit()

    def _add_plot(self):
        if not self._ensure_editable():
            return
        all_signals = [{"id": sid} for sid in self._get_all_signal_ids()]
        if not all_signals:
            QtWidgets.QMessageBox.warning(
                self, "No Signals", "Please add signals or plugins first."
            )
            return

        dlg = PlotConfigDialog(all_signals, self)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plots.append(dlg.get_config())
            self._refresh_plot_table()
            self.config_changed.emit()

    def _edit_plot(self):
        if not self._ensure_editable():
            return
        row = self.plot_table.currentRow()
        if row < 0:
            return

        plot = self.plots[row]
        all_signals = [{"id": sid} for sid in self._get_all_signal_ids()]
        dlg = PlotConfigDialog(all_signals, self, plot)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plots[row] = dlg.get_config()
            self._refresh_plot_table()
            self.config_changed.emit()

    def _duplicate_plot(self):
        if not self._ensure_editable():
            return
        row = self.plot_table.currentRow()
        if row < 0:
            return

        plot = copy.deepcopy(self.plots[row])

        # Update title
        plot["title"] = f"{plot.get('title', 'Plot')} (Copy)"

        # Generate new ID if it exists
        if "id" in plot:
            plot["id"] = f"{plot['id']}_{int(time.time())}"

        self.plots.append(plot)
        self._refresh_plot_table()
        self.config_changed.emit()

    def _remove_plot(self):
        if not self._ensure_editable():
            return
        row = self.plot_table.currentRow()
        if row >= 0:
            self.plots.pop(row)
            self._refresh_plot_table()
            self.config_changed.emit()

    def _auto_generate_plots(self):
        if not self._ensure_editable():
            return
        all_signals = self._get_all_signal_ids()
        if not all_signals:
            QtWidgets.QMessageBox.information(self, "Info", "No signals or plugin outputs found.")
            return

        count = 0
        for sig_id in all_signals:
            # Check if a plot already exists for this signal (simple check)
            exists = False
            for p in self.plots:
                # Check if title matches or if the signal is the only curve
                if p.get("title") == f"Plot {sig_id}":
                    exists = True
                    break
                curves = p.get("curves", [])
                if len(curves) == 1 and curves[0].get("signal_id") == sig_id:
                    exists = True
                    break

            if not exists:
                self.plots.append(
                    {
                        "title": f"Plot {sig_id}",
                        "x_axis_label": "Time (s)",
                        "y_axis_label": sig_id,
                        "curves": [{"signal_id": sig_id}],
                    }
                )
                count += 1

        if count > 0:
            self._refresh_plot_table()
            self.config_changed.emit()
            QtWidgets.QMessageBox.information(self, "Success", f"Generated {count} new plots.")
        else:
            QtWidgets.QMessageBox.information(self, "Info", "All signals already have plots.")

    # --- Signal Group Management Methods ---

    def _refresh_groups_table(self):
        """Refresh the plot groups table display."""
        self.groups_table.setRowCount(len(self.plot_groups))
        for i, group in enumerate(self.plot_groups):
            self.groups_table.setItem(i, 0, QtWidgets.QTableWidgetItem(group.get("id", "")))
            self.groups_table.setItem(i, 1, QtWidgets.QTableWidgetItem(group.get("name", "")))
            plot_count = len(group.get("plots", []))
            self.groups_table.setItem(
                i,
                2,
                QtWidgets.QTableWidgetItem(f"{plot_count} plot{'s' if plot_count != 1 else ''}"),
            )
            enabled = "Yes" if group.get("enabled", True) else "No"
            self.groups_table.setItem(i, 3, QtWidgets.QTableWidgetItem(enabled))
        self._refresh_summary_banner()
        self._update_action_buttons_state()

    def _add_group(self):
        """Add a new plot group."""
        if not self._ensure_editable():
            return
        if not self.plots:
            QtWidgets.QMessageBox.warning(self, "No Plots", "Please configure plots first.")
            return

        dlg = PlotGroupDialog(
            self,
            available_plots=self.plots,
            global_ui_defaults=self._current_global_ui_defaults(),
            existing_groups=self.plot_groups,
        )
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            group_cfg = dlg.get_config()
            if not self._is_group_id_available(group_cfg.get("id", "")):
                QtWidgets.QMessageBox.warning(
                    self,
                    "Validation Error",
                    f"Plot group ID '{group_cfg.get('id', '')}' already exists. Rename the window to make the ID unique.",
                )
                return
            self.plot_groups.append(group_cfg)
            self._refresh_groups_table()
            self.config_changed.emit()

    def _open_plugin_sources_dialog(self) -> None:
        dlg = PluginSourceDialog(
            self,
            plugin_search_paths=self.plugin_search_paths,
            config_base_dir=self.config_source_path.parent if self.config_source_path else None,
            editable=not self._runtime_locked,
        )
        if dlg.exec_() != QtWidgets.QDialog.Accepted:
            return
        updated_paths = dlg.get_search_paths()
        if updated_paths == self.plugin_search_paths:
            return
        self.plugin_search_paths = updated_paths
        self._refresh_plugin_search_path_list()
        self.config_changed.emit()

    def _edit_group(self):
        """Edit an existing plot group."""
        if not self._ensure_editable():
            return
        row = self.groups_table.currentRow()
        if row < 0:
            return

        group = self.plot_groups[row]
        dlg = PlotGroupDialog(
            self,
            group,
            self.plots,
            global_ui_defaults=self._current_global_ui_defaults(),
            existing_groups=self.plot_groups,
        )
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            group_cfg = dlg.get_config()
            if not self._is_group_id_available(group_cfg.get("id", ""), ignore_group_index=row):
                QtWidgets.QMessageBox.warning(
                    self,
                    "Validation Error",
                    f"Plot group ID '{group_cfg.get('id', '')}' already exists. Rename the window to make the ID unique.",
                )
                return
            self.plot_groups[row] = group_cfg
            self._refresh_groups_table()
            self.config_changed.emit()

    def _duplicate_group(self):
        """Duplicate an existing plot group."""
        if not self._ensure_editable():
            return
        row = self.groups_table.currentRow()
        if row < 0:
            return

        group = copy.deepcopy(self.plot_groups[row])

        # Generate unique ID
        base_id = group.get("id", "group")
        new_id = f"{base_id}_copy"
        counter = 1
        while any(g.get("id") == new_id for g in self.plot_groups):
            new_id = f"{base_id}_copy{counter}"
            counter += 1
        group["id"] = new_id

        # Update name
        group["name"] = f"{group.get('name', 'Group')} (Copy)"

        self.plot_groups.append(group)
        self._refresh_groups_table()
        self.config_changed.emit()

    def _remove_group(self):
        """Remove a plot group."""
        if not self._ensure_editable():
            return
        row = self.groups_table.currentRow()
        if row >= 0:
            self.plot_groups.pop(row)
            self._refresh_groups_table()
            self.config_changed.emit()

    def _auto_create_groups(self):
        """Automatically create groups by device."""
        if not self._ensure_editable():
            return
        if not self.devices or not self.signals:
            QtWidgets.QMessageBox.warning(
                self, "No Data", "Please configure devices and signals first."
            )
            return

        # Group signals by device
        device_groups = {}
        for sig in self.signals:
            device_id = sig.get("device")
            if device_id:
                if device_id not in device_groups:
                    device_groups[device_id] = []
                device_groups[device_id].append(sig.get("id"))

        if not device_groups:
            QtWidgets.QMessageBox.information(
                self, "No Groupable Signals", "No signals found that can be grouped by device."
            )
            return

        # Create groups
        count = 0
        for device_id, signal_ids in device_groups.items():
            # Check if group already exists
            group_id = f"group_{device_id}"
            if any(g.get("id") == group_id for g in self.plot_groups):
                continue

            # Find device name
            device = next((d for d in self.devices if d["id"] == device_id), None)
            device_name = device_id.upper() if device else device_id

            # Create auto-plots for this group
            auto_plots = []
            for sig_id in signal_ids:
                auto_plots.append(
                    {
                        "title": f"{sig_id}",
                        "x_axis_label": "Time (s)",
                        "y_axis_label": sig_id,
                        "curves": [{"signal_id": sig_id}],
                    }
                )

            self.plot_groups.append(
                {
                    "id": group_id,
                    "name": f"{device_name} Measurements",
                    "signal_ids": signal_ids,
                    "enabled": True,
                    "plots": auto_plots,
                }
            )
            count += 1

        if count > 0:
            self._refresh_groups_table()
            self.config_changed.emit()
            QtWidgets.QMessageBox.information(
                self, "Success", f"Created {count} signal group(s) by device."
            )
        else:
            QtWidgets.QMessageBox.information(
                self, "Already Exists", "All device groups already exist."
            )

    def _create_single_default_group(self):
        """Create a single default group containing all plots."""
        if not self._ensure_editable():
            return
        if not self.plots:
            QtWidgets.QMessageBox.warning(self, "No Plots", "Please configure plots first.")
            return

        # Check if a default group already exists
        if any(g.get("id") == "group_default" for g in self.plot_groups):
            reply = QtWidgets.QMessageBox.question(
                self,
                "Group Exists",
                "A default group already exists. Replace it with all current plots?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if reply == QtWidgets.QMessageBox.Yes:
                # Remove existing default group
                self.plot_groups = [g for g in self.plot_groups if g.get("id") != "group_default"]
            else:
                return

        # Create default group with all plots
        default_group = {
            "id": "group_default",
            "name": "All Plots",
            "plots": copy.deepcopy(self.plots),
            "enabled": True,
        }

        self.plot_groups.append(default_group)
        self._refresh_groups_table()
        self.config_changed.emit()

        QtWidgets.QMessageBox.information(
            self, "Success", f"Created default group with {len(self.plots)} plot(s)."
        )

    def _build_unique_group_name(self, base_name: str) -> str:
        normalized_base = self._normalize_id(base_name) or "New Group"
        existing_names = {
            self._normalize_id(group.get("name", ""))
            for group in self.plot_groups
            if self._normalize_id(group.get("name", ""))
        }
        if normalized_base not in existing_names and self._is_group_id_available(
            infer_plot_group_id(normalized_base)
        ):
            return normalized_base

        suffix = 2
        while True:
            candidate = f"{normalized_base} {suffix}"
            if candidate not in existing_names and self._is_group_id_available(
                infer_plot_group_id(candidate)
            ):
                return candidate
            suffix += 1

    def _add_ungrouped_plots_to_new_group(self):
        """Create a new group from plots that are not currently assigned to any group."""
        if not self._ensure_editable():
            return
        if not self.plots:
            QtWidgets.QMessageBox.warning(self, "No Plots", "Please configure plots first.")
            return

        grouped_signatures = {
            _plot_signature(plot)
            for group in self.plot_groups
            for plot in group.get("plots", [])
            if isinstance(plot, dict)
        }
        ungrouped_plots = [
            copy.deepcopy(plot)
            for plot in self.plots
            if _plot_signature(plot) not in grouped_signatures
        ]

        if not ungrouped_plots:
            QtWidgets.QMessageBox.information(
                self,
                "No Ungrouped Plots",
                "All plots are already assigned to a group.",
            )
            return

        group_name = self._build_unique_group_name("Ungrouped Plots")
        self.plot_groups.append(
            {
                "id": infer_plot_group_id(group_name),
                "name": group_name,
                "plots": ungrouped_plots,
                "enabled": True,
            }
        )
        self._refresh_groups_table()
        self.config_changed.emit()
        QtWidgets.QMessageBox.information(
            self,
            "Success",
            f"Created '{group_name}' with {len(ungrouped_plots)} ungrouped plot(s).",
        )

    def _auto_create_groups_by_device(self):
        """Automatically create plot groups by device - groups plots that show signals from the same device."""
        if not self._ensure_editable():
            return
        if not self.devices or not self.plots:
            QtWidgets.QMessageBox.warning(
                self, "No Data", "Please configure devices and plots first."
            )
            return

        # For each plot, determine which device(s) it displays
        # Group plots that display signals from the same device
        device_plots = {}

        for plot in self.plots:
            # Extract signal IDs from this plot's curves
            plot_signal_ids = [curve.get("signal_id") for curve in plot.get("curves", [])]

            # Determine which device(s) these signals belong to
            plot_devices = set()
            for sig_id in plot_signal_ids:
                # Find signal configuration
                signal_cfg = next((s for s in self.signals if s.get("id") == sig_id), None)
                if signal_cfg:
                    device_id = signal_cfg.get("device")
                    if device_id:
                        plot_devices.add(device_id)

            # If plot shows signals from exactly one device, assign it to that device
            if len(plot_devices) == 1:
                device_id = list(plot_devices)[0]
                if device_id not in device_plots:
                    device_plots[device_id] = []
                device_plots[device_id].append(plot)

        if not device_plots:
            QtWidgets.QMessageBox.information(
                self,
                "No Groupable Plots",
                "No plots found that can be grouped by device.\n"
                "Make sure plots are configured and contain signals from devices.",
            )
            return

        # Create groups
        count = 0
        for device_id, plots in device_plots.items():
            # Check if group already exists
            group_id = f"group_{device_id}"
            if any(g.get("id") == group_id for g in self.plot_groups):
                continue

            # Find device name
            device = next((d for d in self.devices if d.get("id") == device_id), None)
            device_name = device_id.upper() if device else device_id

            self.plot_groups.append(
                {
                    "id": group_id,
                    "name": f"{device_name} Measurements",
                    "plots": copy.deepcopy(plots),
                    "enabled": True,
                }
            )
            count += 1

        if count > 0:
            self._refresh_groups_table()
            self.config_changed.emit()
            QtWidgets.QMessageBox.information(
                self, "Success", f"Created {count} plot group(s) by device."
            )
        else:
            QtWidgets.QMessageBox.information(
                self, "Already Exists", "All device groups already exist."
            )

    def _apply_ui_preset(self, preset_name: str):
        """Apply UI configuration preset for different experiment durations."""
        if not self._ensure_editable():
            return
        presets = {
            "short": {
                "window_seconds": 3600,  # 1 hour
                "max_points": 10000,
                "display_points": 2000,
                "ingest_nth": 1,
                "refresh_hz": 30,
                "queue_size": 8,
                "decimation": "minmax",
            },
            "medium": {
                "window_seconds": 43200,  # 12 hours
                "max_points": 50000,
                "display_points": 2000,
                "ingest_nth": 1,
                "refresh_hz": 20,
                "queue_size": 8,
                "decimation": "lttb",
            },
            "long": {
                "window_seconds": 86400,  # 24 hours
                "max_points": 100000,
                "display_points": 2000,
                "ingest_nth": 2,
                "refresh_hz": 5,
                "queue_size": 8,
                "decimation": "lttb",
            },
            "verylong": {
                "window_seconds": 259200,  # 72 hours
                "max_points": 300000,
                "display_points": 2000,
                "ingest_nth": 4,  # Subsample every 4th point
                "refresh_hz": 3,
                "queue_size": 12,
                "decimation": "lttb",
            },
        }

        if preset_name not in presets:
            return

        preset = presets[preset_name]

        # Apply values
        self.window_seconds_spin.setValue(preset["window_seconds"])
        self.max_points_spin.setValue(preset["max_points"])
        self.display_points_spin.setValue(preset["display_points"])
        self.ingest_nth_spin.setValue(preset["ingest_nth"])
        self.refresh_hz_spin.setValue(preset["refresh_hz"])
        self.queue_size_spin.setValue(preset["queue_size"])

        # Find decimation index
        idx = self.decimation_combo.findData(preset["decimation"])
        if idx >= 0:
            self.decimation_combo.setCurrentIndex(idx)

        self.config_changed.emit()

        # Show helpful message
        messages = {
            "short": "Short run (1h): Fast refresh, standard settings",
            "medium": "Medium run (12h): Balanced settings",
            "long": "Long run (24h rolling): Indefinite run with stability-focused subsampling",
            "verylong": "Very long run (72h rolling): Indefinite run with aggressive UI load shedding",
        }

        QtWidgets.QMessageBox.information(
            self,
            "Preset Applied",
            f"{messages.get(preset_name)}\n\n"
            f"Window: {preset['window_seconds']}s ({preset['window_seconds'] // 3600}h)\n"
            f"Storage: {preset['max_points']} points\n"
            f"Display: {preset['display_points']} points\n"
            f"Refresh: {preset['refresh_hz']} Hz\n"
            f"Ingest Every: {preset['ingest_nth']}\n"
            f"Mailbox: {preset['queue_size']}",
        )

    def clear_configuration(self) -> None:
        if not self._ensure_editable():
            return
        self.load_config({})
        self.config_changed.emit()

    def get_full_config(self) -> Dict[str, Any]:
        normalized_devices = [self._normalize_device_entry(device) for device in self.devices]
        output_devices = [self._serialize_device_entry(device) for device in normalized_devices]
        devices_by_id = {device["id"]: device for device in normalized_devices if device.get("id")}

        # Merge device-level options into signal read options so drivers can consume
        # globally-scoped defaults without UI-specific coupling.
        processed_signals = []
        for sig in self.signals:
            sig_copy = copy.deepcopy(sig)
            device_id = sig_copy.get("device")
            if device_id:
                dev = devices_by_id.get(device_id)
                if dev and "options" in dev:
                    read_opts = sig_copy.setdefault("read", {}).setdefault("options", {})
                    for k, v in dev["options"].items():
                        if k not in read_opts:
                            read_opts[k] = v
            processed_signals.append(sig_copy)

        debug_ui_cfg = self.debug_ui_widget.get_config()
        csv_cfg = self.csv_widget.get_config()
        ui_cfg = {
            "enabled": True,
            "refresh_hz": self.refresh_hz_spin.value(),
            "window_seconds": self.window_seconds_spin.value(),
            "max_points": self.max_points_spin.value(),
            "display_points": self.display_points_spin.value(),
            "ingest_nth": self.ingest_nth_spin.value(),
            "queue_size": self.queue_size_spin.value(),
            "decimation": self.decimation_combo.currentData(),
            "debug_monitor": debug_ui_cfg["debug_monitor"],
            "debug_monitor_refresh_hz": debug_ui_cfg["debug_monitor_refresh_hz"],
            "debug_lag_warn_s": debug_ui_cfg["debug_lag_warn_s"],
            "debug_lag_critical_s": debug_ui_cfg["debug_lag_critical_s"],
            "debug_queue_warn_percent": debug_ui_cfg["debug_queue_warn_percent"],
            "debug_dropped_warn": debug_ui_cfg["debug_dropped_warn"],
            "debug_stale_warn_s": debug_ui_cfg["debug_stale_warn_s"],
            "debug_metrics_csv": debug_ui_cfg["debug_metrics_csv"],
            "debug_metrics_filename": debug_ui_cfg["debug_metrics_filename"],
            "debug_metrics_directory": debug_ui_cfg["debug_metrics_directory"],
            "plots": self.plots,
            "groups": self.plot_groups,
        }
        return {
            "devices": output_devices,
            "signals": processed_signals,
            "csv_sink": csv_cfg,
            "stream": self._normalize_stream_config(
                self.stream_config,
                csv_enabled=bool(csv_cfg.get("enabled", True)),
                ui_enabled=bool(ui_cfg.get("enabled", False)),
            ),
            "notifications": self.notifications_widget.get_config(),
            "ui": ui_cfg,
            "plugins": {"search_path": list(self.plugin_search_paths), "global_plugins": self.plugins},
        }

    def get_notification_runtime_secrets(self) -> Dict[str, Any]:
        return dict(self.notifications_widget.get_runtime_secrets())

    def load_config(self, config: Dict[str, Any]):
        if self._runtime_locked:
            QtWidgets.QMessageBox.warning(
                self,
                "Acquisition Running",
                "Cannot load configuration while acquisition is active.",
            )
            return
        self.devices = [
            self._normalize_device_entry(device)
            for device in (config.get("devices", []) or [])
            if isinstance(device, dict)
        ]
        self.signals = config.get("signals", [])
        ui_config = config.get("ui", {})
        self.plots = ui_config.get("plots", [])
        self.plot_groups = ui_config.get("groups", [])

        self.refresh_hz_spin.setValue(ui_config.get("refresh_hz", 30))
        self.window_seconds_spin.setValue(ui_config.get("window_seconds", 60))
        self.max_points_spin.setValue(ui_config.get("max_points", 10000))
        self.display_points_spin.setValue(ui_config.get("display_points", 2000))
        self.ingest_nth_spin.setValue(ui_config.get("ingest_nth", 1))
        self.queue_size_spin.setValue(ui_config.get("queue_size", 8))
        self.debug_ui_widget.set_config(ui_config)

        # Load decimation
        decimation = ui_config.get("decimation", "minmax")
        idx = self.decimation_combo.findData(decimation)
        if idx >= 0:
            self.decimation_combo.setCurrentIndex(idx)

        self.csv_config = config.get(
            "csv_sink",
            {
                "enabled": True,
                "directory": "data",
                "filename": "labdaq.csv",
                "flush_every": 50,
                "topic_prefix": "data.",
            },
        )
        self.csv_widget.set_config(self.csv_config)
        self.stream_config = self._normalize_stream_config(
            config.get("stream"),
            csv_enabled=bool(self.csv_config.get("enabled", True)),
            ui_enabled=bool(ui_config.get("enabled", False)),
        )
        self.notifications_config = copy.deepcopy(
            config.get("notifications", self._default_notifications_config())
        )
        self.notifications_widget.set_config(self.notifications_config)

        plugins_config = config.get("plugins", {})
        if isinstance(plugins_config, list):
            # Handle legacy or simple list format if any
            self.plugins = plugins_config
            self.plugin_search_paths = []
        else:
            self.plugins = plugins_config.get("global_plugins", [])
            self.plugin_search_paths = [
                str(path).strip()
                for path in plugins_config.get("search_path", [])
                if str(path).strip()
            ]

        self._refresh_device_table()
        self._refresh_signal_table()
        self._refresh_plugin_search_path_list()
        self._refresh_plugin_table()
        self._refresh_plot_table()
        self._refresh_groups_table()
