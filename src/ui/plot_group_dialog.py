"""UI dialog for LabDAQ configuration."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

import numpy as np
import pyvisa
from PyQt5 import QtCore, QtGui, QtWidgets
from src.core.models import ReadMode, ReadSettings
from src.drivers.registry import (
    discover_driver_cls,
    get_driver_class,
    get_driver_name,
    list_registered_drivers,
)
from src.drivers.session.visa_session import VisaSession
from src.plugins.registry import get_plugin_class, list_registered_plugins
from src.ui.common_controls import (
    FormattedDoubleSpinBox,
    FormattedSpinBox,
    create_help_label,
    format_number_with_spaces,
    setup_table_shortcuts,
)
from src.ui.theme import configure_table_modern

logger = logging.getLogger(__name__)

class PlotGroupDialog(QtWidgets.QDialog):
    """Dialog for creating/editing plot groups."""

    def __init__(self, parent=None, group_data=None, available_plots=None, global_ui_defaults=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.group_data = group_data or {}
        self.available_plots = available_plots or []
        self.global_ui_defaults = global_ui_defaults or {}
        self.setWindowTitle("Configure Plot Group")
        self.resize(700, 600)
        self._setup_ui()
        self._load_data()

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        # Basic info
        info_layout = QtWidgets.QFormLayout()

        self.id_edit = QtWidgets.QLineEdit()
        self.id_edit.setPlaceholderText("e.g., group_dmm")
        info_layout.addRow("Group ID:", self.id_edit)

        self.name_edit = QtWidgets.QLineEdit()
        self.name_edit.setPlaceholderText("e.g., DMM Measurements")
        info_layout.addRow("Window Name:", self.name_edit)

        self.enabled_cb = QtWidgets.QCheckBox("Enabled")
        self.enabled_cb.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
        self.enabled_cb.setChecked(True)
        info_layout.addRow("", self.enabled_cb)

        layout.addLayout(info_layout)

        # Plot selection
        plots_group = QtWidgets.QGroupBox("Plots in this Group")
        plots_layout = QtWidgets.QVBoxLayout(plots_group)

        help_label = QtWidgets.QLabel(
            "Select which plots to display in this window. "
            "Each plot can contain multiple signals as curves."
        )
        help_label.setStyleSheet("color: #9D9D9D; font-style: italic; font-size: 9pt;")
        help_label.setWordWrap(True)
        plots_layout.addWidget(help_label)

        self.plot_list = QtWidgets.QListWidget()
        self.plot_list.setSelectionMode(QtWidgets.QAbstractItemView.MultiSelection)
        # Set minimum height to show ~20 items without scrolling
        self.plot_list.setMinimumHeight(400)
        for plot in self.available_plots:
            title = plot.get("title", "Untitled Plot")
            curves = plot.get("curves", [])
            signal_count = len(curves)
            display_text = f"{title} ({signal_count} signal{'s' if signal_count != 1 else ''})"
            item = QtWidgets.QListWidgetItem(display_text)
            item.setData(QtCore.Qt.UserRole, plot)  # Store plot data
            self.plot_list.addItem(item)
        plots_layout.addWidget(self.plot_list)

        layout.addWidget(plots_group)

        # Advanced settings (optional overrides)
        advanced_group = QtWidgets.QGroupBox("Advanced Settings (Optional Overrides)")
        advanced_layout = QtWidgets.QFormLayout(advanced_group)

        # Refresh rate override
        refresh_layout = QtWidgets.QHBoxLayout()
        self.refresh_override_cb = QtWidgets.QCheckBox("Override Global")
        self.refresh_override_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.refresh_hz_spin = FormattedDoubleSpinBox()
        self.refresh_hz_spin.setRange(0.1, 120.0)
        self.refresh_hz_spin.setValue(float(self.global_ui_defaults.get("refresh_hz", 30.0)))
        self.refresh_hz_spin.setSuffix(" Hz")
        self.refresh_hz_spin.setEnabled(False)
        self.refresh_override_cb.toggled.connect(self.refresh_hz_spin.setEnabled)
        refresh_layout.addWidget(self.refresh_hz_spin)
        refresh_layout.addWidget(self.refresh_override_cb)
        advanced_layout.addRow("Refresh Rate:", refresh_layout)

        # Window size override
        window_layout = QtWidgets.QHBoxLayout()
        self.window_override_cb = QtWidgets.QCheckBox("Override Global")
        self.window_override_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.window_seconds_spin = FormattedSpinBox()
        self.window_seconds_spin.setRange(60, 172800)
        self.window_seconds_spin.setValue(int(self.global_ui_defaults.get("window_seconds", 60)))
        self.window_seconds_spin.setSuffix(" s")
        self.window_seconds_spin.setEnabled(False)
        self.window_override_cb.toggled.connect(self.window_seconds_spin.setEnabled)
        window_layout.addWidget(self.window_seconds_spin)
        window_layout.addWidget(self.window_override_cb)
        advanced_layout.addRow("Window Size:", window_layout)

        # Max Points with inherit option
        max_points_layout = QtWidgets.QHBoxLayout()
        self.max_points_spin = FormattedSpinBox()
        self.max_points_spin.setRange(100, 100000)
        self.max_points_spin.setValue(int(self.global_ui_defaults.get("max_points", 10000)))
        max_points_layout.addWidget(self.max_points_spin)

        self.max_points_auto_cb = QtWidgets.QCheckBox("Inherit Global")
        self.max_points_auto_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.max_points_auto_cb.setToolTip("Use the global max points setting for this group.")
        self.max_points_auto_cb.setChecked(True)
        self.max_points_auto_cb.toggled.connect(self._on_max_points_auto_toggled)
        max_points_layout.addWidget(self.max_points_auto_cb)
        advanced_layout.addRow("Max Points:", max_points_layout)

        # Queue Size with inherit option
        queue_size_layout = QtWidgets.QHBoxLayout()
        self.queue_size_spin = FormattedSpinBox()
        self.queue_size_spin.setRange(1, 64)
        self.queue_size_spin.setValue(int(self.global_ui_defaults.get("queue_size", 2)))
        queue_size_layout.addWidget(self.queue_size_spin)

        self.queue_size_auto_cb = QtWidgets.QCheckBox("Inherit Global")
        self.queue_size_auto_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.queue_size_auto_cb.setToolTip("Use the global queue size setting for this group.")
        self.queue_size_auto_cb.setChecked(True)
        self.queue_size_auto_cb.toggled.connect(self._on_queue_size_auto_toggled)
        queue_size_layout.addWidget(self.queue_size_auto_cb)
        advanced_layout.addRow("Queue Size:", queue_size_layout)

        layout.addWidget(advanced_group)
        self.advanced_group = advanced_group

        # Initialize auto states
        self._on_max_points_auto_toggled(True)
        self._on_queue_size_auto_toggled(True)

        # Buttons
        btn_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btn_box.accepted.connect(self.accept)
        btn_box.rejected.connect(self.reject)
        layout.addWidget(btn_box)

    def _on_max_points_auto_toggled(self, checked):
        """Handle max points inherit checkbox toggle."""
        self.max_points_spin.setEnabled(not checked)

    def _on_queue_size_auto_toggled(self, checked):
        """Handle queue size inherit checkbox toggle."""
        self.queue_size_spin.setEnabled(not checked)

    def _load_data(self):
        if not self.group_data:
            return

        self.id_edit.setText(self.group_data.get("id", ""))
        self.name_edit.setText(self.group_data.get("name", ""))
        self.enabled_cb.setChecked(self.group_data.get("enabled", True))

        # Select plots that are in this group
        selected_plots = self.group_data.get("plots", [])
        selected_titles = {p.get("title") for p in selected_plots}

        for i in range(self.plot_list.count()):
            item = self.plot_list.item(i)
            plot_data = item.data(QtCore.Qt.UserRole)
            if plot_data.get("title") in selected_titles:
                item.setSelected(True)

        # Advanced settings
        if "refresh_hz" in self.group_data:
            self.refresh_override_cb.setChecked(True)
            self.refresh_hz_spin.setValue(self.group_data["refresh_hz"])
        else:
            self.refresh_override_cb.setChecked(False)
            self.refresh_hz_spin.setValue(float(self.global_ui_defaults.get("refresh_hz", 30.0)))

        if "window_seconds" in self.group_data:
            self.window_override_cb.setChecked(True)
            self.window_seconds_spin.setValue(self.group_data["window_seconds"])
        else:
            self.window_override_cb.setChecked(False)
            self.window_seconds_spin.setValue(int(self.global_ui_defaults.get("window_seconds", 60)))

        # Max points with inherit detection
        if "max_points" in self.group_data:
            self.max_points_auto_cb.setChecked(False)
            self.max_points_spin.setValue(self.group_data["max_points"])
        else:
            self.max_points_auto_cb.setChecked(True)
            self.max_points_spin.setValue(int(self.global_ui_defaults.get("max_points", 10000)))

        # Queue size with inherit detection
        if "queue_size" in self.group_data:
            self.queue_size_auto_cb.setChecked(False)
            self.queue_size_spin.setValue(self.group_data["queue_size"])
        else:
            self.queue_size_auto_cb.setChecked(True)
            self.queue_size_spin.setValue(int(self.global_ui_defaults.get("queue_size", 2)))

    def get_config(self) -> Dict[str, Any]:
        selected_items = self.plot_list.selectedItems()
        plots = [item.data(QtCore.Qt.UserRole) for item in selected_items]

        config = {
            "id": self.id_edit.text() or f"group_{int(time.time())}",
            "name": self.name_edit.text() or "Unnamed Group",
            "plots": plots,
            "enabled": self.enabled_cb.isChecked()
        }

        if self.refresh_override_cb.isChecked():
            config["refresh_hz"] = self.refresh_hz_spin.value()
        if self.window_override_cb.isChecked():
            config["window_seconds"] = self.window_seconds_spin.value()

        # Only include max_points if not using auto
        if not self.max_points_auto_cb.isChecked():
            config["max_points"] = self.max_points_spin.value()

        # Only include queue_size if not using auto
        if not self.queue_size_auto_cb.isChecked():
            config["queue_size"] = self.queue_size_spin.value()

        return config


