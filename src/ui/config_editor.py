from __future__ import annotations

import copy
import logging
import re
import time
import webbrowser
from dataclasses import dataclass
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
from src.ui.theme import configure_table_modern


def setup_table_shortcuts(table: QtWidgets.QTableWidget, edit_slot=None, delete_slot=None):
    """
    Helper to add keyboard shortcuts for Enter (Edit) and Delete (Remove) to a table.
    """
    if edit_slot:
        # Connect Enter/Return keys to edit callback
        QtWidgets.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key_Return), table, context=QtCore.Qt.WidgetShortcut).activated.connect(edit_slot)
        QtWidgets.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key_Enter), table, context=QtCore.Qt.WidgetShortcut).activated.connect(edit_slot)

    if delete_slot:
        # Connect Delete key to remove callback
        QtWidgets.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key_Delete), table, context=QtCore.Qt.WidgetShortcut).activated.connect(delete_slot)


logger = logging.getLogger(__name__)

_INPUT_GROUPS = {
    "A": ["1", "2", "3", "4"],
    "B": ["5", "6", "7", "8"],
}
_FILTER_POLICIES = {"leave", "force_off", "set"}


@dataclass
class ReferenceRewriteStats:
    curves_updated: int = 0
    curves_removed: int = 0
    plugin_inputs_updated: int = 0
    plugin_inputs_removed: int = 0


def format_number_with_spaces(value: Any) -> str:
    """
    Format a number with space separation for thousands and decimals.
    e.g. 1000.0005 -> 1 000.000 5
    """
    if isinstance(value, str):
        if not value.replace(".", "").replace("-", "").isdigit():
            return value
        try:
            value = float(value)
        except ValueError:
            return value

    if isinstance(value, (int, float)):
        # Split into integer and decimal parts
        s = f"{value:.10f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
        if "." in s:
            parts = s.split(".")
            int_part = parts[0]
            dec_part = parts[1]

            # Format integer part
            int_fmt = f"{int(int_part):,}".replace(",", " ")

            # Format decimal part (groups of 3)
            dec_fmt = ""
            for i in range(0, len(dec_part), 3):
                chunk = dec_part[i:i+3]
                dec_fmt += chunk + " "
            dec_fmt = dec_fmt.strip()

            return f"{int_fmt}.{dec_fmt}"
        else:
            return f"{int(value):,}".replace(",", " ")

    return str(value)

class FormattedSpinBox(QtWidgets.QSpinBox):
    """SpinBox with space-separated thousands and suffix support."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setGroupSeparatorShown(True)

    def textFromValue(self, value):
        # If the value matches the minimum and SpecialValueText is set (e.g. "Auto")
        # Qt handles showing the text, but we need to ensure we format the number otherwise.
        return format_number_with_spaces(value)

    def valueFromText(self, text):
        # 1. Check for Special Value (e.g. "Auto")
        if text == self.specialValueText():
            return self.minimum()

        # 2. Remove anything that isn't a digit or a minus sign
        # This effectively strips " s", " Hz", spaces, and commas
        clean = re.sub(r'[^\d-]', '', text)

        try:
            return int(clean)
        except ValueError:
            return self.minimum()

    def validate(self, text, pos):
        # 1. Allow empty input (user deleted everything)
        if not text:
            return QtGui.QValidator.Intermediate, text, pos

        # 2. Check for Special Value Text (e.g. "Auto")
        if self.specialValueText() and text == self.specialValueText():
            return QtGui.QValidator.Acceptable, text, pos

        # 3. Strip everything except digits and minus sign to check validity
        clean = re.sub(r'[^\d-]', '', text)

        # Allow typing just a minus sign
        if clean == "-":
            return QtGui.QValidator.Intermediate, text, pos

        # If stripping results in empty string but original wasn't empty
        # (e.g. user typed "Hz" without numbers), keep it intermediate
        if not clean:
            return QtGui.QValidator.Intermediate, text, pos

        try:
            int(clean)
            # If valid int, we accept it (even if suffix is missing/partial, Qt fixes it later)
            return QtGui.QValidator.Acceptable, text, pos
        except ValueError:
            return QtGui.QValidator.Invalid, text, pos


class FormattedDoubleSpinBox(QtWidgets.QDoubleSpinBox):
    """DoubleSpinBox with space-separated thousands and suffix support."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setGroupSeparatorShown(True)

    def textFromValue(self, value):
        return format_number_with_spaces(value)

    def valueFromText(self, text):
        if text == self.specialValueText():
            return self.minimum()

        # Remove anything that isn't a digit, minus, dot, or comma
        clean = re.sub(r'[^\d.,-]', '', text)
        # Standardize decimal separator (replace comma with dot)
        clean = clean.replace(',', '.')

        try:
            return float(clean)
        except ValueError:
            return self.minimum()

    def validate(self, text, pos):
        if not text:
            return QtGui.QValidator.Intermediate, text, pos

        if self.specialValueText() and text == self.specialValueText():
            return QtGui.QValidator.Acceptable, text, pos

        # Strip non-numeric chars (allow dots and commas for decimals)
        clean = re.sub(r'[^\d.,-]', '', text)

        if clean in ["-", ".", ",", "-.", "-,"]:
            return QtGui.QValidator.Intermediate, text, pos

        if not clean:
            return QtGui.QValidator.Intermediate, text, pos

        try:
            # Check if it parses as float after normalizing decimal separator
            float(clean.replace(',', '.'))
            return QtGui.QValidator.Acceptable, text, pos
        except ValueError:
            return QtGui.QValidator.Invalid, text, pos

class SignalConfigDialog(QtWidgets.QDialog):
    """
    Dialog for configuring measurement signals.

    Automatically shows/hides fields based on device capabilities:
    - DMM devices: Shows Mode, Range, NPLC
    - LakeShore devices: Shows Readout, Sensor Type, Units
    - All devices: Shows Channel, Rate

    This ensures clean UX where only relevant options appear for each device type.
    """
    def __init__(self, devices: List[Dict[str, Any]], parent=None, signal_data=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.devices = devices
        self.signal_data = signal_data or {}
        self._signal_dynamic_form = None
        self._use_dynamic_signal_form = False

        logger.debug(f"SignalConfigDialog __init__ with {len(devices)} devices")
        for dev in devices:
            logger.debug(f"  Device: id={dev.get('id')}, driver={dev.get('driver')}")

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
        self.id_edit.setToolTip("Unique identifier for this signal (alphanumeric, no spaces). Used in plots/data.")
        layout.addRow("Signal ID:", self.id_edit)

        # Device Selection
        self.device_combo = QtWidgets.QComboBox()
        self.device_combo.setToolTip("Select the physical instrument for this measurement.")
        for dev in self.devices:
            driver = dev.get('driver', 'unknown')
            self.device_combo.addItem(f"{dev['id']} ({driver})", dev['id'])
        # Use currentIndexChanged instead of currentTextChanged for more reliable triggering
        self.device_combo.currentIndexChanged.connect(self._on_device_changed)
        layout.addRow("Device:", self.device_combo)

        # Channel Selection
        self.channel_combo = QtWidgets.QComboBox()
        self.channel_combo.setToolTip("Physical input channel on the selected device.")
        self.channel_combo.currentIndexChanged.connect(self._on_channel_changed)
        layout.addRow("Channel:", self.channel_combo)

        # Mode Selection
        self.mode_label = QtWidgets.QLabel("Mode:")
        self.mode_combo = QtWidgets.QComboBox()
        self.mode_combo.setToolTip("Measurement function/mode (e.g. DC Voltage, Resistance).")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        layout.addRow(self.mode_label, self.mode_combo)

        # Readout (New)
        self.readout_label = QtWidgets.QLabel("Readout:")
        self.readout_combo = QtWidgets.QComboBox()
        self.readout_combo.setToolTip("Semantic readout type (e.g. Temperature (K), Sensor Units).")
        self.readout_combo.currentIndexChanged.connect(self._on_readout_changed)
        layout.addRow(self.readout_label, self.readout_combo)

        # Curve Mode (LakeShore Temperature only)
        self.curve_mode_label = QtWidgets.QLabel("Curve Mode:")
        self.curve_mode_combo = QtWidgets.QComboBox()
        self.curve_mode_combo.setToolTip("How to configure the temperature curve for this input.")
        self.curve_mode_combo.addItem("Use Existing (Don't Change)", "existing")
        self.curve_mode_combo.addItem("Standard Curve", "standard")
        self.curve_mode_combo.addItem("User Curve (This Input)", "user")
        self.curve_mode_combo.currentIndexChanged.connect(self._on_curve_mode_changed)
        layout.addRow(self.curve_mode_label, self.curve_mode_combo)

        # Standard Curve Selection (LakeShore Temperature, standard mode only)
        self.standard_curve_label = QtWidgets.QLabel("Standard Curve:")
        self.standard_curve_combo = QtWidgets.QComboBox()
        self.standard_curve_combo.setToolTip("Factory-installed calibration curve for common sensors.")

        # Standard curve names from LakeShore 218 manual
        standard_curves = [
            (1, "DT-470"),
            (2, "DT-500"),
            (3, "CTI"),
            (4, "DT-670"),
            (6, "PT-100"),
            (7, "PT-1000"),
        ]
        for curve_num, name in standard_curves:
            self.standard_curve_combo.addItem(f"{name} (curve {curve_num})", curve_num)

        layout.addRow(self.standard_curve_label, self.standard_curve_combo)

        # User Curve Info Label (shown when user curve mode selected)
        self.user_curve_info_label = QtWidgets.QLabel()
        self.user_curve_info_label.setWordWrap(True)
        self.user_curve_info_label.setStyleSheet("color: #666; font-style: italic; padding: 5px;")
        layout.addRow("", self.user_curve_info_label)

        # Sensor Type Info (LakeShore - READ ONLY, from device config)
        # "Sensor type is group-based: inputs 1-4 share one type, 5-8 share another"
        self.sensor_type_label = QtWidgets.QLabel("Effective Sensor Type:")
        self.sensor_type_info = QtWidgets.QLabel()
        self.sensor_type_info.setStyleSheet("font-weight: bold;")
        self.sensor_type_info.setToolTip(
            "Sensor type is configured at the device level.\n"
            "Inputs 1-4 (Group A) share one sensor type.\n"
            "Inputs 5-8 (Group B) share another.\n"
            "Edit device settings to change sensor type."
        )
        layout.addRow(self.sensor_type_label, self.sensor_type_info)

        # Sensor Type Combo (for devices with per-signal configuration)
        self.sensor_type_combo = QtWidgets.QComboBox()
        self.sensor_type_combo.setToolTip("Select the sensor type for this input.")
        self.sensor_type_combo.currentIndexChanged.connect(self._update_effective_sensor_type)
        self.sensor_type_combo.setVisible(False)
        # We add it to the layout but keep it hidden by default.
        # Ideally we'd replace the widget in the row above, but for now we can add it and manage visibility.
        # Since QFormLayout aligns rows, we can just add it as a new row or replace the info label dynamically?
        # Simpler is to add it as a separate row and hide/show the appropriate row.
        # But here we just add it to layout so it exists.
        layout.addRow("Sensor Type:", self.sensor_type_combo)
        # Ensure the label and field created by addRow are hidden initially
        self.sensor_type_combo_label = layout.labelForField(self.sensor_type_combo)
        if self.sensor_type_combo_label:
            self.sensor_type_combo_label.setVisible(False)

        # Units (Lake Shore)
        self.units_label = QtWidgets.QLabel("Units:")
        self.units_combo = QtWidgets.QComboBox()
        self.units_combo.setToolTip("Engineering units for the readout (e.g. Kelvin, Celsius).")
        layout.addRow(self.units_label, self.units_combo)

        # Range Selection
        self.range_label = QtWidgets.QLabel("Range:")
        self.range_combo = QtWidgets.QComboBox()
        self.range_combo.setToolTip("Measurement range. 'AUTO' selects valid range dynamically but is slower.")
        layout.addRow(self.range_label, self.range_combo)

        # NPLC Selection
        self.nplc_label = QtWidgets.QLabel("NPLC:")
        self.nplc_combo = QtWidgets.QComboBox()
        self.nplc_combo.setToolTip("Integration time in Power Line Cycles. Higher values (1-10) reduce noise; lower values (<1) are faster.")
        layout.addRow(self.nplc_label, self.nplc_combo)

        # Rate
        self.rate_spin = FormattedDoubleSpinBox()
        self.rate_spin.setRange(0.001, 100000.0)
        self.rate_spin.setValue(1.0)
        self.rate_spin.setToolTip("Desired sampling rate in Hz. Actual rate depends on hardware limits.")
        layout.addRow("Rate (Hz):", self.rate_spin)

        # Driver schema-based signal options (used for LS224 per-signal input programming)
        self.signal_options_group = QtWidgets.QGroupBox("Signal Options")
        self.signal_options_layout = QtWidgets.QVBoxLayout(self.signal_options_group)
        self.signal_options_layout.setContentsMargins(6, 6, 6, 6)
        self.signal_options_layout.setSpacing(6)
        self.signal_options_group.setVisible(False)
        layout.addRow(self.signal_options_group)

        # Buttons
        btn_box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        btn_box.accepted.connect(self.validate_and_accept)
        btn_box.rejected.connect(self.reject)
        layout.addRow(btn_box)

    def validate_and_accept(self):
        """Validate the signal configuration before accepting."""
        if not self.id_edit.text().strip():
            QtWidgets.QMessageBox.warning(self, "Validation Error", "Signal ID cannot be empty.")
            return

        # Validate using driver's validate_signal_configuration method
        dev_id = self.device_combo.currentData()
        channel = self.channel_combo.currentText()

        # Find driver class
        dev_conf = next((d for d in self.devices if d['id'] == dev_id), None)
        if dev_conf:
            driver_name = dev_conf.get('driver', '')
            try:
                cls = get_driver_class(driver_name)
                if cls:
                    # Build a temporary config to validate
                    temp_config = self.get_config()
                    read_opts = temp_config.get("read", {})

                    # Create ReadSettings from config
                    settings = ReadSettings(
                        mode=ReadMode(read_opts.get("mode", "single")),
                        rate_hz=read_opts.get("rate_hz", 1.0),
                        batch_size=read_opts.get("batch_size", 1),
                        options=read_opts.get("options", {})
                    )

                    # Validate using driver
                    cls.validate_signal_configuration(settings, channel)

            except ValueError as e:
                QtWidgets.QMessageBox.warning(
                    self,
                    "Validation Error",
                    f"Invalid signal configuration:\n\n{str(e)}"
                )
                return
            except Exception as e:
                # Log but don't block on unexpected errors during validation
                logger.warning(f"Could not validate signal config: {e}")

        self.accept()

    def _get_current_device_conf(self) -> Dict[str, Any]:
        """Get configuration dictionary for the currently selected device."""
        dev_id = self.device_combo.currentData()
        for dev in self.devices:
            if dev['id'] == dev_id:
                return dev
        return {}

    def _get_current_driver_caps(self) -> Dict[str, Any]:
        dev_conf = self._get_current_device_conf()
        dev_id = dev_conf.get('id')
        logger.debug(f"_get_current_driver_caps: current device ID = {dev_id}")

        if dev_conf:
            driver_name = dev_conf.get('driver')
            logger.debug(f"Found device {dev_id}, driver = {driver_name}")
            try:
                cls = get_driver_class(driver_name)
                if cls is None:
                    logger.error(f"Driver class not found for '{driver_name}'")
                    return {}
                caps = cls.get_capabilities()
                logger.debug(f"Driver capabilities: {list(caps.keys())}")
                return caps
            except Exception as e:
                logger.error(f"Error getting capabilities for {driver_name}: {e}", exc_info=True)
                return {}

        logger.error(f"Device {self.device_combo.currentData()} not found in devices list!")
        return {}

    def _clear_signal_dynamic_form(self):
        if self._signal_dynamic_form is not None:
            self._signal_dynamic_form.deleteLater()
            self._signal_dynamic_form = None

    def _build_lakeshore224_signal_form(self, caps: Dict[str, Any]):
        self._clear_signal_dynamic_form()
        dev_conf = self._get_current_device_conf()
        driver_name = str(dev_conf.get("driver", "")).strip()
        cls = get_driver_class(driver_name) if driver_name else None
        if cls is None:
            self._use_dynamic_signal_form = False
            self.signal_options_group.setVisible(False)
            return

        signal_def = cls.get_signal_config_definition()
        params = list(signal_def.parameters or [])
        if not params:
            self._use_dynamic_signal_form = False
            self.signal_options_group.setVisible(False)
            return

        from src.ui.dynamic_form import DynamicFormWidget

        initial_values = dict(caps.get("defaults", {}))
        if self.signal_data:
            initial_values.update(self.signal_data.get("read", {}).get("options", {}))

        self._signal_dynamic_form = DynamicFormWidget()
        self._signal_dynamic_form.set_parameters(params, initial_values)
        self.signal_options_layout.addWidget(self._signal_dynamic_form)
        self.signal_options_group.setVisible(True)
        self._use_dynamic_signal_form = True

    def _set_legacy_signal_fields_visible(self, visible: bool):
        widgets = [
            self.mode_label, self.mode_combo,
            self.readout_label, self.readout_combo,
            self.curve_mode_label, self.curve_mode_combo,
            self.standard_curve_label, self.standard_curve_combo,
            self.user_curve_info_label,
            self.sensor_type_label, self.sensor_type_info,
            self.sensor_type_combo,
            self.units_label, self.units_combo,
            self.range_label, self.range_combo,
            self.nplc_label, self.nplc_combo,
        ]
        for widget in widgets:
            widget.setVisible(visible)
        if self.sensor_type_combo_label:
            self.sensor_type_combo_label.setVisible(visible)

    def _on_device_changed(self):
        caps = self._get_current_driver_caps()
        logger.debug(f"Device changed, capabilities: modes={len(caps.get('modes', {}))}, nplc={len(caps.get('nplc', []))}, ranges={len(caps.get('ranges', {}))}")

        # Update Channels
        self.channel_combo.blockSignals(True)
        self.channel_combo.clear()
        channels = caps.get("channels", [])
        self.channel_combo.addItems(channels)
        # Ensure a deterministic initial selection when channels exist.
        if channels and self.channel_combo.currentIndex() < 0:
            self.channel_combo.setCurrentIndex(0)
        self.channel_combo.blockSignals(False)

        dev_conf = self._get_current_device_conf()
        driver_name = str(dev_conf.get("driver", "")).strip().lower()
        if driver_name == "lakeshore224":
            self._set_legacy_signal_fields_visible(False)
            self._build_lakeshore224_signal_form(caps)
            # Keep dependent state synced on startup so first-open values are deterministic.
            self._on_channel_changed()
            return

        # Legacy/manual signal UI for other drivers.
        self._use_dynamic_signal_form = False
        self.signal_options_group.setVisible(False)
        self._clear_signal_dynamic_form()
        self._set_legacy_signal_fields_visible(True)

        # Update Modes
        self.mode_combo.blockSignals(True)
        self.mode_combo.clear()
        modes = caps.get("modes", {})
        has_modes = len(modes) > 0
        logger.debug(f"Setting mode visibility to: {has_modes}")
        self.mode_label.setVisible(has_modes)
        self.mode_combo.setVisible(has_modes)

        if has_modes:
            self.mode_combo.setEnabled(True)
            for name, _scpi in modes.items():
                # Store friendly name as data, not SCPI command
                # This ensures consistency with schema validation
                self.mode_combo.addItem(name, name)
        else:
            self.mode_combo.addItem("Default")
            self.mode_combo.setEnabled(False)
        self.mode_combo.blockSignals(False)

        # Update Sensor Types (Lake Shore)
        # Update Readouts (New) and Units (Legacy)

        # Populate Readout Combo
        readouts = caps.get("readouts", [])
        readout_map = caps.get("readout_map", {})

        has_readouts = len(readouts) > 0
        self.readout_label.setVisible(has_readouts)
        self.readout_combo.setVisible(has_readouts)
        self.readout_combo.clear()

        if has_readouts:
            for r in readouts:
                display_name = readout_map.get(r, r)
                self.readout_combo.addItem(display_name, r)

        # Legacy Units Combo
        units = caps.get("units", [])
        # Only show units if readouts are missing OR if driver relies on 'units' but not 'readouts'
        # (Latter case covered by readouts above if driver is updated)
        # We assume if 'readouts' is present, we prefer it.
        # However, for backward compat with drivers that only have 'units', show units.

        has_units = len(units) > 0 and not has_readouts
        self.units_label.setVisible(has_units)
        self.units_combo.setVisible(has_units)
        self.units_combo.clear()
        if has_units:
            for u in units:
                display_name = readout_map.get(u, u)
                self.units_combo.addItem(display_name, u)

        # Determine if we should show sensor type info (LakeShore devices)
        sensor_types = caps.get("sensor_types", [])
        has_sensors = len(sensor_types) > 0
        sensor_map_strategy = caps.get("sensor_map_strategy", "global_groups" if has_sensors and has_readouts else None)

        # Legacy fallback logic: if has_sensors + has_readouts but no strategy, assume old LakeShore 218 behavior (global_groups)
        is_lakeshore_legacy = has_sensors and has_readouts and not caps.get("sensor_map_strategy")
        if is_lakeshore_legacy:
            sensor_map_strategy = "global_groups"

        has_sensor_config = (sensor_map_strategy is not None)

        # Show/Hide Sensor Type UI elements

        # 1. Read-only Info (for global_groups)
        show_info = (sensor_map_strategy == "global_groups")
        self.sensor_type_label.setVisible(show_info)
        self.sensor_type_info.setVisible(show_info)

        # 2. Editable Combo (for per_signal)
        show_combo = (sensor_map_strategy == "per_signal")
        self.sensor_type_combo.setVisible(show_combo)
        if self.sensor_type_combo_label:
            self.sensor_type_combo_label.setVisible(show_combo)

        # Populate sensor type combo if needed
        self.sensor_type_combo.blockSignals(True)
        self.sensor_type_combo.clear()
        if show_combo and has_sensors:
            for st in sensor_types:
                self.sensor_type_combo.addItem(st, st)
        self.sensor_type_combo.blockSignals(False)

        if has_sensor_config:
            # Update effective sensor type (either from group config or combo selection)
            # This triggers curve filtering
            self._update_effective_sensor_type()

        # Update NPLC
        self.nplc_combo.clear()
        nplcs = caps.get("nplc", [])
        has_nplc = len(nplcs) > 0
        self.nplc_label.setVisible(has_nplc)
        self.nplc_combo.setVisible(has_nplc)

        if has_nplc:
            self.nplc_combo.setEnabled(True)
            for n in nplcs:
                # Format display text with spaces
                display_text = format_number_with_spaces(n)
                self.nplc_combo.addItem(display_text, n)
        else:
            self.nplc_combo.addItem("N/A")
            self.nplc_combo.setEnabled(False)

        # Update Range - note that ranges are mode-dependent for DMMs
        ranges_map = caps.get("ranges", {})
        has_ranges = len(ranges_map) > 0
        self.range_label.setVisible(has_ranges)
        self.range_combo.setVisible(has_ranges)

        # Set defaults BEFORE calling _on_mode_changed
        defaults = caps.get("defaults", {})
        if "nplc" in defaults and has_nplc:
            # Find by data first (the actual value)
            idx = self.nplc_combo.findData(defaults["nplc"])
            if idx >= 0:
                self.nplc_combo.setCurrentIndex(idx)
            else:
                # Fallback to text match
                formatted = format_number_with_spaces(defaults["nplc"])
                idx = self.nplc_combo.findText(formatted)
                if idx >= 0: self.nplc_combo.setCurrentIndex(idx)

        if "mode" in defaults and has_modes:
            idx = self.mode_combo.findText(defaults["mode"])
            if idx >= 0: self.mode_combo.setCurrentIndex(idx)
        if "sensor_type" in defaults and has_sensors:
            idx = self.sensor_type_combo.findText(defaults["sensor_type"])
            if idx >= 0: self.sensor_type_combo.setCurrentIndex(idx)
        if "units" in defaults and has_units:
            idx = self.units_combo.findText(defaults["units"])
            if idx >= 0: self.units_combo.setCurrentIndex(idx)

        # Set default curve mode
        if "curve_mode" in defaults:
            idx = self.curve_mode_combo.findData(defaults["curve_mode"])
            if idx >= 0: self.curve_mode_combo.setCurrentIndex(idx)

        # NOW call _on_mode_changed to populate ranges based on selected mode
        self._on_mode_changed()

        # Update curve visibility based on readout
        self._on_readout_changed()
        # Keep dependent labels/filtering in sync even before first paint.
        self._on_channel_changed()

    def _on_readout_changed(self):
        """Show/hide curve fields based on whether temperature readout is selected."""
        # Check if current readout is temperature
        readout = self.readout_combo.currentData() or self.readout_combo.currentText()
        is_temperature = readout in {"temperature_K", "temperature_C"}

        # Only show curve fields if readout combo is visible (LakeShore) AND temperature selected
        show_curve = not self.readout_combo.isHidden() and is_temperature

        self.curve_mode_label.setVisible(show_curve)
        self.curve_mode_combo.setVisible(show_curve)

        # Call curve mode changed to update standard curve visibility
        if show_curve:
            self._on_curve_mode_changed()
        else:
            self.standard_curve_label.setVisible(False)
            self.standard_curve_combo.setVisible(False)
            self.user_curve_info_label.setVisible(False)

    def _on_channel_changed(self):
        """Update sensor type, user curve info, and curve filtering when channel selection changes."""
        # Update effective sensor type display and filter curves.
        # Always run; _update_effective_sensor_type handles hidden/unsupported states.
        self._update_effective_sensor_type()

        # Update the user curve info label if it's currently visible
        if not self.user_curve_info_label.isHidden():
            self._on_curve_mode_changed()

    def _on_curve_mode_changed(self):
        """Show/hide standard curve field based on curve mode selection."""
        curve_mode = self.curve_mode_combo.currentData()
        show_standard = (curve_mode == "standard" and
                        not self.curve_mode_combo.isHidden())

        self.standard_curve_label.setVisible(show_standard)
        self.standard_curve_combo.setVisible(show_standard)

        # Show info label for user curve mode
        show_user_info = (curve_mode == "user" and
                         not self.curve_mode_combo.isHidden())

        if show_user_info:
            # Calculate which user curve this channel will use
            channel_text = self.channel_combo.currentText()
            try:
                # Parse channel number (e.g., "A1" -> 1, "B5" -> 5)
                if channel_text and (channel_text.startswith("A") or channel_text.startswith("B")):
                    ch_num = int(channel_text[1:])
                else:
                    ch_num = int(channel_text)

                # User curves are 21-28 for inputs 1-8
                user_curve_num = 20 + ch_num
                self.user_curve_info_label.setText(
                    f"ℹ This will use User Curve {user_curve_num} (stored for Input {ch_num}). "
                    f"User curves are input-specific and cannot be shared."
                )
            except (ValueError, IndexError):
                self.user_curve_info_label.setText(
                    "ℹ User curves are stored per input (curves 21-28 for inputs 1-8) and cannot be shared."
                )

        self.user_curve_info_label.setVisible(show_user_info)

    def _get_effective_sensor_type(self) -> tuple:
        """Get the effective sensor type for the current channel.

        Returns:
            (sensor_type_name, group_letter_or_None)
        """
        caps = self._get_current_driver_caps()
        if not caps:
             return None, None

        sensor_map_strategy = caps.get("sensor_map_strategy")

        # Legacy fallback
        if not sensor_map_strategy:
            current_dev_conf = self._get_current_device_conf()
            if current_dev_conf and "lakeshore218" in current_dev_conf.get("driver", ""):
                 sensor_map_strategy = "global_groups"

        if sensor_map_strategy == "per_signal":
            # Per-signal: Sensor type comes from the combo box on this form
            if self._use_dynamic_signal_form and self._signal_dynamic_form is not None:
                st = self._signal_dynamic_form.get_value("sensor_type")
                if st:
                    return str(st), None
            if self.sensor_type_combo.isVisible():
                st = self.sensor_type_combo.currentText()
                if st:
                     return st, None
            # Or from loaded options if combo not ready?
            return self.signal_data.get("options", {}).get("sensor_type"), None

        elif sensor_map_strategy == "global_groups":
            # Group-based: Sensor type comes from device global options
            channel_text = self.channel_combo.currentText()
            if not channel_text:
                return None, None

            sensor_groups = caps.get("sensor_groups", {})
            group_option_map = caps.get("group_sensor_option_map", {})

            # Find which group this channel belongs to
            found_group = None

            # Try strategy-based lookup
            for grp, channels in sensor_groups.items():
                # Check for exact match or simple integer match
                for ch_def in channels:
                    if ch_def == channel_text:
                        found_group = grp; break
                    # Try removing parsed A/B prefix
                    if channel_text.startswith(ch_def): # A1 starts with A? No.
                        pass
                if found_group: break

            # Legacy hardcoded lookup if no groups defined (fallback)
            if not found_group:
                try:
                    if channel_text.startswith("A") or channel_text.startswith("B"):
                        ch_num = int(channel_text[1:])
                    else:
                        ch_num = int(channel_text)

                    if sensor_groups:
                         # If we have groups defined but simple string match failed, try numeric check against group lists
                         # This assumes group lists are strings of numbers or something similar
                         # Let's just implement the legacy logic for LS218 specifically if all else fails
                         pass

                    # Original LS218 logic
                    if 1 <= ch_num <= 4: found_group = "A"
                    elif 5 <= ch_num <= 8: found_group = "B"
                except (ValueError, IndexError):
                    pass

            if found_group:
                 current_dev_conf = self._get_current_device_conf() or {}
                 opts = current_dev_conf.get("options", {})
                 opt_key = group_option_map.get(found_group, f"group_{found_group.lower()}_sensor_type")
                 default_sensor = opts.get(opt_key)
                 if default_sensor is None:
                     default_sensor = caps.get("defaults", {}).get(opt_key)
                 if default_sensor is None:
                     default_sensor = caps.get("defaults", {}).get("sensor_type", "Diode")
                 return default_sensor, found_group

        return None, None

    def _update_effective_sensor_type(self):
        """Update the sensor type info label and filter standard curves based on effective sensor type."""
        sensor_type, group = self._get_effective_sensor_type()

        # Use hidden-state (not visible-state) so this also runs during dialog initialization.
        if not self.sensor_type_info.isHidden():
            if sensor_type and group:
                self.sensor_type_info.setText(f"{sensor_type} (Group {group})")
            else:
                self.sensor_type_info.setText("(Select a channel)")

        if sensor_type:
            self._filter_standard_curves_by_sensor_type(sensor_type)

    def _filter_standard_curves_by_sensor_type(self, sensor_type: str):
        """Filter the standard curve combo to show only curves compatible with the sensor type."""
        caps = self._get_current_driver_caps()
        curves_by_sensor = caps.get("curves_by_sensor_type", {})

        # Get compatible curves for this sensor type
        compatible_curves = curves_by_sensor.get(sensor_type, [])

        # Remember current selection if any
        current_curve = self.standard_curve_combo.currentData()

        # Clear and repopulate
        self.standard_curve_combo.clear()

        if compatible_curves:
            for curve_info in compatible_curves:
                self.standard_curve_combo.addItem(curve_info["display"], curve_info["number"])

            # Restore selection if it's still valid
            if current_curve is not None:
                idx = self.standard_curve_combo.findData(current_curve)
                if idx >= 0:
                    self.standard_curve_combo.setCurrentIndex(idx)
        else:
            # No compatible standard curves - user must use user curve or existing
            self.standard_curve_combo.addItem("(No standard curves for this sensor type)", None)
            self.standard_curve_combo.setEnabled(False)

            # If "standard" mode was selected, switch to "existing" with a warning
            if self.curve_mode_combo.currentData() == "standard":
                logger.warning(f"No standard curves available for sensor type '{sensor_type}'. Switching to 'existing' mode.")
                idx = self.curve_mode_combo.findData("existing")
                if idx >= 0:
                    self.curve_mode_combo.setCurrentIndex(idx)

        # Re-enable if we have curves
        if compatible_curves:
            self.standard_curve_combo.setEnabled(True)

    def _on_mode_changed(self):
        caps = self._get_current_driver_caps()
        # Use currentData (SCPI) if available, otherwise Text
        mode_key = self.mode_combo.currentData() or self.mode_combo.currentText()

        # Only update ranges if this device supports ranges
        # Use not isHidden() because isVisible() returns False during init
        if self.range_combo.isHidden():
            return

        self.range_combo.clear()
        self.range_combo.addItem("AUTO")

        ranges_map = caps.get("ranges", {})
        selected_ranges = []

        if mode_key in ranges_map:
            selected_ranges = ranges_map[mode_key]
        # Also try friendly name just in case mapping differs
        elif self.mode_combo.currentText() in ranges_map:
             selected_ranges = ranges_map[self.mode_combo.currentText()]

        for r in selected_ranges:
            display_text = format_number_with_spaces(r)
            self.range_combo.addItem(display_text, r)

        # If driver has no ranges at all (e.g. LakeShore)
        if not ranges_map:
             self.range_combo.addItem("N/A")
             self.range_combo.setEnabled(False)
             return

        self.range_combo.setEnabled(True)

    def _load_data(self):
        try:
            self._load_data_impl()
        except Exception as e:
            logger.exception(f"Error loading signal data: {e}")
            QtWidgets.QMessageBox.warning(
                self, "Error",
                f"Error loading signal configuration:\n{str(e)}\n\nPlease check the logs for details."
            )

    def _load_data_impl(self):
        if not self.signal_data:
            # For new signals, trigger device changed with first device
            if self.device_combo.count() > 0:
                self._on_device_changed()
            return

        logger.debug(f"Loading signal data: {self.signal_data}")

        self.id_edit.setText(self.signal_data.get("id", ""))

        # Get saved options early so we can use them during device change
        read_opts = self.signal_data.get("read", {})
        opts = read_opts.get("options", {})
        logger.debug(f"Signal options to restore: {opts}")

        dev_idx = self.device_combo.findData(self.signal_data.get("device"))
        if dev_idx >= 0:
            # Block signals temporarily to avoid double-triggering
            self.device_combo.blockSignals(True)
            self.device_combo.setCurrentIndex(dev_idx)
            self.device_combo.blockSignals(False)
            # Manually trigger the change to update UI
            self._on_device_changed()
        else:
            # Device not found, trigger with current selection
            logger.warning(f"Device {self.signal_data.get('device')} not found")
            self._on_device_changed()

        ch_idx = self.channel_combo.findText(str(self.signal_data.get("channel")))
        if ch_idx >= 0:
            self.channel_combo.setCurrentIndex(ch_idx)

        if "rate_hz" in read_opts:
            self.rate_spin.setValue(float(read_opts["rate_hz"]))

        if self._use_dynamic_signal_form and self._signal_dynamic_form is not None:
            self._signal_dynamic_form.set_values(opts)
            return

        # Restore Measurement Mode (Function) - Block signals to avoid premature range update
        # Use not isHidden() instead of isVisible() to work during initialization
        if "mode" in opts and not self.mode_combo.isHidden():
            saved_mode = opts["mode"]
            self.mode_combo.blockSignals(True)

            # Try to find by data (friendly name)
            idx = self.mode_combo.findData(saved_mode)
            if idx < 0:
                # Try by text (friendly name)
                idx = self.mode_combo.findText(saved_mode)

            # Backward compatibility: if saved_mode is SCPI command, convert to friendly name
            if idx < 0:
                # Try to map SCPI command to friendly name
                caps = self._get_current_driver_caps()
                modes = caps.get("modes", {})
                for friendly_name, scpi_cmd in modes.items():
                    if scpi_cmd == saved_mode:
                        idx = self.mode_combo.findData(friendly_name)
                        if idx >= 0:
                            logger.debug(f"Converted SCPI mode '{saved_mode}' to friendly name '{friendly_name}'")
                            break

            if idx >= 0:
                self.mode_combo.setCurrentIndex(idx)
                logger.debug(f"Restored mode to index {idx}: {saved_mode}")
            else:
                logger.warning(f"Could not find mode: {saved_mode}")
            self.mode_combo.blockSignals(False)

        # NOW trigger range update with correct mode selected
        if not self.mode_combo.isHidden():
            logger.debug(f"Triggering _on_mode_changed, current mode: {self.mode_combo.currentText()}")
            self._on_mode_changed()
            logger.debug(f"Range combo now has {self.range_combo.count()} items")

        if "nplc" in opts and not self.nplc_combo.isHidden():
            val = opts["nplc"]
            idx = self.nplc_combo.findData(val)
            if idx >= 0:
                self.nplc_combo.setCurrentIndex(idx)
            else:
                text = format_number_with_spaces(val)
                idx = self.nplc_combo.findText(text)
                if idx >= 0: self.nplc_combo.setCurrentIndex(idx)

        # Restore Range AFTER mode change populated the options
        if "range" in opts and not self.range_combo.isHidden():
            val = opts["range"]
            idx = self.range_combo.findData(val)
            if idx < 0:
                # Try formatted text match
                text = format_number_with_spaces(val) if val != "AUTO" else "AUTO"
                idx = self.range_combo.findText(text)
            if idx >= 0:
                self.range_combo.setCurrentIndex(idx)
                logger.debug(f"Restored range to index {idx}: {val}")
            else:
                logger.warning(f"Could not find range: {val}")

        if "sensor_type" in opts and not self.sensor_type_combo.isHidden():
            idx = self.sensor_type_combo.findText(opts["sensor_type"])
            if idx >= 0: self.sensor_type_combo.setCurrentIndex(idx)

        if "units" in opts and not self.units_combo.isHidden():
            idx = self.units_combo.findText(opts["units"])
            if idx >= 0: self.units_combo.setCurrentIndex(idx)

        if "readout" in opts and not self.readout_combo.isHidden():
            # Try to match by data first (key), then by display text
            idx = self.readout_combo.findData(opts["readout"])
            if idx < 0:
                idx = self.readout_combo.findText(opts["readout"])
            if idx >= 0:
                self.readout_combo.setCurrentIndex(idx)

        # Restore curve settings (after readout is set)
        if "curve_mode" in opts and not self.curve_mode_combo.isHidden():
            idx = self.curve_mode_combo.findData(opts["curve_mode"])
            if idx >= 0:
                self.curve_mode_combo.setCurrentIndex(idx)

        if "standard_curve" in opts and not self.standard_curve_combo.isHidden():
            idx = self.standard_curve_combo.findData(opts["standard_curve"])
            if idx >= 0:
                self.standard_curve_combo.setCurrentIndex(idx)

        # Update curve field visibility based on loaded readout
        self._on_readout_changed()

    def get_config(self) -> Dict[str, Any]:
        # Helper to get numeric value from combo data or fall back to text
        def get_numeric_from_combo(combo: QtWidgets.QComboBox):
            val = combo.currentData()
            if val is not None:
                return val
            text = combo.currentText().replace(" ", "").replace(",", "")
            try:
                if "." in text:
                    return float(text)
                return int(text)
            except ValueError:
                return 1.0 # Default fallback

        options = {}

        if self._use_dynamic_signal_form and self._signal_dynamic_form is not None:
            options = self._signal_dynamic_form.get_visible_values()
            config = {
                "id": self.id_edit.text(),
                "device": self.device_combo.currentData(),
                "channel": self.channel_combo.currentText(),
                "unit": "",
                "read": {
                    "mode": "single",
                    "rate_hz": self.rate_spin.value(),
                    "batch_size": 1,
                    "options": options,
                },
                "plugins": [],
            }
            logger.debug(f"get_config returning (dynamic signal form): {config}")
            return config

        # Log visibility status for debugging
        # Use not isHidden() instead of isVisible() because exec_() returns after dialog is hidden
        logger.debug(f"Combo NOT HIDDEN state - Mode: {not self.mode_combo.isHidden()}, Range: {not self.range_combo.isHidden()}, NPLC: {not self.nplc_combo.isHidden()}")
        logger.debug(f"Combo enabled - Mode: {self.mode_combo.isEnabled()}, Range: {self.range_combo.isEnabled()}, NPLC: {self.nplc_combo.isEnabled()}")

        # Only include NPLC if visible and enabled (DMM devices)
        if not self.nplc_combo.isHidden() and self.nplc_combo.isEnabled():
            nplc_val = get_numeric_from_combo(self.nplc_combo)
            options["nplc"] = nplc_val
            logger.debug(f"Saving NPLC: {nplc_val}")
        else:
            logger.debug(f"NOT saving NPLC - not hidden={not self.nplc_combo.isHidden()}, enabled={self.nplc_combo.isEnabled()}")

        # Only include Mode if visible and has actual data or text (DMM devices)
        if not self.mode_combo.isHidden():
            mode_data = self.mode_combo.currentData()
            mode_text = self.mode_combo.currentText()
            logger.debug(f"Mode combo - data={mode_data}, text={mode_text}")
            if mode_data:
                options["mode"] = mode_data
                logger.debug(f"Saving mode (from data): {mode_data}")
            elif mode_text and mode_text != "Default":
                options["mode"] = mode_text
                logger.debug(f"Saving mode (from text): {mode_text}")
            else:
                logger.debug(f"NOT saving mode - data is None and text is '{mode_text}'")
        else:
            logger.debug("Mode combo HIDDEN")

        # Only include Range if visible and enabled (including AUTO)
        if not self.range_combo.isHidden() and self.range_combo.isEnabled():
            range_data = self.range_combo.currentData()
            range_text = self.range_combo.currentText()
            logger.debug(f"Range combo: data={range_data}, text={range_text}")

            if range_text and range_text != "N/A":
                if range_text == "AUTO":
                    # Don't save AUTO as it's the default
                    logger.debug("Range is AUTO, not saving")
                    pass
                elif range_data is not None:
                    options["range"] = range_data
                    logger.debug(f"Saving range: {range_data}")
                else:
                    # Try to parse text back to raw number
                    clean = range_text.replace(" ", "").replace(",", "")
                    try:
                        parsed = float(clean) if "." in clean else int(clean)
                        options["range"] = parsed
                        logger.debug(f"Saving range (parsed from text): {parsed}")
                    except ValueError:
                        options["range"] = range_text
                        logger.debug(f"Saving range (as string): {range_text}")

        # Add readout if visible (LakeShore devices)
        if not self.readout_combo.isHidden() and self.readout_combo.currentText():
            options["readout"] = self.readout_combo.currentData() or self.readout_combo.currentText()

        # Add curve settings if visible (LakeShore temperature readouts)
        if not self.curve_mode_combo.isHidden():
            curve_mode = self.curve_mode_combo.currentData()
            if curve_mode:
                options["curve_mode"] = curve_mode

                # Only save standard_curve if mode is "standard" and field is visible
                if curve_mode == "standard" and not self.standard_curve_combo.isHidden():
                    standard_curve = self.standard_curve_combo.currentData()
                    if standard_curve is not None:
                        options["standard_curve"] = standard_curve

        # NOTE: sensor_type is NOT saved at signal level - it's configured at device level
        # per group (Group A for channels 1-4, Group B for channels 5-8)

        # Add units if visible (legacy support)
        if not self.units_combo.isHidden() and self.units_combo.currentText():
            options["units"] = self.units_combo.currentData() or self.units_combo.currentText()

        config = {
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

        logger.debug(f"get_config returning: {config}")
        return config


class DeviceConfigDialog(QtWidgets.QDialog):
    """
    Dialog for configuring device settings.

    Dynamically generates form fields based on the driver's get_global_config_definition().
    Supports both the new schema-based approach and legacy capabilities for backward compatibility.
    """
    def __init__(self, parent=None, device_data=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.device_data = device_data or {}
        self.setWindowTitle("Configure Device")
        self.resize(760, 620)
        self._dynamic_form = None
        self._sensor_type_widgets: Dict[str, QtWidgets.QComboBox] = {}
        self._setup_ui()
        self._apply_screen_constraints()
        self._load_data()

    def _apply_screen_constraints(self) -> None:
        """Keep the dialog usable on small displays."""
        screen = QtWidgets.QApplication.primaryScreen()
        if not screen:
            return
        available = screen.availableGeometry()
        self.setMaximumWidth(max(500, int(available.width() * 0.95)))
        self.setMaximumHeight(max(420, int(available.height() * 0.9)))

    def _setup_ui(self):
        layout = QtWidgets.QFormLayout(self)
        layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.setSpacing(10)

        self.id_edit = QtWidgets.QLineEdit()
        self.id_edit.setPlaceholderText("e.g. my_multimeter")
        self.id_edit.setToolTip("Unique name for this device used in configuration.")
        layout.addRow("Device ID:", self.id_edit)

        self.resource_edit = QtWidgets.QLineEdit()
        self.resource_edit.setPlaceholderText("e.g. GPIB0::22::INSTR")
        self.resource_edit.setToolTip("VISA resource address for connection (e.g. GPIB0::12::INSTR, TCPIP::...)")
        layout.addRow("VISA Resource:", self.resource_edit)

        self.driver_combo = QtWidgets.QComboBox()
        self.driver_combo.setToolTip("Python driver that manages communication with this device.")
        # Populate with registered drivers
        try:
            drivers = list_registered_drivers()
            self.driver_combo.addItems(sorted(drivers))
        except Exception:
            self.driver_combo.addItems(["daq6510", "dmm6500", "dmm7510", "mock_daq6510"])

        self.driver_combo.currentTextChanged.connect(self._on_driver_changed)
        layout.addRow("Driver:", self.driver_combo)

        # Container for dynamic options - uses new DynamicFormWidget
        self.options_group = QtWidgets.QGroupBox("Driver Options")
        options_group_layout = QtWidgets.QVBoxLayout(self.options_group)
        options_group_layout.setContentsMargins(5, 10, 5, 5)

        self.options_scroll = QtWidgets.QScrollArea()
        self.options_scroll.setWidgetResizable(True)
        self.options_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.options_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)
        self.options_scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAsNeeded)

        self.options_content = QtWidgets.QWidget()
        self.options_layout = QtWidgets.QVBoxLayout(self.options_content)
        self.options_layout.setContentsMargins(0, 0, 0, 0)
        self.options_layout.setSpacing(8)
        self.options_scroll.setWidget(self.options_content)
        options_group_layout.addWidget(self.options_scroll)
        self.options_group.setVisible(False)  # Hidden by default
        layout.addRow(self.options_group)

        # Legacy dynamic widgets storage (for backward compatibility with old schema)
        self._dynamic_widgets = {}

        btn_box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        btn_box.accepted.connect(self.validate_and_accept)
        btn_box.rejected.connect(self.reject)
        layout.addRow(btn_box)

    @staticmethod
    def _is_lakeshore224_driver(driver_name: str) -> bool:
        return driver_name.strip().lower() == "lakeshore224"

    @staticmethod
    def _is_lakeshore224_sensor_param(param_name: str) -> bool:
        token = param_name.strip().lower()
        if not token.startswith("input_") or not token.endswith("_sensor_type"):
            return False
        input_name = token[len("input_"):-len("_sensor_type")]
        return bool(re.fullmatch(r"(a|b|c[1-5]|d[1-5])", input_name))

    @staticmethod
    def _extract_lakeshore224_input_name(param_name: str) -> str:
        token = param_name.strip().lower()
        if not token.startswith("input_") or not token.endswith("_sensor_type"):
            return param_name
        return token[len("input_"):-len("_sensor_type")].upper()

    def _build_lakeshore224_sensor_grid(self, parameters: List[Any], initial_values: Dict[str, Any]) -> None:
        """Render LS224 per-input sensor types in a compact 3x4-like layout."""
        group = QtWidgets.QGroupBox("Sensor Types by Input")
        group_layout = QtWidgets.QVBoxLayout(group)
        group_layout.setContentsMargins(8, 8, 8, 8)
        group_layout.setSpacing(6)

        help_label = QtWidgets.QLabel("Set sensor type for each physical input (A, B, C1-C5, D1-D5).")
        help_label.setWordWrap(True)
        group_layout.addWidget(help_label)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        columns = 4

        def sort_key(param: Any) -> Any:
            input_name = self._extract_lakeshore224_input_name(param.name)
            match = re.fullmatch(r"([A-Z])(\d+)?", input_name)
            if not match:
                return (99, 99, input_name)
            group_name = match.group(1)
            number = int(match.group(2)) if match.group(2) else 0
            group_order = {"A": 0, "B": 1, "C": 2, "D": 3}.get(group_name, 99)
            return (group_order, number, input_name)

        for index, param in enumerate(sorted(parameters, key=sort_key)):
            row = index // columns
            col = index % columns

            cell = QtWidgets.QWidget()
            cell_layout = QtWidgets.QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(4)

            input_name = self._extract_lakeshore224_input_name(param.name)
            input_label = QtWidgets.QLabel(f"Input {input_name}")
            cell_layout.addWidget(input_label)

            combo = QtWidgets.QComboBox()
            combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContentsOnFirstShow)
            if param.description:
                combo.setToolTip(param.description)
                input_label.setToolTip(param.description)

            for option in param.options:
                combo.addItem(str(option.label), option.value)

            initial_value = initial_values.get(param.name, param.default)
            if initial_value is not None:
                selected_index = -1
                for i in range(combo.count()):
                    if combo.itemData(i) == initial_value:
                        selected_index = i
                        break
                if selected_index < 0:
                    selected_index = combo.findText(str(initial_value))
                if selected_index >= 0:
                    combo.setCurrentIndex(selected_index)

            self._sensor_type_widgets[param.name] = combo
            cell_layout.addWidget(combo)
            grid.addWidget(cell, row, col)

        for col in range(columns):
            grid.setColumnStretch(col, 1)

        group_layout.addLayout(grid)
        self.options_layout.addWidget(group)

    def _on_driver_changed(self, driver_name: str):
        """Handle driver selection change - rebuild the options form."""
        self._clear_options_ui()

        try:
            cls = get_driver_class(driver_name)
            if not cls:
                self.options_group.setVisible(False)
                return

            # Try new schema-based approach first
            global_def = cls.get_global_config_definition()

            if global_def and global_def.parameters:
                # Use new DynamicFormWidget approach
                from src.ui.dynamic_form import DynamicFormWidget

                initial_values = self.device_data.get("options", {}) if self.device_data.get("driver") == driver_name else {}
                parameters = list(global_def.parameters)

                if self._is_lakeshore224_driver(driver_name):
                    sensor_params = [p for p in parameters if self._is_lakeshore224_sensor_param(p.name)]
                    remaining_params = [p for p in parameters if not self._is_lakeshore224_sensor_param(p.name)]

                    if sensor_params:
                        self._build_lakeshore224_sensor_grid(sensor_params, initial_values)

                    if remaining_params:
                        self._dynamic_form = DynamicFormWidget()
                        self._dynamic_form.set_parameters(remaining_params, initial_values)
                        self.options_layout.addWidget(self._dynamic_form)

                    self.options_group.setVisible(bool(sensor_params or remaining_params))
                    logger.debug(
                        "Built LS224 device form with compact sensor grid (%d) + dynamic params (%d)",
                        len(sensor_params),
                        len(remaining_params),
                    )
                else:
                    self._dynamic_form = DynamicFormWidget()
                    self._dynamic_form.set_parameters(parameters, initial_values)
                    self.options_layout.addWidget(self._dynamic_form)
                    self.options_group.setVisible(True)
                    logger.debug(f"Built dynamic form for {driver_name} with {len(parameters)} parameters")
            else:
                # Fallback to legacy capabilities approach
                caps = cls.get_capabilities()
                schema = caps.get("device_schema")

                if not schema:
                    schema = self._synthesize_schema_from_caps(caps)

                if schema:
                    self._build_legacy_options_ui(schema)
                    self.options_group.setVisible(True)
                else:
                    self.options_group.setVisible(False)

        except Exception as e:
            logger.error(f"Error loading driver options: {e}", exc_info=True)
            self.options_group.setVisible(False)

    def _synthesize_schema_from_caps(self, caps: Dict[str, Any]) -> Dict[str, Any]:
        """Create a minimal schema from capabilities if explicit schema is missing (legacy support)."""
        props = {}

        if "read_strategies" in caps:
            props["read_strategy"] = {
                "title": "Read Strategy",
                "type": "string",
                "enum": caps["read_strategies"],
                "default": caps.get("defaults", {}).get("read_strategy"),
                "description": "Controls how readings are fetched."
            }

        if "curve_policies" in caps:
            props["curve_policy"] = {
                "title": "Curve Policy",
                "type": "string",
                "enum": caps["curve_policies"],
                "description": "Controls device curve handling."
            }

        if "filter_policies" in caps:
            props["filter_policy"] = {
                "title": "Filter Policy",
                "type": "string",
                "enum": caps["filter_policies"],
                "description": "Controls input digital filtering."
            }

        if "sensor_types" in caps:
            props["status_enabled"] = {
                "title": "Enable Status Polling",
                "type": "boolean",
                "default": False,
            }
            props["group_a_sensor"] = {
                "title": "Group A Sensor (1-4)",
                "type": "string",
                "enum": caps["sensor_types"],
            }
            props["group_b_sensor"] = {
                "title": "Group B Sensor (5-8)",
                "type": "string",
                "enum": caps["sensor_types"],
            }

        if not props:
            return {}

        return {"type": "object", "properties": props}

    def _clear_options_ui(self):
        """Clear all dynamic options widgets."""
        # Clear new dynamic form
        if self._dynamic_form:
            self._dynamic_form.deleteLater()
            self._dynamic_form = None

        # Clear any remaining widgets in layout
        while self.options_layout.count():
            item = self.options_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        self._dynamic_widgets = {}
        self._sensor_type_widgets = {}

    def _build_legacy_options_ui(self, schema: Dict[str, Any]):
        """Build options UI from legacy JSON schema format (backward compatibility)."""
        props = schema.get("properties", {})
        form_layout = QtWidgets.QFormLayout()

        for key, prop_def in props.items():
            label_text = prop_def.get("title", key)
            widget = None
            prop_type = prop_def.get("type", "string")

            if "enum" in prop_def:
                widget = QtWidgets.QComboBox()
                enum_values = sorted(prop_def["enum"], key=lambda item: str(item).casefold())
                widget.addItems([str(item) for item in enum_values])
                default_val = prop_def.get("default")
                if default_val:
                    idx = widget.findText(str(default_val))
                    if idx >= 0:
                        widget.setCurrentIndex(idx)

            elif prop_type == "boolean":
                widget = QtWidgets.QCheckBox()
                if prop_def.get("default") is True:
                    widget.setChecked(True)

            elif prop_type == "integer":
                widget = QtWidgets.QSpinBox()
                widget.setRange(-999999, 999999)
                if "default" in prop_def:
                    widget.setValue(prop_def["default"])

            else:
                widget = QtWidgets.QLineEdit()
                if "default" in prop_def:
                    widget.setText(str(prop_def["default"]))

            if widget:
                label_widget = QtWidgets.QLabel(label_text + ":")
                if prop_def.get("description"):
                    desc = prop_def["description"]
                    widget.setToolTip(desc)
                    label_widget.setToolTip(desc)

                form_layout.addRow(label_widget, widget)
                self._dynamic_widgets[key] = {"type": "standard", "widget": widget}

        container = QtWidgets.QWidget()
        container.setLayout(form_layout)
        self.options_layout.addWidget(container)

    def validate_and_accept(self):
        """Validate the configuration before accepting."""
        if not self.id_edit.text().strip():
            QtWidgets.QMessageBox.warning(self, "Validation Error", "Device ID cannot be empty.")
            return

        if not self.resource_edit.text().strip():
            QtWidgets.QMessageBox.warning(self, "Validation Error", "VISA Resource cannot be empty.")
            return

        # Validate global configuration using driver's validation method
        driver_name = self.driver_combo.currentText()
        try:
            cls = get_driver_class(driver_name)
            if cls:
                options = self._get_options()
                cls.validate_global_configuration(options)
        except ValueError as e:
            QtWidgets.QMessageBox.warning(self, "Validation Error", str(e))
            return
        except Exception as e:
            logger.warning(f"Could not validate device config: {e}")

        self.accept()

    def _load_data(self):
        """Load existing device data into the form."""
        self.id_edit.setText(self.device_data.get("id", ""))
        self.resource_edit.setText(self.device_data.get("resource", ""))
        driver = self.device_data.get("driver", "")
        idx = self.driver_combo.findText(driver)
        if idx >= 0:
            self.driver_combo.setCurrentIndex(idx)

        # Options are loaded via _on_driver_changed when driver is set
        # For new dynamic form, values are passed during set_parameters
        # For legacy widgets, we need to load them here
        options = self.device_data.get("options", {})
        self._load_legacy_options(options)

    def _load_legacy_options(self, options: Dict[str, Any]):
        """Load options into legacy widgets."""
        for key, value in options.items():
            if key in self._dynamic_widgets:
                entry = self._dynamic_widgets[key]
                if entry["type"] == "standard":
                    widget = entry["widget"]
                    if isinstance(widget, QtWidgets.QComboBox):
                        idx = widget.findText(str(value))
                        if idx >= 0:
                            widget.setCurrentIndex(idx)
                    elif isinstance(widget, QtWidgets.QCheckBox):
                        widget.setChecked(bool(value))
                    elif isinstance(widget, QtWidgets.QLineEdit):
                        widget.setText(str(value))
                    elif isinstance(widget, QtWidgets.QSpinBox):
                        widget.setValue(int(value))

    def _get_options(self) -> Dict[str, Any]:
        """Get options from either new dynamic form or legacy widgets."""
        options = {}

        # New dynamic form (schema-based)
        if self._dynamic_form:
            options.update(self._dynamic_form.get_visible_values())

        # Legacy fallback widgets
        if not self._dynamic_form:
            for key, entry in self._dynamic_widgets.items():
                if entry["type"] == "standard":
                    widget = entry["widget"]
                    if isinstance(widget, QtWidgets.QComboBox):
                        options[key] = widget.currentText()
                    elif isinstance(widget, QtWidgets.QCheckBox):
                        options[key] = widget.isChecked()
                    elif isinstance(widget, QtWidgets.QLineEdit):
                        options[key] = widget.text()
                    elif isinstance(widget, QtWidgets.QSpinBox):
                        options[key] = widget.value()

        # Dedicated compact widgets (currently used for LS224 per-input sensor types)
        for key, widget in self._sensor_type_widgets.items():
            val = widget.currentData()
            options[key] = val if val is not None else widget.currentText()

        return options

    def get_config(self) -> Dict[str, Any]:
        """Get the complete device configuration."""
        return {
            "id": self.id_edit.text(),
            "resource": self.resource_edit.text(),
            "driver": self.driver_combo.currentText(),
            "options": self._get_options()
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
        self._existing_plugin_id = str(self.plugin_data.get("id", "")).strip()
        self._existing_output_ids = {
            str(o.get("id", "")).strip() for o in self.plugin_data.get("outputs", [])
        }

        # Storage for dynamic widgets
        self.input_widgets = []
        self.output_widgets = []
        self.param_widgets = {}

        self._setup_ui()
        self._load_initial_data()

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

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
        button_box.accepted.connect(self.validate_and_accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def _load_initial_data(self):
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
                    widget = FormattedDoubleSpinBox()
                    widget.setRange(-1e9, 1e9)
                    widget.setDecimals(9)
                    if default is not None:
                        widget.setValue(float(default))
                elif ptype == "int":
                    widget = FormattedSpinBox()
                    widget.setRange(-1000000, 1000000)
                    if default is not None:
                        widget.setValue(int(default))
                elif ptype == "bool":
                    widget = QtWidgets.QCheckBox()
                    widget.setStyleSheet("QCheckBox { background: transparent; }")  # Fix dark background
                    if default is not None:
                        widget.setChecked(bool(default))
                elif ptype == "choice":
                    # Dropdown with predefined choices
                    widget = QtWidgets.QComboBox()
                    choices = p.get("choices", [])
                    for choice in sorted(
                        choices,
                        key=lambda item: str(
                            item.get("label", item.get("value"))
                            if isinstance(item, dict)
                            else item
                        ).casefold(),
                    ):
                        if isinstance(choice, dict):
                            # choice = {"value": ..., "label": ...}
                            widget.addItem(str(choice.get("label", choice.get("value"))), choice.get("value"))
                        else:
                            # Simple value
                            widget.addItem(str(choice), choice)
                    # Set default selection
                    if default is not None:
                        idx = widget.findData(default)
                        if idx >= 0:
                            widget.setCurrentIndex(idx)
                else:
                    widget = QtWidgets.QLineEdit()
                    if default is not None:
                        widget.setText(str(default))

                layout.addRow(label + ":", widget)
                self.param_widgets[name] = widget
            self.dynamic_layout.addWidget(group)

        self.dynamic_layout.addStretch()
        self.dynamic_container.updateGeometry()

    def validate_and_accept(self):
        outputs = [w.text().strip() for w in self.output_widgets]
        if any(not out_id for out_id in outputs):
            QtWidgets.QMessageBox.warning(
                self,
                "Validation Error",
                "Output signal IDs cannot be empty.",
            )
            return

        if len(set(outputs)) != len(outputs):
            QtWidgets.QMessageBox.warning(
                self,
                "Validation Error",
                "Output signal IDs must be unique within the plugin.",
            )
            return

        reserved_ids = {
            str(sig_id).strip()
            for sig_id in self.available_signals
            if str(sig_id).strip()
        }
        reserved_ids -= self._existing_output_ids
        collisions = [out_id for out_id in outputs if out_id in reserved_ids]
        if collisions:
            conflict = ", ".join(sorted(set(collisions)))
            QtWidgets.QMessageBox.warning(
                self,
                "Validation Error",
                f"Output signal ID(s) already in use: {conflict}",
            )
            return

        self.accept()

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
                elif isinstance(widget, QtWidgets.QComboBox):
                    # Choice type - find by data value
                    idx = widget.findData(val)
                    if idx >= 0:
                        widget.setCurrentIndex(idx)
                elif isinstance(widget, QtWidgets.QLineEdit):
                    widget.setText(str(val))

    def get_config(self):
        inputs = [w.currentText() for w in self.input_widgets]
        outputs = [{"id": w.text().strip(), "kind": "time_series"} for w in self.output_widgets]

        params = {}
        for name, widget in self.param_widgets.items():
            if isinstance(widget, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
                params[name] = widget.value()
            elif isinstance(widget, QtWidgets.QCheckBox):
                params[name] = widget.isChecked()
            elif isinstance(widget, QtWidgets.QComboBox):
                # Choice type - get the data value (not display text)
                params[name] = widget.currentData()
            elif isinstance(widget, QtWidgets.QLineEdit):
                params[name] = widget.text()

        return {
            "type": self.type_combo.currentText(),
            "inputs": inputs,
            "outputs": outputs,
            "params": params
        }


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
        self.queue_size_spin.setRange(1, 10)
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
        import platform
        import subprocess
        from pathlib import Path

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


class DebugUiConfigWidget(QtWidgets.QWidget):
    config_changed = QtCore.pyqtSignal()

    def __init__(self, config: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.config = config
        self._setup_ui()

    def _setup_ui(self):
        layout = QtWidgets.QFormLayout(self)

        self.enabled_cb = QtWidgets.QCheckBox("Enable Debug Monitor Window")
        self.enabled_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.enabled_cb.setChecked(self.config.get("debug_monitor", False))
        self.enabled_cb.toggled.connect(self._on_value_changed)
        layout.addRow("", self.enabled_cb)

        self.refresh_hz_spin = FormattedDoubleSpinBox()
        self.refresh_hz_spin.setRange(0.1, 30.0)
        self.refresh_hz_spin.setValue(float(self.config.get("debug_monitor_refresh_hz", 2.0)))
        self.refresh_hz_spin.setSuffix(" Hz")
        self.refresh_hz_spin.setToolTip("Refresh rate for debug monitor metrics.")
        self.refresh_hz_spin.valueChanged.connect(self._on_value_changed)
        layout.addRow("Refresh Rate:", self.refresh_hz_spin)

        self.lag_warn_spin = FormattedDoubleSpinBox()
        self.lag_warn_spin.setRange(0.1, 120.0)
        self.lag_warn_spin.setValue(float(self.config.get("debug_lag_warn_s", 1.0)))
        self.lag_warn_spin.setSuffix(" s")
        self.lag_warn_spin.setToolTip("Warn when UI lag exceeds this threshold.")
        self.lag_warn_spin.valueChanged.connect(self._on_value_changed)
        layout.addRow("Lag Warn:", self.lag_warn_spin)

        self.lag_critical_spin = FormattedDoubleSpinBox()
        self.lag_critical_spin.setRange(0.1, 120.0)
        self.lag_critical_spin.setValue(float(self.config.get("debug_lag_critical_s", 3.0)))
        self.lag_critical_spin.setSuffix(" s")
        self.lag_critical_spin.setToolTip("Critical when UI lag exceeds this threshold.")
        self.lag_critical_spin.valueChanged.connect(self._on_value_changed)
        layout.addRow("Lag Critical:", self.lag_critical_spin)

        self.queue_warn_spin = FormattedDoubleSpinBox()
        self.queue_warn_spin.setRange(1.0, 100.0)
        self.queue_warn_spin.setValue(float(self.config.get("debug_queue_warn_percent", 80.0)))
        self.queue_warn_spin.setSuffix(" %")
        self.queue_warn_spin.setToolTip("Warn when UI queue utilization exceeds this percentage.")
        self.queue_warn_spin.valueChanged.connect(self._on_value_changed)
        layout.addRow("Queue Warn:", self.queue_warn_spin)

        self.dropped_warn_spin = FormattedSpinBox()
        self.dropped_warn_spin.setRange(0, 1000000)
        self.dropped_warn_spin.setValue(int(self.config.get("debug_dropped_warn", 1)))
        self.dropped_warn_spin.setToolTip("Warn when dropped updates total reaches this count.")
        self.dropped_warn_spin.valueChanged.connect(self._on_value_changed)
        layout.addRow("Dropped Warn:", self.dropped_warn_spin)

        self.stale_warn_spin = FormattedDoubleSpinBox()
        self.stale_warn_spin.setRange(0.5, 300.0)
        self.stale_warn_spin.setValue(float(self.config.get("debug_stale_warn_s", 3.0)))
        self.stale_warn_spin.setSuffix(" s")
        self.stale_warn_spin.setToolTip("Critical when debug data is stale for longer than this.")
        self.stale_warn_spin.valueChanged.connect(self._on_value_changed)
        layout.addRow("Stale Warn:", self.stale_warn_spin)

        self.metrics_csv_cb = QtWidgets.QCheckBox("Write Debug Metrics CSV")
        self.metrics_csv_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.metrics_csv_cb.setChecked(bool(self.config.get("debug_metrics_csv", True)))
        self.metrics_csv_cb.setToolTip("Store debug monitor metrics to CSV alongside run data.")
        self.metrics_csv_cb.toggled.connect(self._on_value_changed)
        layout.addRow("", self.metrics_csv_cb)

        self.metrics_filename_edit = QtWidgets.QLineEdit()
        self.metrics_filename_edit.setText(str(self.config.get("debug_metrics_filename", "ui_debug_metrics.csv")))
        self.metrics_filename_edit.setToolTip("Filename used for debug metrics CSV output.")
        self.metrics_filename_edit.textChanged.connect(self._on_value_changed)
        layout.addRow("Metrics CSV File:", self.metrics_filename_edit)

        self.metrics_directory_edit = QtWidgets.QLineEdit()
        self.metrics_directory_edit.setText(str(self.config.get("debug_metrics_directory", "") or ""))
        self.metrics_directory_edit.setPlaceholderText("Leave empty to use CSV output directory")
        self.metrics_directory_edit.setToolTip("Optional debug metrics directory. Leave empty to use csv_sink.directory.")
        self.metrics_directory_edit.textChanged.connect(self._on_value_changed)
        layout.addRow("Metrics CSV Dir:", self.metrics_directory_edit)

        help_label = create_help_label(
            "Controls the optional runtime debug monitor window. "
            "Use this to track UI lag, queue pressure, dropped updates, and process health during long runs. "
            "You can also persist these metrics to CSV for post-run analysis."
        )
        layout.addRow(help_label)

    def _on_value_changed(self, *args):
        # Keep thresholds internally consistent.
        if self.lag_critical_spin.value() < self.lag_warn_spin.value():
            self.lag_critical_spin.blockSignals(True)
            self.lag_critical_spin.setValue(self.lag_warn_spin.value())
            self.lag_critical_spin.blockSignals(False)
        self.config_changed.emit()

    def get_config(self) -> Dict[str, Any]:
        return {
            "debug_monitor": self.enabled_cb.isChecked(),
            "debug_monitor_refresh_hz": self.refresh_hz_spin.value(),
            "debug_lag_warn_s": self.lag_warn_spin.value(),
            "debug_lag_critical_s": self.lag_critical_spin.value(),
            "debug_queue_warn_percent": self.queue_warn_spin.value(),
            "debug_dropped_warn": self.dropped_warn_spin.value(),
            "debug_stale_warn_s": self.stale_warn_spin.value(),
            "debug_metrics_csv": self.metrics_csv_cb.isChecked(),
            "debug_metrics_filename": self.metrics_filename_edit.text().strip() or "ui_debug_metrics.csv",
            "debug_metrics_directory": self.metrics_directory_edit.text().strip() or None,
        }

    def set_config(self, config: Dict[str, Any]):
        self.config = config
        self.enabled_cb.setChecked(config.get("debug_monitor", False))
        self.refresh_hz_spin.setValue(float(config.get("debug_monitor_refresh_hz", 2.0)))
        self.lag_warn_spin.setValue(float(config.get("debug_lag_warn_s", 1.0)))
        self.lag_critical_spin.setValue(float(config.get("debug_lag_critical_s", 3.0)))
        self.queue_warn_spin.setValue(float(config.get("debug_queue_warn_percent", 80.0)))
        self.dropped_warn_spin.setValue(int(config.get("debug_dropped_warn", 1)))
        self.stale_warn_spin.setValue(float(config.get("debug_stale_warn_s", 3.0)))
        self.metrics_csv_cb.setChecked(bool(config.get("debug_metrics_csv", True)))
        self.metrics_filename_edit.setText(str(config.get("debug_metrics_filename", "ui_debug_metrics.csv")))
        self.metrics_directory_edit.setText(str(config.get("debug_metrics_directory", "") or ""))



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
        self._runtime_locked = False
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
        self.device_table.setColumnCount(4)
        self.device_table.setHorizontalHeaderLabels(["ID", "Resource", "Driver", "Web IO"])
        self.device_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.device_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)  # Disable in-place editing
        self.device_table.doubleClicked.connect(self._edit_device)
        configure_table_modern(self.device_table)
        # Set resize modes per column for better UX
        self.device_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)  # ID
        self.device_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)  # Resource
        self.device_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)  # Driver
        self.device_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.Fixed)  # Web IO - fixed width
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
        self.signal_table.setHorizontalHeaderLabels(["ID", "Device", "Driver", "Channel", "Mode/Readout", "Range", "NPLC", "Rate (Hz)"])
        self.signal_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.signal_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)  # Disable in-place editing
        self.signal_table.doubleClicked.connect(self._edit_signal)
        configure_table_modern(self.signal_table)
        self.signal_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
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

        self.plugin_table = QtWidgets.QTableWidget()
        self.plugin_table.setColumnCount(3)
        self.plugin_table.setHorizontalHeaderLabels(["Type", "Inputs", "Outputs"])
        self.plugin_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.plugin_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)  # Disable in-place editing
        self.plugin_table.doubleClicked.connect(self._edit_plugin)
        configure_table_modern(self.plugin_table)
        self.plugin_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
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
        self.plot_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.plot_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)  # Disable in-place editing
        self.plot_table.doubleClicked.connect(self._edit_plot)
        configure_table_modern(self.plot_table)
        self.plot_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.plot_table.horizontalHeader().setStretchLastSection(True)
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
        self.refresh_hz_spin.setToolTip("UI update rate. Lower = less CPU (10 Hz recommended for long runs)")
        self.refresh_hz_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Refresh Rate:", self.refresh_hz_spin)

        # Max Points (Storage Buffer)
        self.max_points_spin = FormattedSpinBox()
        self.max_points_spin.setRange(1000, 500000)
        self.max_points_spin.setValue(10000)
        self.max_points_spin.setSingleStep(1000)
        self.max_points_spin.setToolTip("Maximum points stored in memory per signal\n"
                                        "1000-10000: Short runs (<3h @ 1Hz)\n"
                                        "10000-100000: Long runs (3-24h @ 1Hz)\n"
                                        "100000-500000: Very long runs (24-72h @ 1Hz)")
        self.max_points_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Max Points (Storage):", self.max_points_spin)

        # Display Points (Rendering)
        self.display_points_spin = FormattedSpinBox()
        self.display_points_spin.setRange(100, 10000)
        self.display_points_spin.setValue(2000)
        self.display_points_spin.setSingleStep(100)
        self.display_points_spin.setToolTip("Points actually rendered in UI\n"
                                            "CRITICAL: Keep at 2000 or less for smooth performance\n"
                                            "Data is automatically decimated from storage buffer")
        self.display_points_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Display Points (Render):", self.display_points_spin)

        # Ingest Decimation
        self.ingest_nth_spin = QtWidgets.QSpinBox()
        self.ingest_nth_spin.setRange(1, 100)
        self.ingest_nth_spin.setValue(1)
        self.ingest_nth_spin.setToolTip("Subsample data on ingestion (every Nth point)\n"
                                        "1 = Keep all points (default)\n"
                                        "5-10 = Good for very fast sampling or very long runs\n"
                                        "Reduces memory usage")
        self.ingest_nth_spin.valueChanged.connect(lambda: self.config_changed.emit())
        ui_settings_layout.addRow("Ingest Every Nth:", self.ingest_nth_spin)

        # Queue Size
        self.queue_size_spin = QtWidgets.QSpinBox()
        self.queue_size_spin.setRange(1, 10)
        self.queue_size_spin.setValue(2)
        self.queue_size_spin.setToolTip("IPC queue size (CRITICAL for stability)\n"
                                        "2 = Recommended (mailbox pattern)\n"
                                        "Higher values can cause freezes on long runs")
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
        self.decimation_combo.setToolTip("Decimation algorithm for display:\n"
                                         "MinMax: Preserves envelope (best for noisy signals)\n"
                                         "LTTB: Best visual fidelity for smooth data\n"
                                         "Average: Smooths trends\n"
                                         "Nth: Simple, fast\n"
                                         "Raw: No decimation (only for slow signals)")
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
        self.btn_preset_long.setToolTip("24 hours @ 1Hz: window=86400s, max=100k, display=2k")
        self.btn_preset_long.clicked.connect(lambda: self._apply_ui_preset("long"))
        preset_layout.addWidget(self.btn_preset_long)

        self.btn_preset_verylong = QtWidgets.QPushButton("Very Long (72h)")
        self.btn_preset_verylong.setToolTip("72 hours @ 1Hz: window=259200s, max=300k, display=2k, ingest_nth=3")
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
        self.groups_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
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
            self.debug_ui_widget,
        ]
        for control in global_controls:
            control.setEnabled(editable)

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

        safe_type = re.sub(r"[^a-zA-Z0-9]+", "_", self._normalize_id(plugin_type).lower()).strip("_")
        base = f"plugin_{safe_type or 'item'}"
        candidate = base
        suffix = 2
        while candidate in existing_ids:
            candidate = f"{base}_{suffix}"
            suffix += 1
        return candidate

    def _is_signal_id_available(self, signal_id: str, *, ignore_signal_index: int | None = None) -> bool:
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

    def _rewrite_signal_references(self, rename_map: Dict[str, Optional[str]]) -> ReferenceRewriteStats:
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
            [self._normalize_id(sig_id) for sig_id in normalized.get("inputs", []) if self._normalize_id(sig_id)]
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
        self.devices = devices
        self._refresh_device_table()

    def _add_device(self):
        if not self._ensure_editable():
            return
        dlg = DeviceConfigDialog(self)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            device_cfg = dlg.get_config()
            device_cfg["id"] = self._normalize_id(device_cfg.get("id", ""))
            device_cfg["resource"] = self._normalize_id(device_cfg.get("resource", ""))
            if any(self._normalize_id(dev.get("id", "")) == device_cfg["id"] for dev in self.devices):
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
        if row < 0: return

        dev = self.devices[row]
        old_device_id = self._normalize_id(dev.get("id", ""))
        dlg = DeviceConfigDialog(self, dev)
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            updated = dlg.get_config()
            updated["id"] = self._normalize_id(updated.get("id", ""))
            updated["resource"] = self._normalize_id(updated.get("resource", ""))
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
                btn.setStyleSheet("QPushButton { padding: 4px 8px; min-height: 0px; }")  # Reduce padding significantly

                container_layout.addWidget(btn)
                self.device_table.setCellWidget(i, 3, container)
            else:
                self.device_table.setItem(i, 3, QtWidgets.QTableWidgetItem(""))

    def _test_all_devices(self):
        if not self._ensure_editable():
            return
        if not self.devices:
            QtWidgets.QMessageBox.information(self, "Info", "No devices configured.")
            return

        results = []
        suggestions = []  # Track devices with wrong driver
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
                    results.append(f"{dev_id}: FAILED - Missing resource or driver")
                    continue

                try:
                    # Create session for testing
                    session = VisaSession(resource, rm, timeout_ms=2000)

                    # Get IDN
                    try:
                        idn = session.query("*IDN?").strip()
                    except Exception as e:
                        session.close()
                        results.append(f"{dev_id}: FAILED - Cannot query *IDN?")
                        results.append(f"  Error: {e}")
                        continue

                    # Check if configured driver is correct
                    configured_cls = get_driver_class(driver_name)
                    if not configured_cls:
                        session.close()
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
                        session.close()
                        results.append(f"{dev_id}: OK")
                        results.append(f"  IDN: {idn}")
                    else:
                        # Driver doesn't match - try to discover correct one
                        correct_cls = discover_driver_cls(session, driver_hint=None)
                        session.close()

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

                progress.setValue(i + 1)
        finally:
            progress.close()
            rm.close()

        # Build message text
        result_text = "\n".join(results)

        # If there are suggestions, offer to fix them
        if suggestions:
            result_text += "\n\n" + "="*50 + "\n"
            result_text += f"Found {len(suggestions)} device(s) with incorrect driver.\n"
            result_text += "Would you like to automatically update these drivers?\n"
            result_text += "="*50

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
                    self,
                    "Drivers Updated",
                    f"Updated {len(suggestions)} driver(s) successfully."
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

            read = sig.get("read", {})
            opts = read.get("options", {})

            # Column 4: Mode/Readout - show mode for DMM, readout for LakeShore, etc.
            mode_or_readout = ""
            if "mode" in opts:
                mode_or_readout = str(opts.get("mode", ""))
            elif "readout" in opts:
                mode_or_readout = str(opts.get("readout", ""))
            self.signal_table.setItem(i, 4, QtWidgets.QTableWidgetItem(mode_or_readout))

            # Column 5: Range (only for devices that support it)
            range_val = opts.get("range")
            if range_val is not None and range_val != "":
                range_text = format_number_with_spaces(range_val)
            else:
                range_text = ""
            self.signal_table.setItem(i, 5, QtWidgets.QTableWidgetItem(range_text))

            # Column 6: NPLC (only for devices that support it)
            nplc = opts.get("nplc")
            if nplc is not None and nplc != "":
                nplc_text = format_number_with_spaces(nplc)
            else:
                nplc_text = ""
            self.signal_table.setItem(i, 6, QtWidgets.QTableWidgetItem(nplc_text))

            # Column 7: Rate
            rate = read.get("rate_hz")
            if rate is not None and rate != "":
                rate_text = format_number_with_spaces(rate)
            else:
                rate_text = ""
            self.signal_table.setItem(i, 7, QtWidgets.QTableWidgetItem(rate_text))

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
        ids = [self._normalize_id(s.get("id", "")) for s in self.signals if self._normalize_id(s.get("id", ""))]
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
        dlg = PluginConfigDialog(self, available_signals=available)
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
        if row < 0: return

        plugin = copy.deepcopy(self.plugins[row])
        available = self._get_all_signal_ids()
        dlg = PluginConfigDialog(self, plugin, available_signals=available)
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
        if row < 0: return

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
            rename_map = {self._normalize_id(o.get("id", "")): None for o in plugin.get("outputs", [])}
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
            rm.close()

        QtWidgets.QMessageBox.information(self, "Test Results", "\n".join(results))

    def _add_signal(self):
        if not self._ensure_editable():
            return
        if not self.devices:
            QtWidgets.QMessageBox.warning(self, "No Devices", "Please add or scan for devices first.")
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
                self, "Error",
                f"Failed to open signal configuration dialog:\n{str(e)}\n\nPlease check the logs for details."
            )

    def _edit_signal(self):
        if not self._ensure_editable():
            return
        row = self.signal_table.currentRow()
        if row < 0: return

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
                self, "Error",
                f"Failed to edit signal configuration:\n{str(e)}\n\nPlease check the logs for details."
            )

    def _cleanup_signal_references(self, signal_id: str):
        """Remove references to a signal from plots and plugins."""
        self._rewrite_signal_references({self._normalize_id(signal_id): None})

    def _remove_signal(self):
        if not self._ensure_editable():
            return
        row = self.signal_table.currentRow()
        if row >= 0:
            sig_id = self.signals[row]['id']
            self.signals.pop(row)
            self._cleanup_signal_references(sig_id)
            self._refresh_signal_table()
            self._refresh_plot_table()
            self._refresh_groups_table()
            self._refresh_plugin_table()
            self.config_changed.emit()

    def _add_all_channels(self):
        if not self._ensure_editable():
            return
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
                        if not self._is_signal_id_available(sig_id):
                            base_sig_id = sig_id
                            suffix = 2
                            while not self._is_signal_id_available(f"{base_sig_id}_{suffix}"):
                                suffix += 1
                            sig_id = f"{base_sig_id}_{suffix}"

                        # Determine default options from capabilities - START EMPTY
                        options = {}
                        defaults = caps.get("defaults", {})
                        modes = caps.get("modes", {})

                        # Only add mode if device supports modes (DMMs)
                        mode_val = None
                        if "mode" in defaults:
                            mode_val = defaults["mode"]
                        elif modes:
                            # Try to find voltage
                            for name, code in modes.items():
                                if "volt" in name.lower() or "volt" in str(code).lower():
                                    mode_val = code
                                    break
                            if not mode_val:
                                mode_val = next(iter(modes.values()))
                        elif "dmm" in driver_name.lower() or "daq" in driver_name.lower():
                            # Fallback for DMM-like instruments
                            mode_val = "VOLT:DC"

                        if mode_val:
                            options["mode"] = mode_val

                        # Only add range/nplc if device supports them (DMMs)
                        if "range" in defaults:
                            options["range"] = defaults["range"]
                        if "nplc" in defaults:
                            options["nplc"] = defaults["nplc"]
                        elif len(caps.get("nplc", [])) > 0:
                            # Device has NPLC capability but no default - use first value
                            options["nplc"] = caps["nplc"][0]

                        # Add readout if device supports it (LakeShore)
                        if "readout" in defaults:
                            options["readout"] = defaults["readout"]
                        elif len(caps.get("readouts", [])) > 0:
                            # Device has readouts but no default - use first value
                            options["readout"] = caps["readouts"][0]

                        new_sig = {
                            "id": sig_id,
                            "device": dev["id"],
                            "channel": str(ch),
                            "unit": "",
                            "read": {
                                "mode": "single",
                                "rate_hz": 1.0,
                                "batch_size": 1,
                                "options": options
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
        if not self._ensure_editable():
            return
        row = self.device_table.currentRow()
        if row >= 0:
            dev_id = self.devices[row]['id']

            # Find signals to remove
            removed_signal_ids = [s['id'] for s in self.signals if s['device'] == dev_id]

            # Remove associated signals
            self.signals = [s for s in self.signals if s['device'] != dev_id]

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
            QtWidgets.QMessageBox.warning(self, "No Signals", "Please add signals or plugins first.")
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
        if row < 0: return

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
        if not self._ensure_editable():
            return
        if not self.plots:
            QtWidgets.QMessageBox.warning(self, "No Plots", "Please configure plots first.")
            return

        dlg = PlotGroupDialog(
            self,
            available_plots=self.plots,
            global_ui_defaults=self._current_global_ui_defaults(),
        )
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plot_groups.append(dlg.get_config())
            self._refresh_groups_table()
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
        )
        if dlg.exec_() == QtWidgets.QDialog.Accepted:
            self.plot_groups[row] = dlg.get_config()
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
            if any(g.get("id") == group_id for g in self.plot_groups):
                continue

            # Find device name
            device = next((d for d in self.devices if d["id"] == device_id), None)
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

            self.plot_groups.append({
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
        if not self._ensure_editable():
            return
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
        if not self._ensure_editable():
            return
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

    def _apply_ui_preset(self, preset_name: str):
        """Apply UI configuration preset for different experiment durations."""
        if not self._ensure_editable():
            return
        presets = {
            "short": {
                "window_seconds": 3600,      # 1 hour
                "max_points": 10000,
                "display_points": 2000,
                "ingest_nth": 1,
                "refresh_hz": 30,
                "queue_size": 2,
                "decimation": "minmax"
            },
            "medium": {
                "window_seconds": 43200,     # 12 hours
                "max_points": 50000,
                "display_points": 2000,
                "ingest_nth": 1,
                "refresh_hz": 20,
                "queue_size": 2,
                "decimation": "lttb"
            },
            "long": {
                "window_seconds": 86400,     # 24 hours
                "max_points": 100000,
                "display_points": 2000,
                "ingest_nth": 1,
                "refresh_hz": 10,
                "queue_size": 2,
                "decimation": "lttb"
            },
            "verylong": {
                "window_seconds": 259200,    # 72 hours
                "max_points": 300000,
                "display_points": 2000,
                "ingest_nth": 3,             # Subsample every 3rd point
                "refresh_hz": 5,
                "queue_size": 2,
                "decimation": "lttb"
            }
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
            "long": "Long run (24h): Optimized for stability",
            "verylong": "Very long run (72h): Maximum stability with subsampling"
        }

        QtWidgets.QMessageBox.information(
            self,
            "Preset Applied",
            f"{messages.get(preset_name)}\n\n"
            f"Window: {preset['window_seconds']}s ({preset['window_seconds']//3600}h)\n"
            f"Storage: {preset['max_points']} points\n"
            f"Display: {preset['display_points']} points\n"
            f"Refresh: {preset['refresh_hz']} Hz"
        )

    def get_full_config(self) -> Dict[str, Any]:
        # Merge device-level options into signals for drivers like Lakeshore218
        # that expect consistent options in channel_settings
        processed_signals = []
        for sig in self.signals:
            sig_copy = copy.deepcopy(sig)
            device_id = sig_copy.get("device")
            if device_id:
                # Find device config
                dev = next((d for d in self.devices if d["id"] == device_id), None)
                if dev and "options" in dev:
                    # Merge device options into signal read options
                    # Signal options take precedence if key collision (though ideally shouldn't happen)
                    read_opts = sig_copy.setdefault("read", {}).setdefault("options", {})
                    for k, v in dev["options"].items():
                        if k not in read_opts:
                            read_opts[k] = v
            processed_signals.append(sig_copy)

        debug_ui_cfg = self.debug_ui_widget.get_config()
        return {
            "devices": self.devices,
            "signals": processed_signals,
            "csv_sink": self.csv_widget.get_config(),
            "ui": {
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
                "groups": self.plot_groups
            },
            "plugins": {
                "search_path": [],
                "global_plugins": self.plugins
            },
        }

    def load_config(self, config: Dict[str, Any]):
        if self._runtime_locked:
            QtWidgets.QMessageBox.warning(
                self,
                "Acquisition Running",
                "Cannot load configuration while acquisition is active.",
            )
            return
        self.devices = config.get("devices", [])
        self.signals = config.get("signals", [])
        ui_config = config.get("ui", {})
        self.plots = ui_config.get("plots", [])
        self.plot_groups = ui_config.get("groups", [])

        self.refresh_hz_spin.setValue(ui_config.get("refresh_hz", 30))
        self.window_seconds_spin.setValue(ui_config.get("window_seconds", 60))
        self.max_points_spin.setValue(ui_config.get("max_points", 10000))
        self.display_points_spin.setValue(ui_config.get("display_points", 2000))
        self.ingest_nth_spin.setValue(ui_config.get("ingest_nth", 1))
        self.queue_size_spin.setValue(ui_config.get("queue_size", 2))
        self.debug_ui_widget.set_config(ui_config)

        # Load decimation
        decimation = ui_config.get("decimation", "minmax")
        idx = self.decimation_combo.findData(decimation)
        if idx >= 0:
            self.decimation_combo.setCurrentIndex(idx)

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
