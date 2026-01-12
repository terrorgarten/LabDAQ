from __future__ import annotations

import copy
import logging
import time
from typing import Any, Dict, List

import numpy as np
import pyvisa
from PyQt5 import QtCore, QtWidgets, QtGui

from src.core.models import ReadSettings, ReadMode
from src.drivers.registry import get_driver_class, list_registered_drivers
from src.drivers.session.visa_session import VisaSession
from src.plugins.registry import list_registered_plugins, get_plugin_class
from src.ui.theme import configure_table_modern


logger = logging.getLogger(__name__)


class SignalConfigDialog(QtWidgets.QDialog):
    def __init__(self, devices: List[Dict[str, Any]], parent=None, signal_data=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.devices = devices
        self.signal_data = signal_data or {}
        self.setWindowTitle("Configure Signal")
        self.resize(500, 400)
        self._setup_ui()
        self._load_data()

    def _setup_ui(self):
        layout = QtWidgets.QFormLayout(self)
        layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.setLabelAlignment(QtCore.Qt.AlignRight)
        layout.setFormAlignment(QtCore.Qt.AlignHCenter | QtCore.Qt.AlignTop)
        layout.setSpacing(10)

        # Signal ID
        self.id_edit = QtWidgets.QLineEdit()
        self.id_edit.setPlaceholderText("e.g. voltage_monitor")
        layout.addRow("Signal ID:", self.id_edit)

        # Device Selection
        self.device_combo = QtWidgets.QComboBox()
        for dev in self.devices:
            driver = dev.get('driver', 'unknown')
            self.device_combo.addItem(f"{dev['id']} ({driver})", dev['id'])
        self.device_combo.currentIndexChanged.connect(self._on_device_changed)
        layout.addRow("Device:", self.device_combo)

        # Channel Selection
        self.channel_combo = QtWidgets.QComboBox()
        layout.addRow("Channel:", self.channel_combo)

        # Mode Selection
        self.mode_combo = QtWidgets.QComboBox()
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        layout.addRow("Mode:", self.mode_combo)

        # Sensor Type (Lake Shore)
        self.sensor_type_label = QtWidgets.QLabel("Sensor Type:")
        self.sensor_type_combo = QtWidgets.QComboBox()
        layout.addRow(self.sensor_type_label, self.sensor_type_combo)

        # Units (Lake Shore)
        self.units_label = QtWidgets.QLabel("Units:")
        self.units_combo = QtWidgets.QComboBox()
        layout.addRow(self.units_label, self.units_combo)

        # Range Selection
        self.range_combo = QtWidgets.QComboBox()
        layout.addRow("Range:", self.range_combo)

        # NPLC Selection
        self.nplc_combo = QtWidgets.QComboBox()
        layout.addRow("NPLC:", self.nplc_combo)

        # Rate
        self.rate_spin = QtWidgets.QDoubleSpinBox()
        self.rate_spin.setRange(0.001, 100000.0)
        self.rate_spin.setValue(1.0)
        layout.addRow("Rate (Hz):", self.rate_spin)

        # Buttons
        btn_box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        btn_box.accepted.connect(self.validate_and_accept)
        btn_box.rejected.connect(self.reject)
        layout.addRow(btn_box)

    def validate_and_accept(self):
        if not self.id_edit.text().strip():
            QtWidgets.QMessageBox.warning(self, "Validation Error", "Signal ID cannot be empty.")
            return
        self.accept()

    def _get_current_driver_caps(self) -> Dict[str, Any]:
        dev_id = self.device_combo.currentData()
        for dev in self.devices:
            if dev['id'] == dev_id:
                driver_name = dev['driver']
                try:
                    cls = get_driver_class(driver_name)
                    if cls is None:
                        logger.error(f"Driver class not found for '{driver_name}'")
                        return {}
                    return cls.get_capabilities()
                except Exception as e:
                    logger.error(f"Error getting capabilities for {driver_name}: {e}", exc_info=True)
                    return {}
        return {}

    def _on_device_changed(self):
        caps = self._get_current_driver_caps()
        
        # Update Channels
        self.channel_combo.clear()
        channels = caps.get("channels", [])
        self.channel_combo.addItems(channels)

        # Update Modes
        self.mode_combo.clear()
        modes = caps.get("modes", {})
        for name, scpi in modes.items():
            self.mode_combo.addItem(name, scpi)
        
        # Update Sensor Types (Lake Shore)
        sensor_types = caps.get("sensor_types", [])
        has_sensors = len(sensor_types) > 0
        self.sensor_type_label.setVisible(has_sensors)
        self.sensor_type_combo.setVisible(has_sensors)
        self.sensor_type_combo.clear()
        if has_sensors:
            self.sensor_type_combo.addItems(sensor_types)

        # Update Units (Lake Shore)
        units = caps.get("units", [])
        has_units = len(units) > 0
        self.units_label.setVisible(has_units)
        self.units_combo.setVisible(has_units)
        self.units_combo.clear()
        if has_units:
            self.units_combo.addItems(units)

        # Update NPLC
        self.nplc_combo.clear()
        nplcs = caps.get("nplc", [])
        for n in nplcs:
            self.nplc_combo.addItem(str(n), n)
            
        # Set defaults
        defaults = caps.get("defaults", {})
        if "nplc" in defaults:
            idx = self.nplc_combo.findText(str(defaults["nplc"]))
            if idx >= 0: self.nplc_combo.setCurrentIndex(idx)
        if "mode" in defaults:
            idx = self.mode_combo.findText(defaults["mode"])
            if idx >= 0: self.mode_combo.setCurrentIndex(idx)
        if "sensor_type" in defaults:
            idx = self.sensor_type_combo.findText(defaults["sensor_type"])
            if idx >= 0: self.sensor_type_combo.setCurrentIndex(idx)
        if "units" in defaults:
            idx = self.units_combo.findText(defaults["units"])
            if idx >= 0: self.units_combo.setCurrentIndex(idx)

        self._on_mode_changed()

    def _on_mode_changed(self):
        caps = self._get_current_driver_caps()
        mode = self.mode_combo.currentText()
        
        self.range_combo.clear()
        self.range_combo.addItem("AUTO")
        
        ranges_map = caps.get("ranges", {})
        if mode in ranges_map:
            self.range_combo.addItems(ranges_map[mode])

    def _load_data(self):
        if not self.signal_data:
            self._on_device_changed()
            return

        self.id_edit.setText(self.signal_data.get("id", ""))
        
        dev_idx = self.device_combo.findData(self.signal_data.get("device"))
        if dev_idx >= 0:
            self.device_combo.setCurrentIndex(dev_idx)
            # Force update of dependent combos immediately
            self._on_device_changed()
            
        ch_idx = self.channel_combo.findText(str(self.signal_data.get("channel")))
        if ch_idx >= 0: self.channel_combo.setCurrentIndex(ch_idx)
        
        read_opts = self.signal_data.get("read", {})
        
        # Mode might be stored as SCPI or friendly name, we try to match friendly name first
        # But here we just select by text if possible
        # In a real app we'd map back and forth more carefully
        
        if "rate_hz" in read_opts:
            self.rate_spin.setValue(float(read_opts["rate_hz"]))
            
        opts = read_opts.get("options", {})
        if "nplc" in opts:
            idx = self.nplc_combo.findText(str(opts["nplc"]))
            if idx >= 0: self.nplc_combo.setCurrentIndex(idx)

        if "sensor_type" in opts:
            idx = self.sensor_type_combo.findText(opts["sensor_type"])
            if idx >= 0: self.sensor_type_combo.setCurrentIndex(idx)

        if "units" in opts:
            idx = self.units_combo.findText(opts["units"])
            if idx >= 0: self.units_combo.setCurrentIndex(idx)

    def get_config(self) -> Dict[str, Any]:
        options = {
            "nplc": float(self.nplc_combo.currentText()) if self.nplc_combo.currentText() else 1.0,
        }

        # Add sensor/units if visible
        if self.sensor_type_combo.isVisible() and self.sensor_type_combo.currentText():
            options["sensor_type"] = self.sensor_type_combo.currentText()

        if self.units_combo.isVisible() and self.units_combo.currentText():
            options["units"] = self.units_combo.currentText()

        if self.mode_combo.currentData():
             options["mode"] = self.mode_combo.currentData()

        return {
            "id": self.id_edit.text(),
            "device": self.device_combo.currentData(),
            "channel": self.channel_combo.currentText(),
            "unit": self.units_combo.currentText() if self.units_combo.isVisible() else "",
            "read": {
                "mode": "single", # Simplified for now
                "rate_hz": self.rate_spin.value(),
                "batch_size": 1,
                "options": options
            },
            "plugins": []
        }


class DeviceConfigDialog(QtWidgets.QDialog):
    def __init__(self, parent=None, device_data=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.device_data = device_data or {}
        self.setWindowTitle("Configure Device")
        self.resize(400, 250)
        self._setup_ui()
        self._load_data()

    def _setup_ui(self):
        layout = QtWidgets.QFormLayout(self)
        layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.setSpacing(10)
        
        self.id_edit = QtWidgets.QLineEdit()
        layout.addRow("Device ID:", self.id_edit)
        
        self.resource_edit = QtWidgets.QLineEdit()
        layout.addRow("VISA Resource:", self.resource_edit)
        
        self.driver_combo = QtWidgets.QComboBox()
        # Populate with registered drivers
        # We need to import list_registered_drivers but it might not be exposed directly
        # Let's assume we can get it or hardcode for now, but better to use registry
        try:
            drivers = list_registered_drivers()
            self.driver_combo.addItems(sorted(drivers))
        except Exception:
            self.driver_combo.addItems(["daq6510", "dmm6500", "dmm7510", "mock_daq6510"])
            
        layout.addRow("Driver:", self.driver_combo)
        
        btn_box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        btn_box.accepted.connect(self.accept)
        btn_box.rejected.connect(self.reject)
        layout.addRow(btn_box)

    def _load_data(self):
        self.id_edit.setText(self.device_data.get("id", ""))
        self.resource_edit.setText(self.device_data.get("resource", ""))
        driver = self.device_data.get("driver", "")
        idx = self.driver_combo.findText(driver)
        if idx >= 0:
            self.driver_combo.setCurrentIndex(idx)

    def get_config(self) -> Dict[str, Any]:
        return {
            "id": self.id_edit.text(),
            "resource": self.resource_edit.text(),
            "driver": self.driver_combo.currentText()
        }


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
        layout.addRow("Plot Title:", self.title_edit)

        self.x_label_edit = QtWidgets.QLineEdit()
        layout.addRow("X Axis Label:", self.x_label_edit)

        self.y_label_edit = QtWidgets.QLineEdit()
        layout.addRow("Y Axis Label:", self.y_label_edit)

        self.y_min_spin = QtWidgets.QDoubleSpinBox()
        self.y_min_spin.setRange(-1e9, 1e9)
        self.y_min_spin.setValue(0)
        self.y_min_check = QtWidgets.QCheckBox("Enable Y Min")
        self.y_min_check.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
        self.y_min_check.toggled.connect(self.y_min_spin.setEnabled)
        self.y_min_spin.setEnabled(False)
        
        y_min_layout = QtWidgets.QHBoxLayout()
        y_min_layout.addWidget(self.y_min_check)
        y_min_layout.addWidget(self.y_min_spin)
        layout.addRow("Y Min:", y_min_layout)

        self.y_max_spin = QtWidgets.QDoubleSpinBox()
        self.y_max_spin.setRange(-1e9, 1e9)
        self.y_max_spin.setValue(10)
        self.y_max_check = QtWidgets.QCheckBox("Enable Y Max")
        self.y_max_check.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
        self.y_max_check.toggled.connect(self.y_max_spin.setEnabled)
        self.y_max_spin.setEnabled(False)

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


def create_help_label(text: str) -> QtWidgets.QLabel:
    """Create a styled help label with proper word wrap spanning full width."""
    label = QtWidgets.QLabel(text)
    label.setStyleSheet("color: #9D9D9D; font-style: italic; font-size: 9pt;")  # Changed to 9pt for better balance
    label.setWordWrap(True)
    label.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
    label.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Minimum)
    return label


class PluginConfigDialog(QtWidgets.QDialog):
    def __init__(self, parent=None, plugin_data=None, available_signals=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.setWindowTitle("Plugin Configuration")
        self.resize(500, 600)
        self.plugin_data = plugin_data or {}
        self.available_signals = available_signals or []
        
        # Storage for dynamic widgets
        self.input_widgets = []
        self.output_widgets = []
        self.param_widgets = {}

        self._setup_ui()
        self._load_initial_data()

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        # Plugin ID
        id_layout = QtWidgets.QHBoxLayout()
        id_layout.addWidget(QtWidgets.QLabel("Plugin ID:"))
        self.id_edit = QtWidgets.QLineEdit()
        self.id_edit.setPlaceholderText("unique_plugin_id")
        id_layout.addWidget(self.id_edit)
        layout.addLayout(id_layout)

        # Plugin Type Selection
        type_layout = QtWidgets.QHBoxLayout()
        type_layout.addWidget(QtWidgets.QLabel("Plugin Type:"))
        self.type_combo = QtWidgets.QComboBox()
        self.type_combo.addItems(sorted(list_registered_plugins()))
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        type_layout.addWidget(self.type_combo)
        layout.addLayout(type_layout)
        
        # Description Label
        self.desc_label = QtWidgets.QLabel("")
        self.desc_label.setWordWrap(True)
        self.desc_label.setStyleSheet("font-style: italic; color: gray;")
        layout.addWidget(self.desc_label)

        # Scroll Area for dynamic content
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        self.dynamic_container = QtWidgets.QWidget()
        self.dynamic_layout = QtWidgets.QVBoxLayout(self.dynamic_container)
        scroll.setWidget(self.dynamic_container)
        layout.addWidget(scroll)

        # Buttons
        button_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        button_box.accepted.connect(self.accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def _load_initial_data(self):
        if "id" in self.plugin_data:
            self.id_edit.setText(self.plugin_data["id"])

        if "type" in self.plugin_data:
            index = self.type_combo.findText(self.plugin_data["type"])
            if index >= 0:
                self.type_combo.blockSignals(True)
                self.type_combo.setCurrentIndex(index)
                self.type_combo.blockSignals(False)
        
        # Trigger UI build
        self._on_type_changed()
        
        # Populate values if editing
        if self.plugin_data:
            self._populate_values()

    def _on_type_changed(self):
        # Clear existing dynamic widgets
        while self.dynamic_layout.count():
            item = self.dynamic_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.setParent(None)
                widget.deleteLater()
        
        self.input_widgets = []
        self.output_widgets = []
        self.param_widgets = {}

        plugin_type = self.type_combo.currentText()
        if not plugin_type:
            return

        cls = get_plugin_class(plugin_type)
        if not cls:
            return

        schema = cls.describe()
        self.desc_label.setText(schema.get("description", ""))

        # --- Inputs Section ---
        inputs = schema.get("inputs", [])
        if inputs:
            group = QtWidgets.QGroupBox("Inputs")
            layout = QtWidgets.QFormLayout(group)
            for i, inp in enumerate(inputs):
                label = inp.get("label", f"Input {i+1}")
                combo = QtWidgets.QComboBox()
                combo.addItems(sorted(self.available_signals))
                layout.addRow(label + ":", combo)
                self.input_widgets.append(combo)
            self.dynamic_layout.addWidget(group)

        # --- Outputs Section ---
        outputs = schema.get("outputs", [])
        if outputs:
            group = QtWidgets.QGroupBox("Outputs")
            layout = QtWidgets.QFormLayout(group)
            for i, out in enumerate(outputs):
                label = out.get("label", f"Output {i+1}")
                edit = QtWidgets.QLineEdit()
                edit.setPlaceholderText("New Signal ID")
                layout.addRow(label + ":", edit)
                self.output_widgets.append(edit)
            self.dynamic_layout.addWidget(group)

        # --- Parameters Section ---
        params = schema.get("params", [])
        if params:
            group = QtWidgets.QGroupBox("Parameters")
            layout = QtWidgets.QFormLayout(group)
            for p in params:
                name = p["name"]
                label = p.get("label", name)
                ptype = p.get("type", "str")
                default = p.get("default")

                widget = None
                if ptype == "float":
                    widget = QtWidgets.QDoubleSpinBox()
                    widget.setRange(-1e9, 1e9)
                    widget.setDecimals(9)
                    if default is not None:
                        widget.setValue(float(default))
                elif ptype == "int":
                    widget = QtWidgets.QSpinBox()
                    widget.setRange(-1000000, 1000000)
                    if default is not None:
                        widget.setValue(int(default))
                elif ptype == "bool":
                    widget = QtWidgets.QCheckBox()
                    widget.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
                    if default is not None:
                        widget.setChecked(bool(default))
                else:
                    widget = QtWidgets.QLineEdit()
                    if default is not None:
                        widget.setText(str(default))
                
                layout.addRow(label + ":", widget)
                self.param_widgets[name] = widget
            self.dynamic_layout.addWidget(group)
            
        self.dynamic_layout.addStretch()
        self.dynamic_container.updateGeometry()

    def _populate_values(self):
        # Inputs
        saved_inputs = self.plugin_data.get("inputs", [])
        for i, widget in enumerate(self.input_widgets):
            if i < len(saved_inputs):
                idx = widget.findText(saved_inputs[i])
                if idx >= 0:
                    widget.setCurrentIndex(idx)

        # Outputs
        saved_outputs = self.plugin_data.get("outputs", [])
        for i, widget in enumerate(self.output_widgets):
            if i < len(saved_outputs):
                widget.setText(saved_outputs[i].get("id", ""))

        # Params
        saved_params = self.plugin_data.get("params", {})
        for name, widget in self.param_widgets.items():
            if name in saved_params:
                val = saved_params[name]
                if isinstance(widget, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
                    widget.setValue(val)
                elif isinstance(widget, QtWidgets.QCheckBox):
                    widget.setChecked(bool(val))
                elif isinstance(widget, QtWidgets.QLineEdit):
                    widget.setText(str(val))

    def get_config(self):
        inputs = [w.currentText() for w in self.input_widgets]
        outputs = [{"id": w.text(), "kind": "time_series"} for w in self.output_widgets]
        
        params = {}
        for name, widget in self.param_widgets.items():
            if isinstance(widget, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
                params[name] = widget.value()
            elif isinstance(widget, QtWidgets.QCheckBox):
                params[name] = widget.isChecked()
            elif isinstance(widget, QtWidgets.QLineEdit):
                params[name] = widget.text()

        return {
            "id": self.id_edit.text() or f"plugin_{int(time.time())}",
            "type": self.type_combo.currentText(),
            "inputs": inputs,
            "outputs": outputs,
            "params": params
        }

        return {
            "type": self.type_combo.currentText(),
            "inputs": inputs,
            "outputs": outputs,
            "params": params
        }


class PlotGroupDialog(QtWidgets.QDialog):
    """Dialog for creating/editing plot groups."""

    def __init__(self, parent=None, group_data=None, available_plots=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.group_data = group_data or {}
        self.available_plots = available_plots or []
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

        self.refresh_hz_spin = QtWidgets.QDoubleSpinBox()
        self.refresh_hz_spin.setRange(1, 120)
        self.refresh_hz_spin.setValue(30)
        self.refresh_hz_spin.setSuffix(" Hz")
        advanced_layout.addRow("Refresh Rate:", self.refresh_hz_spin)

        self.window_seconds_spin = QtWidgets.QSpinBox()
        self.window_seconds_spin.setRange(10, 3600)
        self.window_seconds_spin.setValue(60)
        self.window_seconds_spin.setSuffix(" s")
        advanced_layout.addRow("Window Size:", self.window_seconds_spin)

        # Max Points with Auto option
        max_points_layout = QtWidgets.QHBoxLayout()
        self.max_points_spin = QtWidgets.QSpinBox()
        self.max_points_spin.setRange(100, 100000)
        self.max_points_spin.setValue(2000)
        self.max_points_spin.setSpecialValueText("Auto")  # Show "Auto" when at minimum
        max_points_layout.addWidget(self.max_points_spin)

        self.max_points_auto_cb = QtWidgets.QCheckBox("Auto")
        self.max_points_auto_cb.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
        self.max_points_auto_cb.setToolTip("Automatically calculate based on window size and refresh rate")
        self.max_points_auto_cb.setChecked(True)
        self.max_points_auto_cb.toggled.connect(self._on_max_points_auto_toggled)
        max_points_layout.addWidget(self.max_points_auto_cb)
        advanced_layout.addRow("Max Points:", max_points_layout)

        # Queue Size with Auto option
        queue_size_layout = QtWidgets.QHBoxLayout()
        self.queue_size_spin = QtWidgets.QSpinBox()
        self.queue_size_spin.setRange(200, 50000)
        self.queue_size_spin.setValue(2000)
        self.queue_size_spin.setSpecialValueText("Auto")  # Show "Auto" when at minimum
        queue_size_layout.addWidget(self.queue_size_spin)

        self.queue_size_auto_cb = QtWidgets.QCheckBox("Auto")
        self.queue_size_auto_cb.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
        self.queue_size_auto_cb.setToolTip("Automatically calculate based on signal velocity and count")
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
        """Handle max points auto checkbox toggle."""
        if checked:
            # Auto mode: show "Auto" text and disable
            self.max_points_spin.setEnabled(False)
            self.max_points_spin.setValue(100)  # Minimum value shows "Auto" text
            self.max_points_spin.setStyleSheet("QSpinBox { color: gray; }")
        else:
            # Manual mode: enable and restore normal styling
            self.max_points_spin.setEnabled(True)
            if self.max_points_spin.value() == 100:
                self.max_points_spin.setValue(2000)  # Restore default
            self.max_points_spin.setStyleSheet("")

    def _on_queue_size_auto_toggled(self, checked):
        """Handle queue size auto checkbox toggle."""
        if checked:
            # Auto mode: show "Auto" text and disable
            self.queue_size_spin.setEnabled(False)
            self.queue_size_spin.setValue(200)  # Minimum value shows "Auto" text
            self.queue_size_spin.setStyleSheet("QSpinBox { color: gray; }")
        else:
            # Manual mode: enable and restore normal styling
            self.queue_size_spin.setEnabled(True)
            if self.queue_size_spin.value() == 200:
                self.queue_size_spin.setValue(2000)  # Restore default
            self.queue_size_spin.setStyleSheet("")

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
            self.refresh_hz_spin.setValue(self.group_data["refresh_hz"])
        if "window_seconds" in self.group_data:
            self.window_seconds_spin.setValue(self.group_data["window_seconds"])

        # Max points with auto detection
        if "max_points" in self.group_data:
            self.max_points_auto_cb.setChecked(False)
            self.max_points_spin.setValue(self.group_data["max_points"])
            self._on_max_points_auto_toggled(False)
        else:
            self.max_points_auto_cb.setChecked(True)
            self._on_max_points_auto_toggled(True)

        # Queue size with auto detection
        if "queue_size" in self.group_data:
            self.queue_size_auto_cb.setChecked(False)
            self.queue_size_spin.setValue(self.group_data["queue_size"])
            self._on_queue_size_auto_toggled(False)
        else:
            self.queue_size_auto_cb.setChecked(True)
            self._on_queue_size_auto_toggled(True)

    def get_config(self) -> Dict[str, Any]:
        selected_items = self.plot_list.selectedItems()
        plots = [item.data(QtCore.Qt.UserRole) for item in selected_items]

        config = {
            "id": self.id_edit.text() or f"group_{int(time.time())}",
            "name": self.name_edit.text() or "Unnamed Group",
            "plots": plots,
            "enabled": self.enabled_cb.isChecked()
        }

        # Always include refresh_hz and window_seconds
        config["refresh_hz"] = self.refresh_hz_spin.value()
        config["window_seconds"] = self.window_seconds_spin.value()

        # Only include max_points if not using auto
        if not self.max_points_auto_cb.isChecked():
            config["max_points"] = self.max_points_spin.value()

        # Only include queue_size if not using auto
        if not self.queue_size_auto_cb.isChecked():
            config["queue_size"] = self.queue_size_spin.value()

        return config


class CsvConfigWidget(QtWidgets.QWidget):
    def __init__(self, config: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.config = config
        self._setup_ui()

    def _setup_ui(self):
        layout = QtWidgets.QFormLayout(self)

        self.enabled_cb = QtWidgets.QCheckBox("Enable CSV Logging")
        self.enabled_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.enabled_cb.setChecked(self.config.get("enabled", True))
        layout.addRow("", self.enabled_cb)
        
        # Directory with open button
        dir_layout = QtWidgets.QHBoxLayout()
        self.dir_edit = QtWidgets.QLineEdit(self.config.get("directory", "data"))
        dir_layout.addWidget(self.dir_edit)

        self.btn_open_folder = QtWidgets.QPushButton("Open Folder")
        self.btn_open_folder.setToolTip("Open data directory in file explorer")
        self.btn_open_folder.clicked.connect(self._open_data_folder)
        dir_layout.addWidget(self.btn_open_folder)
        layout.addRow("Directory:", dir_layout)

        self.file_edit = QtWidgets.QLineEdit(self.config.get("filename", "labdaq.csv"))
        layout.addRow("Filename:", self.file_edit)

        # Auto-timestamp checkbox
        self.auto_timestamp_cb = QtWidgets.QCheckBox("Auto-add timestamp prefix at acquisition start")
        self.auto_timestamp_cb.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
        self.auto_timestamp_cb.setChecked(self.config.get("auto_timestamp", True))
        self.auto_timestamp_cb.setToolTip(
            "When enabled, timestamp (YYYY-MM-DD_HH-MM-SS) will be automatically\n"
            "added as prefix to the filename when starting acquisition"
        )
        layout.addRow("", self.auto_timestamp_cb)

        # Help label on the bottom
        help_label = create_help_label(
            "Configure CSV data logging. All signals are saved to a single wide-format CSV file. "
            "Enable auto-timestamp to automatically add acquisition start time to filenames."
        )
        layout.addRow(help_label)


    def _open_data_folder(self):
        """Open the data folder in file explorer."""
        from pathlib import Path
        import subprocess
        import platform

        try:
            data_dir = self.dir_edit.text() or "data"
            data_path = Path(data_dir)

            if not data_path.is_absolute():
                data_path = Path.cwd() / data_path

            data_path.mkdir(parents=True, exist_ok=True)

            if platform.system() == "Windows":
                subprocess.run(["explorer", str(data_path.absolute())], check=False)
            elif platform.system() == "Darwin":  # macOS
                subprocess.run(["open", str(data_path.absolute())], check=False)
            else:  # Linux
                subprocess.run(["xdg-open", str(data_path.absolute())], check=False)

        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Error", f"Failed to open folder: {e}")

    def get_config(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled_cb.isChecked(),
            "directory": self.dir_edit.text(),
            "filename": self.file_edit.text(),
            "auto_timestamp": self.auto_timestamp_cb.isChecked(),
            "flush_every": 50,  # Default value, will be auto-optimized by orchestrator
            "topic_prefix": self.config.get("topic_prefix", "data.")
        }

    def set_config(self, config: Dict[str, Any]):
        self.config = config
        self.enabled_cb.setChecked(config.get("enabled", True))
        self.dir_edit.setText(config.get("directory", "data"))
        self.file_edit.setText(config.get("filename", "labdaq.csv"))
        self.auto_timestamp_cb.setChecked(config.get("auto_timestamp", False))
        # flush_every is no longer user-configurable, it's auto-optimized



class ConfigEditorWidget(QtWidgets.QWidget):
    config_changed = QtCore.pyqtSignal()
    scan_requested = QtCore.pyqtSignal()

    def __init__(self):
        super().__init__()
        self.devices: List[Dict[str, Any]] = []
        self.signals: List[Dict[str, Any]] = []
        self.plots: List[Dict[str, Any]] = []
        self.plugins: List[Dict[str, Any]] = []
        self.plot_groups: List[Dict[str, Any]] = []  # New: plot groups for multi-window UI
        self.csv_config: Dict[str, Any] = {
            "enabled": True,
            "directory": "data",
            "filename": "labdaq.csv",
            "flush_every": 50,
            "topic_prefix": "data."
        }
        self._setup_ui()

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(False)
        layout.addWidget(self.tabs)

        # --- Devices Tab ---
        dev_tab = QtWidgets.QWidget()
        dev_layout = QtWidgets.QVBoxLayout(dev_tab)
        dev_layout.setSpacing(12)
        dev_layout.setContentsMargins(12, 12, 12, 12)

        self.device_table = QtWidgets.QTableWidget()
        self.device_table.setColumnCount(3)
        self.device_table.setHorizontalHeaderLabels(["ID", "Resource", "Driver"])
        self.device_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.device_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.device_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)  # Disable in-place editing
        self.device_table.doubleClicked.connect(self._edit_device)
        configure_table_modern(self.device_table)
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
            "Use 'Scan for Devices' to automatically detect VISA resources, or add manually."
        )
        dev_layout.addWidget(dev_help)

        self.tabs.addTab(dev_tab, "Devices")

        # --- Signals Tab ---
        sig_tab = QtWidgets.QWidget()
        sig_layout = QtWidgets.QVBoxLayout(sig_tab)
        sig_layout.setSpacing(12)
        sig_layout.setContentsMargins(12, 12, 12, 12)

        # --- Signals Tab ---
        sig_tab = QtWidgets.QWidget()
        sig_layout = QtWidgets.QVBoxLayout(sig_tab)
        sig_layout.setSpacing(12)
        sig_layout.setContentsMargins(12, 12, 12, 12)

        self.signal_table = QtWidgets.QTableWidget()
        self.signal_table.setColumnCount(5)
        self.signal_table.setHorizontalHeaderLabels(["ID", "Device", "Channel", "Rate", "NPLC"])
        self.signal_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.signal_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.signal_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)  # Disable in-place editing
        self.signal_table.doubleClicked.connect(self._edit_signal)
        configure_table_modern(self.signal_table)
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

        self.plugin_table = QtWidgets.QTableWidget()
        self.plugin_table.setColumnCount(3)
        self.plugin_table.setHorizontalHeaderLabels(["Type", "Inputs", "Outputs"])
        self.plugin_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.plugin_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.plugin_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)  # Disable in-place editing
        self.plugin_table.doubleClicked.connect(self._edit_plugin)
        configure_table_modern(self.plugin_table)
        plugin_layout.addWidget(self.plugin_table)
        
        plugin_btns = QtWidgets.QHBoxLayout()
        plugin_btns.setSpacing(8)
        self.btn_add_plugin = QtWidgets.QPushButton("Add Plugin")
        self.btn_add_plugin.clicked.connect(self._add_plugin)
        self.btn_edit_plugin = QtWidgets.QPushButton("Edit Plugin")
        self.btn_edit_plugin.clicked.connect(self._edit_plugin)
        self.btn_dup_plugin = QtWidgets.QPushButton("Duplicate Plugin")
        self.btn_dup_plugin.clicked.connect(self._duplicate_plugin)
        self.btn_remove_plugin = QtWidgets.QPushButton("Remove Plugin")
        self.btn_remove_plugin.clicked.connect(self._remove_plugin)
        
        plugin_btns.addWidget(self.btn_add_plugin)
        plugin_btns.addWidget(self.btn_edit_plugin)
        plugin_btns.addWidget(self.btn_dup_plugin)
        plugin_btns.addWidget(self.btn_remove_plugin)
        plugin_layout.addLayout(plugin_btns)
        
        # Help text at bottom
        plugin_help = create_help_label(
            "Add data processing plugins to create derived signals (e.g., multiply voltage × current to get power). "
            "Plugin outputs can be used in plots just like regular signals."
        )
        plugin_layout.addWidget(plugin_help)

        self.tabs.addTab(plugin_tab, "Plugins")

        # --- Plots Tab ---
        plot_tab = QtWidgets.QWidget()
        plot_layout = QtWidgets.QVBoxLayout(plot_tab)
        plot_layout.setSpacing(12)
        plot_layout.setContentsMargins(12, 12, 12, 12)
        
        self.plot_table = QtWidgets.QTableWidget()
        self.plot_table.setColumnCount(3)
        self.plot_table.setHorizontalHeaderLabels(["Title", "X Label", "Y Label"])
        self.plot_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.plot_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.plot_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)  # Disable in-place editing
        self.plot_table.doubleClicked.connect(self._edit_plot)
        configure_table_modern(self.plot_table)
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

        # Global UI Settings
        ui_settings_group = QtWidgets.QGroupBox("Global UI Settings")
        ui_settings_layout = QtWidgets.QFormLayout(ui_settings_group)

        self.window_seconds_spin = QtWidgets.QSpinBox()
        self.window_seconds_spin.setRange(10, 3600)
        self.window_seconds_spin.setValue(60)
        self.window_seconds_spin.setSuffix(" s")
        ui_settings_layout.addRow("Window Size:", self.window_seconds_spin)

        self.refresh_hz_spin = QtWidgets.QSpinBox()
        self.refresh_hz_spin.setRange(1, 60)
        self.refresh_hz_spin.setValue(30)
        self.refresh_hz_spin.setSuffix(" Hz")
        ui_settings_layout.addRow("Refresh Rate:", self.refresh_hz_spin)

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
        self.groups_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.groups_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.groups_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.groups_table.doubleClicked.connect(self._edit_group)
        configure_table_modern(self.groups_table)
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

    def set_devices(self, devices: List[Dict[str, Any]]):
        self.devices = devices
        self._refresh_device_table()

    def _add_device(self):
        dlg = DeviceConfigDialog(self)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.devices.append(dlg.get_config())
            self._refresh_device_table()
            self.config_changed.emit()

    def _edit_device(self):
        row = self.device_table.currentRow()
        if row < 0: return
        
        dev = self.devices[row]
        dlg = DeviceConfigDialog(self, dev)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.devices[row] = dlg.get_config()
            self._refresh_device_table()
            self.config_changed.emit()

    def _refresh_device_table(self):
        self.device_table.setRowCount(len(self.devices))
        for i, dev in enumerate(self.devices):
            self.device_table.setItem(i, 0, QtWidgets.QTableWidgetItem(dev.get("id", "")))
            self.device_table.setItem(i, 1, QtWidgets.QTableWidgetItem(dev.get("resource", "")))
            self.device_table.setItem(i, 2, QtWidgets.QTableWidgetItem(dev.get("driver", "")))

    def _test_all_devices(self):
        if not self.devices:
            QtWidgets.QMessageBox.information(self, "Info", "No devices configured.")
            return

        results = []
        rm = pyvisa.ResourceManager()
        
        progress = QtWidgets.QProgressDialog("Testing devices...", "Cancel", 0, len(self.devices), self)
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
                    results.append(f"{dev_id}: Missing resource or driver")
                    continue
                    
                try:
                    # Open raw resource first to check connectivity
                    inst = rm.open_resource(resource)
                    inst.timeout = 2000  # 2 second timeout for faster testing
                    inst.close()
                    
                    # Now try to instantiate driver
                    cls = get_driver_class(driver_name)
                    if not cls:
                        results.append(f"{dev_id}: Driver {driver_name} not found")
                        continue
                        
                    session = VisaSession(resource, rm, timeout_ms=2000)
                    driver = cls(dev_id, session)
                    
                    # Basic query
                    idn = driver.session.query("*IDN?")
                    driver.shutdown()
                    
                    results.append(f"{dev_id}: OK ({idn.strip()})")
                    
                except Exception as e:
                    results.append(f"{dev_id}: Failed - {e}")
                
                progress.setValue(i + 1)
        finally:
            progress.close()
            rm.close()

        QtWidgets.QMessageBox.information(self, "Test Results", "\n".join(results))

    def _test_device_connection(self, dev_config: Dict[str, Any]):
        # Deprecated, kept for reference if needed but not used in UI
        pass

    def _refresh_signal_table(self):
        self.signal_table.setRowCount(len(self.signals))
        for i, sig in enumerate(self.signals):
            self.signal_table.setItem(i, 0, QtWidgets.QTableWidgetItem(sig.get("id", "")))
            self.signal_table.setItem(i, 1, QtWidgets.QTableWidgetItem(sig.get("device", "")))
            self.signal_table.setItem(i, 2, QtWidgets.QTableWidgetItem(str(sig.get("channel", ""))))
            
            read = sig.get("read", {})
            self.signal_table.setItem(i, 3, QtWidgets.QTableWidgetItem(str(read.get("rate_hz", ""))))
            
            opts = read.get("options", {})
            self.signal_table.setItem(i, 4, QtWidgets.QTableWidgetItem(str(opts.get("nplc", ""))))

    def _refresh_plot_table(self):
        self.plot_table.setRowCount(len(self.plots))
        for i, plot in enumerate(self.plots):
            self.plot_table.setItem(i, 0, QtWidgets.QTableWidgetItem(plot.get("title", "")))
            self.plot_table.setItem(i, 1, QtWidgets.QTableWidgetItem(plot.get("x_axis_label", "")))
            self.plot_table.setItem(i, 2, QtWidgets.QTableWidgetItem(plot.get("y_axis_label", "")))

    def _refresh_plugin_table(self):
        self.plugin_table.setRowCount(len(self.plugins))
        for i, plugin in enumerate(self.plugins):
            self.plugin_table.setItem(i, 0, QtWidgets.QTableWidgetItem(plugin.get("type", "")))
            inputs = ", ".join(plugin.get("inputs", []))
            self.plugin_table.setItem(i, 1, QtWidgets.QTableWidgetItem(inputs))
            outputs = ", ".join([o.get("id", "") for o in plugin.get("outputs", [])])
            self.plugin_table.setItem(i, 2, QtWidgets.QTableWidgetItem(outputs))

    def _get_all_signal_ids(self) -> List[str]:
        ids = [s.get("id") for s in self.signals]
        for p in self.plugins:
            for o in p.get("outputs", []):
                ids.append(o.get("id"))
        return ids

    def _add_plugin(self):
        available = self._get_all_signal_ids()
        dlg = PluginConfigDialog(self, available_signals=available)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plugins.append(dlg.get_config())
            self._refresh_plugin_table()
            self.config_changed.emit()

    def _edit_plugin(self):
        row = self.plugin_table.currentRow()
        if row < 0: return
        
        plugin = self.plugins[row]
        available = self._get_all_signal_ids()
        dlg = PluginConfigDialog(self, plugin, available_signals=available)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plugins[row] = dlg.get_config()
            self._refresh_plugin_table()
            self.config_changed.emit()

    def _duplicate_plugin(self):
        row = self.plugin_table.currentRow()
        if row < 0: return
        
        plugin = copy.deepcopy(self.plugins[row])
        
        # Generate new ID
        base_id = plugin.get("id", "plugin")
        new_id = f"{base_id}_copy"
        counter = 1
        while any(p.get("id") == new_id for p in self.plugins):
            new_id = f"{base_id}_copy{counter}"
            counter += 1
        plugin["id"] = new_id
        
        # Update output IDs to avoid collision
        outputs = plugin.get("outputs", [])
        for out in outputs:
            base_out_id = out.get("id", "output")
            new_out_id = f"{base_out_id}_copy"
            counter = 1
            # Check against all signals and other plugin outputs
            # Note: _get_all_signal_ids includes current plugins, so we need to be careful
            # But since we haven't added the new plugin yet, it's fine.
            # However, we should check against the *new* IDs we are generating too if multiple outputs
            all_ids = self._get_all_signal_ids()
            while new_out_id in all_ids:
                new_out_id = f"{base_out_id}_copy{counter}"
                counter += 1
            out["id"] = new_out_id
            # Add to all_ids so next output in this loop doesn't collide (unlikely but good practice)
            all_ids.append(new_out_id)
            
        self.plugins.append(plugin)
        self._refresh_plugin_table()
        self.config_changed.emit()

    def _remove_plugin(self):
        row = self.plugin_table.currentRow()
        if row >= 0:
            self.plugins.pop(row)
            self._refresh_plugin_table()
            self.config_changed.emit()

    def _test_all_channels(self):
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
        rm = pyvisa.ResourceManager()
        
        progress = QtWidgets.QProgressDialog("Initializing test...", "Cancel", 0, len(dev_signals), self)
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
                        
                    session = VisaSession(dev_conf["resource"], rm, timeout_ms=2000)
                    driver = cls(dev_id, session)
                    
                    # Configure channels
                    settings = {}
                    for s in signals:
                        # Reconstruct ReadSettings
                        read_conf = s.get("read", {})
                        opts = read_conf.get("options", {})
                        settings[s["channel"]] = ReadSettings(
                            mode=ReadMode(read_conf.get("mode", "single")),
                            rate_hz=read_conf.get("rate_hz", 1.0),
                            batch_size=read_conf.get("batch_size", 1),
                            options=opts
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
                    for ch, chunk in data.items():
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
            rm.close()
            
        QtWidgets.QMessageBox.information(self, "Test Results", "\n".join(results))

    def _add_signal(self):
        if not self.devices:
            QtWidgets.QMessageBox.warning(self, "No Devices", "Please add or scan for devices first.")
            return
            
        dlg = SignalConfigDialog(self.devices, self)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.signals.append(dlg.get_config())
            self._refresh_signal_table()
            self.config_changed.emit()

    def _edit_signal(self):
        row = self.signal_table.currentRow()
        if row < 0: return
        
        sig = self.signals[row]
        dlg = SignalConfigDialog(self.devices, self, sig)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.signals[row] = dlg.get_config()
            self._refresh_signal_table()
            self.config_changed.emit()

    def _remove_signal(self):
        row = self.signal_table.currentRow()
        if row >= 0:
            self.signals.pop(row)
            self._refresh_signal_table()
            self.config_changed.emit()

    def _add_all_channels(self):
        if not self.devices:
            QtWidgets.QMessageBox.warning(self, "No Devices", "Please add or scan for devices first.")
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
                caps = cls.get_capabilities()
                channels = caps.get("channels", [])
                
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
                        
                        new_sig = {
                            "id": sig_id,
                            "device": dev["id"],
                            "channel": str(ch),
                            "unit": "",
                            "read": {
                                "mode": "single",
                                "rate_hz": 1.0,
                                "batch_size": 1,
                                "options": {
                                    "nplc": 1.0,
                                    "mode": "VOLT:DC" # Default to Voltage
                                }
                            },
                            "plugins": []
                        }
                        
                        # Special handling for current channels (e.g. 121, 122 on DAQ6510)
                        # This is a bit hacky, ideally driver caps would specify default mode per channel
                        if "daq6510" in driver_name.lower() and str(ch) in ["121", "122"]:
                             new_sig["read"]["options"]["mode"] = "CURR:DC"
                        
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
        row = self.device_table.currentRow()
        if row >= 0:
            dev_id = self.devices[row]['id']
            # Remove associated signals
            self.signals = [s for s in self.signals if s['device'] != dev_id]
            self.devices.pop(row)
            self._refresh_device_table()
            self._refresh_signal_table()
            self.config_changed.emit()

    def _add_plot(self):
        all_signals = [{"id": sid} for sid in self._get_all_signal_ids()]
        if not all_signals:
            QtWidgets.QMessageBox.warning(self, "No Signals", "Please add signals or plugins first.")
            return
            
        dlg = PlotConfigDialog(all_signals, self)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plots.append(dlg.get_config())
            self._refresh_plot_table()
            self.config_changed.emit()

    def _edit_plot(self):
        row = self.plot_table.currentRow()
        if row < 0: return
        
        plot = self.plots[row]
        all_signals = [{"id": sid} for sid in self._get_all_signal_ids()]
        dlg = PlotConfigDialog(all_signals, self, plot)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plots[row] = dlg.get_config()
            self._refresh_plot_table()
            self.config_changed.emit()

    def _duplicate_plot(self):
        row = self.plot_table.currentRow()
        if row < 0: return
        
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
        row = self.plot_table.currentRow()
        if row >= 0:
            self.plots.pop(row)
            self._refresh_plot_table()
            self.config_changed.emit()

    def _auto_generate_plots(self):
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
                self.plots.append({
                    "title": f"Plot {sig_id}",
                    "x_axis_label": "Time (s)",
                    "y_axis_label": sig_id,
                    "curves": [{"signal_id": sig_id}]
                })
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
            self.groups_table.setItem(i, 2, QtWidgets.QTableWidgetItem(f"{plot_count} plot{'s' if plot_count != 1 else ''}"))
            enabled = "Yes" if group.get("enabled", True) else "No"
            self.groups_table.setItem(i, 3, QtWidgets.QTableWidgetItem(enabled))

    def _add_group(self):
        """Add a new plot group."""
        if not self.plots:
            QtWidgets.QMessageBox.warning(self, "No Plots", "Please configure plots first.")
            return

        dlg = PlotGroupDialog(self, available_plots=self.plots)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plot_groups.append(dlg.get_config())
            self._refresh_groups_table()
            self.config_changed.emit()

    def _edit_group(self):
        """Edit an existing plot group."""
        row = self.groups_table.currentRow()
        if row < 0:
            return

        group = self.plot_groups[row]
        dlg = PlotGroupDialog(self, group, self.plots)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plot_groups[row] = dlg.get_config()
            self._refresh_groups_table()
            self.config_changed.emit()

    def _duplicate_group(self):
        """Duplicate an existing plot group."""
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
        row = self.groups_table.currentRow()
        if row >= 0:
            self.plot_groups.pop(row)
            self._refresh_groups_table()
            self.config_changed.emit()

    def _auto_create_groups(self):
        """Automatically create groups by device."""
        if not self.devices or not self.signals:
            QtWidgets.QMessageBox.warning(
                self,
                "No Data",
                "Please configure devices and signals first."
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
                self,
                "No Groupable Signals",
                "No signals found that can be grouped by device."
            )
            return

        # Create groups
        count = 0
        for device_id, signal_ids in device_groups.items():
            # Check if group already exists
            group_id = f"group_{device_id}"
            if any(g.get("id") == group_id for g in self.signal_groups):
                continue

            # Find device name
            device = next((d for d in self.devices if d.get("id") == device_id), None)
            device_name = device_id.upper() if device else device_id

            # Create auto-plots for this group
            auto_plots = []
            for sig_id in signal_ids:
                auto_plots.append({
                    "title": f"{sig_id}",
                    "x_axis_label": "Time (s)",
                    "y_axis_label": sig_id,
                    "curves": [{"signal_id": sig_id}]
                })

            self.signal_groups.append({
                "id": group_id,
                "name": f"{device_name} Measurements",
                "signal_ids": signal_ids,
                "enabled": True,
                "plots": auto_plots
            })
            count += 1

        if count > 0:
            self._refresh_groups_table()
            self.config_changed.emit()
            QtWidgets.QMessageBox.information(
                self,
                "Success",
                f"Created {count} signal group(s) by device."
            )
        else:
            QtWidgets.QMessageBox.information(
                self,
                "Already Exists",
                "All device groups already exist."
            )

    def _create_single_default_group(self):
        """Create a single default group containing all plots."""
        if not self.plots:
            QtWidgets.QMessageBox.warning(
                self,
                "No Plots",
                "Please configure plots first."
            )
            return

        # Check if a default group already exists
        if any(g.get("id") == "group_default" for g in self.plot_groups):
            reply = QtWidgets.QMessageBox.question(
                self,
                "Group Exists",
                "A default group already exists. Replace it with all current plots?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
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
            "refresh_hz": 30,
            "window_seconds": 60
            # max_points and queue_size will auto-calculate
        }

        self.plot_groups.append(default_group)
        self._refresh_groups_table()
        self.config_changed.emit()

        QtWidgets.QMessageBox.information(
            self,
            "Success",
            f"Created default group with {len(self.plots)} plot(s)."
        )

    def _auto_create_groups_by_device(self):
        """Automatically create plot groups by device - groups plots that show signals from the same device."""
        if not self.devices or not self.plots:
            QtWidgets.QMessageBox.warning(
                self,
                "No Data",
                "Please configure devices and plots first."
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
                "Make sure plots are configured and contain signals from devices."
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

            self.plot_groups.append({
                "id": group_id,
                "name": f"{device_name} Measurements",
                "plots": copy.deepcopy(plots),
                "enabled": True,
                "refresh_hz": 30,
                "window_seconds": 60
            })
            count += 1

        if count > 0:
            self._refresh_groups_table()
            self.config_changed.emit()
            QtWidgets.QMessageBox.information(
                self,
                "Success",
                f"Created {count} plot group(s) by device."
            )
        else:
            QtWidgets.QMessageBox.information(
                self,
                "Already Exists",
                "All device groups already exist."
            )

    def get_full_config(self) -> Dict[str, Any]:
        return {
            "devices": self.devices,
            "signals": self.signals,
            "csv_sink": self.csv_widget.get_config(),
            "ui": {
                "enabled": True,
                "refresh_hz": self.refresh_hz_spin.value(),
                "window_seconds": self.window_seconds_spin.value(),
                "plots": self.plots,
                "groups": self.plot_groups
            },
            "plugins": {
                "search_path": [],
                "global_plugins": self.plugins
            },
        }

    def load_config(self, config: Dict[str, Any]):
        self.devices = config.get("devices", [])
        self.signals = config.get("signals", [])
        ui_config = config.get("ui", {})
        self.plots = ui_config.get("plots", [])
        self.plot_groups = ui_config.get("groups", [])

        self.refresh_hz_spin.setValue(ui_config.get("refresh_hz", 30))
        self.window_seconds_spin.setValue(ui_config.get("window_seconds", 60))
        
        self.csv_config = config.get("csv_sink", {
            "enabled": True,
            "directory": "data",
            "filename": "labdaq.csv",
            "flush_every": 50,
            "topic_prefix": "data."
        })
        self.csv_widget.set_config(self.csv_config)
        
        plugins_config = config.get("plugins", {})
        if isinstance(plugins_config, list):
             # Handle legacy or simple list format if any
             self.plugins = plugins_config
        else:
             self.plugins = plugins_config.get("global_plugins", [])
        
        self._refresh_device_table()
        self._refresh_signal_table()
        self._refresh_plugin_table()
        self._refresh_plot_table()
        self._refresh_groups_table()
