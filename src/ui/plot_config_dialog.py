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

class PlotConfigDialog(QtWidgets.QDialog):
    def __init__(self, signals: List[Dict[str, Any]], parent=None, plot_data=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.signals = signals
        self.plot_data = plot_data or {}
        self.setWindowTitle("Configure Plot")
        self.resize(650, 750)  # Slightly taller for new layout
        self._setup_ui()
        self._load_data()

    def _setup_ui(self):
        layout = QtWidgets.QFormLayout(self)
        layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)

        self.title_edit = QtWidgets.QLineEdit()
        self.title_edit.setToolTip("Chart title displayed at the top.")
        layout.addRow("Plot Title:", self.title_edit)

        self.x_label_edit = QtWidgets.QLineEdit()
        self.x_label_edit.setToolTip("Label for the horizontal axis.")
        layout.addRow("X Axis Label:", self.x_label_edit)

        self.y_label_edit = QtWidgets.QLineEdit()
        self.y_label_edit.setToolTip("Label for the vertical axis.")
        layout.addRow("Y Axis Label:", self.y_label_edit)

        self.y_min_spin = FormattedDoubleSpinBox()
        self.y_min_spin.setRange(-1e9, 1e9)
        self.y_min_spin.setValue(0)
        self.y_min_check = QtWidgets.QCheckBox("Enable Y Min")
        self.y_min_check.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
        self.y_min_check.toggled.connect(self.y_min_spin.setEnabled)
        self.y_min_spin.setEnabled(False)
        self.y_min_spin.setToolTip("Fixed minimum value for vertical axis. Uncheck to auto-scale.")

        y_min_layout = QtWidgets.QHBoxLayout()
        y_min_layout.addWidget(self.y_min_check)
        y_min_layout.addWidget(self.y_min_spin)
        layout.addRow("Y Min:", y_min_layout)

        self.y_max_spin = FormattedDoubleSpinBox()
        self.y_max_spin.setRange(-1e9, 1e9)
        self.y_max_spin.setValue(10)
        self.y_max_check = QtWidgets.QCheckBox("Enable Y Max")
        self.y_max_check.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
        self.y_max_check.toggled.connect(self.y_max_spin.setEnabled)
        self.y_max_spin.setEnabled(False)
        self.y_max_spin.setToolTip("Fixed maximum value for vertical axis. Uncheck to auto-scale.")

        y_max_layout = QtWidgets.QHBoxLayout()
        y_max_layout.addWidget(self.y_max_check)
        y_max_layout.addWidget(self.y_max_spin)
        layout.addRow("Y Max:", y_max_layout)

        # Curves/Signals Selection - Use table like constant lines for consistency
        signals_group = QtWidgets.QGroupBox("Signals to Plot")
        signals_layout = QtWidgets.QVBoxLayout()

        self.curves_table = QtWidgets.QTableWidget()
        self.curves_table.setColumnCount(2)
        self.curves_table.setHorizontalHeaderLabels(["Signal ID", "Include"])
        self.curves_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        self.curves_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.curves_table.verticalHeader().setVisible(False)
        self.curves_table.setMinimumHeight(300)  # Much taller for scrolling through many signals
        self.curves_table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)

        # Populate with signals
        self.curves_table.setRowCount(len(self.signals))
        for i, sig in enumerate(self.signals):
            # Signal ID (non-editable)
            id_item = QtWidgets.QTableWidgetItem(sig['id'])
            id_item.setFlags(id_item.flags() & ~QtCore.Qt.ItemIsEditable)
            self.curves_table.setItem(i, 0, id_item)

            # Checkbox for inclusion
            checkbox = QtWidgets.QCheckBox()
            checkbox.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
            checkbox_widget = QtWidgets.QWidget()
            checkbox_layout = QtWidgets.QHBoxLayout(checkbox_widget)
            checkbox_layout.addWidget(checkbox)
            checkbox_layout.setAlignment(QtCore.Qt.AlignCenter)
            checkbox_layout.setContentsMargins(0, 0, 0, 0)
            self.curves_table.setCellWidget(i, 1, checkbox_widget)

        signals_layout.addWidget(self.curves_table)
        signals_group.setLayout(signals_layout)
        layout.addRow(signals_group)

        # Constant Lines Section
        const_lines_group = QtWidgets.QGroupBox("Constant Threshold Lines")
        const_lines_layout = QtWidgets.QVBoxLayout()

        # Table for constant lines
        self.const_lines_table = QtWidgets.QTableWidget()
        self.const_lines_table.setColumnCount(4)
        self.const_lines_table.setHorizontalHeaderLabels(["Value", "Label", "Color", "Style"])
        self.const_lines_table.horizontalHeader().setStretchLastSection(False)
        self.const_lines_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.const_lines_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        self.const_lines_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        self.const_lines_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        self.const_lines_table.setMinimumHeight(200)
        self.const_lines_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.const_lines_table.verticalHeader().setDefaultSectionSize(60)  # Even taller rows to fit text properly
        const_lines_layout.addWidget(self.const_lines_table)

        # Buttons for managing constant lines
        const_btns_layout = QtWidgets.QHBoxLayout()
        self.btn_add_const = QtWidgets.QPushButton("Add Line")
        self.btn_add_const.clicked.connect(self._add_constant_line)
        self.btn_remove_const = QtWidgets.QPushButton("Remove Line")
        self.btn_remove_const.clicked.connect(self._remove_constant_line)
        const_btns_layout.addWidget(self.btn_add_const)
        const_btns_layout.addWidget(self.btn_remove_const)
        const_btns_layout.addStretch()
        const_lines_layout.addLayout(const_btns_layout)

        const_lines_group.setLayout(const_lines_layout)
        layout.addRow(const_lines_group)

        btn_box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        btn_box.accepted.connect(self.accept)
        btn_box.rejected.connect(self.reject)
        layout.addRow(btn_box)

        # Setup shortcuts
        setup_table_shortcuts(self.const_lines_table, delete_slot=self._remove_constant_line)

    def _add_constant_line(self):
        """Add a new constant line to the table."""
        row = self.const_lines_table.rowCount()
        self.const_lines_table.insertRow(row)

        # Value input - use QLineEdit with validator instead of spinbox (better UX, no zero-filling)
        value_edit = QtWidgets.QLineEdit()
        value_edit.setText("0.0")
        value_edit.setValidator(QtGui.QDoubleValidator(-1e9, 1e9, 10))  # Allow up to 10 decimals
        value_edit.setPlaceholderText("Enter value...")
        value_edit.setMinimumWidth(120)
        value_edit.setMaximumWidth(180)
        value_edit.setMinimumHeight(35)  # Explicit height to fit text properly
        self.const_lines_table.setCellWidget(row, 0, value_edit)

        # Label edit
        label_edit = QtWidgets.QLineEdit()
        label_edit.setPlaceholderText("Optional label")
        label_edit.setMinimumHeight(35)  # Match other inputs
        self.const_lines_table.setCellWidget(row, 1, label_edit)

        # Color combo - make it clear it's a dropdown
        color_combo = QtWidgets.QComboBox()
        color_combo.setMinimumHeight(35)  # Taller for better visibility
        color_combo.setMinimumWidth(100)  # Wider to show full text
        colors = [
            ("Red", "#ff3860"),
            ("Green", "#48c774"),
            ("Blue", "#209cee"),
            ("Yellow", "#ffdd57"),
            ("Orange", "#ff9f1c"),
            ("Purple", "#b86bff"),
            ("Gray", "#888888"),
            ("White", "#f5f7fa"),
        ]
        for color_name, color_hex in colors:
            color_combo.addItem(color_name, color_hex)
        self.const_lines_table.setCellWidget(row, 2, color_combo)

        # Style combo
        style_combo = QtWidgets.QComboBox()
        style_combo.setMinimumHeight(35)  # Match other inputs
        style_combo.setMinimumWidth(100)  # Wider to show full text
        style_combo.addItem("Solid", "solid")
        style_combo.addItem("Dashed", "dash")
        style_combo.addItem("Dotted", "dot")
        self.const_lines_table.setCellWidget(row, 3, style_combo)

    def _remove_constant_line(self):
        """Remove selected constant line from the table."""
        current_row = self.const_lines_table.currentRow()
        if current_row >= 0:
            self.const_lines_table.removeRow(current_row)

    def _load_data(self):
        self.title_edit.setText(self.plot_data.get("title", ""))
        self.x_label_edit.setText(self.plot_data.get("x_axis_label", ""))
        self.y_label_edit.setText(self.plot_data.get("y_axis_label", ""))

        if "y_min" in self.plot_data and self.plot_data["y_min"] is not None:
            self.y_min_check.setChecked(True)
            self.y_min_spin.setValue(self.plot_data["y_min"])

        if "y_max" in self.plot_data and self.plot_data["y_max"] is not None:
            self.y_max_check.setChecked(True)
            self.y_max_spin.setValue(self.plot_data["y_max"])

        curves = self.plot_data.get("curves", [])
        curve_ids = [c["signal_id"] for c in curves]
        for i in range(self.curves_table.rowCount()):
            signal_id = self.curves_table.item(i, 0).text()
            if signal_id in curve_ids:
                checkbox_widget = self.curves_table.cellWidget(i, 1)
                if checkbox_widget:
                    checkbox = checkbox_widget.findChild(QtWidgets.QCheckBox)
                    if checkbox:
                        checkbox.setChecked(True)

        # Load constant lines
        const_lines = self.plot_data.get("constant_lines", [])
        print(f"DEBUG: Loading {len(const_lines)} constant lines from plot_data")  # Debug
        for const_line in const_lines:
            print(f"DEBUG: Loading line: {const_line}")  # Debug
            row = self.const_lines_table.rowCount()
            self.const_lines_table.insertRow(row)

            # Value - use QLineEdit
            value_edit = QtWidgets.QLineEdit()
            value_edit.setText(str(const_line.get("value", 0.0)))
            value_edit.setValidator(QtGui.QDoubleValidator(-1e9, 1e9, 10))
            value_edit.setPlaceholderText("Enter value...")
            value_edit.setMinimumWidth(120)
            value_edit.setMaximumWidth(180)
            value_edit.setMinimumHeight(35)  # Match _add_constant_line
            self.const_lines_table.setCellWidget(row, 0, value_edit)

            # Label
            label_edit = QtWidgets.QLineEdit()
            label_edit.setText(const_line.get("label", ""))
            label_edit.setMinimumHeight(35)  # Match _add_constant_line
            self.const_lines_table.setCellWidget(row, 1, label_edit)

            # Color
            color_combo = QtWidgets.QComboBox()
            color_combo.setMinimumHeight(35)  # Match _add_constant_line
            color_combo.setMinimumWidth(100)  # Match _add_constant_line
            colors = [
                ("Red", "#ff3860"),
                ("Green", "#48c774"),
                ("Blue", "#209cee"),
                ("Yellow", "#ffdd57"),
                ("Orange", "#ff9f1c"),
                ("Purple", "#b86bff"),
                ("Gray", "#888888"),
                ("White", "#f5f7fa"),
            ]
            saved_color = const_line.get("color", "#888888")
            for color_name, color_hex in colors:
                color_combo.addItem(color_name, color_hex)
                if color_hex == saved_color:
                    color_combo.setCurrentText(color_name)
            self.const_lines_table.setCellWidget(row, 2, color_combo)

            # Style
            style_combo = QtWidgets.QComboBox()
            style_combo.setMinimumHeight(35)  # Match _add_constant_line
            style_combo.setMinimumWidth(100)  # Match _add_constant_line
            style_combo.addItem("Solid", "solid")
            style_combo.addItem("Dashed", "dash")
            style_combo.addItem("Dotted", "dot")
            saved_style = const_line.get("style", "solid")
            if saved_style == "dash":
                style_combo.setCurrentText("Dashed")
            elif saved_style == "dot":
                style_combo.setCurrentText("Dotted")
            else:
                style_combo.setCurrentText("Solid")
            self.const_lines_table.setCellWidget(row, 3, style_combo)

    def get_config(self) -> Dict[str, Any]:
        # Collect selected curves from table
        curves = []
        for i in range(self.curves_table.rowCount()):
            checkbox_widget = self.curves_table.cellWidget(i, 1)
            if checkbox_widget:
                checkbox = checkbox_widget.findChild(QtWidgets.QCheckBox)
                if checkbox and checkbox.isChecked():
                    signal_id = self.curves_table.item(i, 0).text()
                    curves.append({"signal_id": signal_id})

        # Collect constant lines
        constant_lines = []
        for row in range(self.const_lines_table.rowCount()):
            value_edit = self.const_lines_table.cellWidget(row, 0)
            label_edit = self.const_lines_table.cellWidget(row, 1)
            color_combo = self.const_lines_table.cellWidget(row, 2)
            style_combo = self.const_lines_table.cellWidget(row, 3)

            if value_edit and color_combo and style_combo:
                try:
                    value = float(value_edit.text())
                except ValueError:
                    value = 0.0

                print(f"DEBUG: Saving constant line row {row}: value={value}")  # Debug
                const_line = {
                    "value": value,
                    "color": color_combo.currentData(),
                    "style": style_combo.currentData()
                }
                if label_edit and label_edit.text():
                    const_line["label"] = label_edit.text()
                constant_lines.append(const_line)

        print(f"DEBUG: Total constant lines collected: {len(constant_lines)}")  # Debug
        if constant_lines:
            print(f"DEBUG: Constant lines: {constant_lines}")  # Debug

        config = {
            "id": f"plot_{len(curves)}_{id(self)}",  # Simple ID generation
            "title": self.title_edit.text(),
            "x_axis_label": self.x_label_edit.text(),
            "y_axis_label": self.y_label_edit.text(),
            "y_min": self.y_min_spin.value() if self.y_min_check.isChecked() else None,
            "y_max": self.y_max_spin.value() if self.y_max_check.isChecked() else None,
            "curves": curves
        }

        # Only add constant_lines if there are any
        if constant_lines:
            config["constant_lines"] = constant_lines

        return config


