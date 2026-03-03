"""
Dynamic form generation for driver configuration.

This module provides utilities to generate PyQt5 form widgets dynamically
based on driver schema definitions (DriverParameter, DeviceGlobalConfigDefinition,
DeviceSignalConfigDefinition).

The key classes are:
- DynamicFormBuilder: Creates form widgets from DriverParameter definitions
- DynamicFormWidget: A container widget that manages dynamic forms with dependencies
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from PyQt5 import QtCore, QtWidgets
from src.drivers.schema import (
    DeviceGlobalConfigDefinition,
    DeviceSignalConfigDefinition,
    DriverParameter,
)

logger = logging.getLogger(__name__)


def format_number_with_spaces(value: Any) -> str:
    """Format a number with space separation for thousands."""
    if isinstance(value, str):
        if not value.replace(".", "").replace("-", "").isdigit():
            return value
        try:
            value = float(value)
        except ValueError:
            return value

    if isinstance(value, (int, float)):
        s = f"{value:.10f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
        if "." in s:
            parts = s.split(".")
            int_part = parts[0]
            dec_part = parts[1]
            int_fmt = f"{int(int_part):,}".replace(",", " ")
            dec_fmt = ""
            for i in range(0, len(dec_part), 3):
                chunk = dec_part[i:i+3]
                dec_fmt += chunk + " "
            dec_fmt = dec_fmt.strip()
            return f"{int_fmt}.{dec_fmt}"
        else:
            return f"{int(value):,}".replace(",", " ")
    return str(value)


class FormattedDoubleSpinBox(QtWidgets.QDoubleSpinBox):
    """DoubleSpinBox with space-separated thousands."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setGroupSeparatorShown(True)

    def textFromValue(self, value):
        return format_number_with_spaces(value)

    def valueFromText(self, text):
        clean = text.replace(" ", "").replace(",", "")
        try:
            return float(clean)
        except ValueError:
            return 0.0


class FormattedSpinBox(QtWidgets.QSpinBox):
    """SpinBox with space-separated thousands."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setGroupSeparatorShown(True)

    def textFromValue(self, value):
        return format_number_with_spaces(value)

    def valueFromText(self, text):
        clean = text.replace(" ", "").replace(",", "")
        try:
            return int(clean)
        except ValueError:
            return 0


class DynamicFormWidget(QtWidgets.QWidget):
    """
    A dynamic form widget that generates UI controls from DriverParameter definitions.

    Features:
    - Automatic widget creation based on parameter type
    - Dependency handling (options that depend on other parameter values)
    - Visibility rules (show/hide parameters based on conditions)
    - Value change signals for live updates

    Signals:
        valueChanged: Emitted when any parameter value changes
    """

    valueChanged = QtCore.pyqtSignal(str, object)  # parameter_name, new_value

    def __init__(self, parent=None):
        super().__init__(parent)
        self._parameters: List[DriverParameter] = []
        self._widgets: Dict[str, Dict[str, Any]] = {}  # name -> {"widget": w, "label": l, "param": p}
        self._layout: QtWidgets.QFormLayout = QtWidgets.QFormLayout(self)
        self._layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        self._layout.setLabelAlignment(QtCore.Qt.AlignRight)
        self._layout.setSpacing(8)

    def set_parameters(self, parameters: List[DriverParameter], initial_values: Dict[str, Any] = None):
        """
        Build the form from parameter definitions.

        Args:
            parameters: List of DriverParameter definitions
            initial_values: Optional dict of initial values to populate
        """
        self._clear()
        self._parameters = parameters
        initial_values = initial_values or {}

        for param in parameters:
            widget, label_widget = self._create_widget_for_param(param)
            if widget is None:
                continue

            self._widgets[param.name] = {
                "widget": widget,
                "label": label_widget,
                "param": param,
            }

            # Add to layout
            self._layout.addRow(label_widget, widget)

            # Set initial value
            if param.name in initial_values:
                self._set_widget_value(param.name, initial_values[param.name])
            elif param.default is not None:
                self._set_widget_value(param.name, param.default)

        # Connect dependencies after all widgets are created
        self._connect_dependencies()

        # Initial visibility update
        self._update_all_visibility()

        # Initial dependent options update
        self._update_all_dependent_options()

    def _clear(self):
        """Remove all widgets from the form."""
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self._widgets = {}
        self._parameters = []

    def _create_widget_for_param(self, param: DriverParameter) -> Tuple[Optional[QtWidgets.QWidget], Optional[QtWidgets.QLabel]]:
        """Create the appropriate widget for a parameter type."""
        label = QtWidgets.QLabel(f"{param.label}:")
        if param.description:
            label.setToolTip(param.description)

        widget = None

        if param.type == "select":
            widget = QtWidgets.QComboBox()
            if param.description:
                widget.setToolTip(param.description)

            # Populate options (may be updated later if dependent)
            if param.options:
                for opt in sorted(param.options, key=lambda item: str(item.label).casefold()):
                    widget.addItem(opt.label, opt.value)

            # Allow custom input if specified
            if param.allow_custom:
                widget.setEditable(True)

            # Connect change signal
            widget.currentIndexChanged.connect(
                lambda idx, name=param.name: self._on_value_changed(name)
            )

        elif param.type == "float":
            widget = FormattedDoubleSpinBox()
            if param.description:
                widget.setToolTip(param.description)
            widget.setDecimals(6)
            widget.setRange(
                param.min if param.min is not None else -1e9,
                param.max if param.max is not None else 1e9
            )
            if param.step:
                widget.setSingleStep(param.step)
            if param.unit:
                widget.setSuffix(f" {param.unit}")

            widget.valueChanged.connect(
                lambda val, name=param.name: self._on_value_changed(name)
            )

        elif param.type == "int":
            widget = FormattedSpinBox()
            if param.description:
                widget.setToolTip(param.description)
            widget.setRange(
                int(param.min) if param.min is not None else -999999,
                int(param.max) if param.max is not None else 999999
            )
            if param.step:
                widget.setSingleStep(int(param.step))
            if param.unit:
                widget.setSuffix(f" {param.unit}")

            widget.valueChanged.connect(
                lambda val, name=param.name: self._on_value_changed(name)
            )

        elif param.type == "bool":
            widget = QtWidgets.QCheckBox()
            if param.description:
                widget.setToolTip(param.description)
            widget.setStyleSheet("QCheckBox { background: transparent; }")

            widget.toggled.connect(
                lambda checked, name=param.name: self._on_value_changed(name)
            )

        elif param.type == "text":
            widget = QtWidgets.QLineEdit()
            if param.description:
                widget.setToolTip(param.description)

            widget.textChanged.connect(
                lambda text, name=param.name: self._on_value_changed(name)
            )

        return widget, label

    def _connect_dependencies(self):
        """Set up connections between dependent parameters."""
        for param in self._parameters:
            if param.dependency and param.dependency in self._widgets:
                parent_entry = self._widgets[param.dependency]
                parent_widget = parent_entry["widget"]

                # When parent changes, update this param's options
                if isinstance(parent_widget, QtWidgets.QComboBox):
                    parent_widget.currentIndexChanged.connect(
                        lambda idx, child_name=param.name: self._update_dependent_options(child_name)
                    )
                elif isinstance(parent_widget, QtWidgets.QCheckBox):
                    parent_widget.toggled.connect(
                        lambda checked, child_name=param.name: self._update_dependent_options(child_name)
                    )

    def _update_dependent_options(self, param_name: str):
        """Update options for a parameter that depends on another."""
        if param_name not in self._widgets:
            return

        entry = self._widgets[param_name]
        param = entry["param"]
        widget = entry["widget"]

        if not param.dependency or not param.options_map:
            return

        if not isinstance(widget, QtWidgets.QComboBox):
            return

        # Get parent value
        parent_value = self.get_value(param.dependency)

        # Get new options
        new_options = param.get_available_options(parent_value)

        # Save current value if possible
        current_value = self.get_value(param_name)

        # Update combo
        widget.blockSignals(True)
        widget.clear()
        for opt in sorted(new_options, key=lambda item: str(item.label).casefold()):
            widget.addItem(opt.label, opt.value)

        # Try to restore previous value
        restored = False
        for i in range(widget.count()):
            if widget.itemData(i) == current_value:
                widget.setCurrentIndex(i)
                restored = True
                break

        # If not restored, use default or first option
        if not restored:
            if param.default is not None:
                for i in range(widget.count()):
                    if widget.itemData(i) == param.default:
                        widget.setCurrentIndex(i)
                        break

        widget.blockSignals(False)

    def _update_all_dependent_options(self):
        """Update options for all dependent parameters."""
        for param in self._parameters:
            if param.dependency:
                self._update_dependent_options(param.name)

    def _on_value_changed(self, param_name: str):
        """Handle value change for a parameter."""
        value = self.get_value(param_name)
        self.valueChanged.emit(param_name, value)

        # Update visibility for all params that might depend on this one
        self._update_all_visibility()

    def _update_all_visibility(self):
        """Update visibility for all parameters based on current values."""
        current_values = self.get_values()

        for _param_name, entry in self._widgets.items():
            param = entry["param"]
            widget = entry["widget"]
            label = entry["label"]

            visible = param.check_visibility(current_values)
            widget.setVisible(visible)
            label.setVisible(visible)

    def get_value(self, param_name: str) -> Any:
        """Get the current value of a parameter."""
        if param_name not in self._widgets:
            return None

        entry = self._widgets[param_name]
        widget = entry["widget"]

        if isinstance(widget, QtWidgets.QComboBox):
            # Return data if available, otherwise text
            data = widget.currentData()
            if data is not None:
                return data
            return widget.currentText()
        elif isinstance(widget, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
            return widget.value()
        elif isinstance(widget, QtWidgets.QCheckBox):
            return widget.isChecked()
        elif isinstance(widget, QtWidgets.QLineEdit):
            return widget.text()

        return None

    def get_values(self) -> Dict[str, Any]:
        """Get all current parameter values."""
        values = {}
        for param_name in self._widgets:
            val = self.get_value(param_name)
            if val is not None:
                values[param_name] = val
        return values

    def _set_widget_value(self, param_name: str, value: Any):
        """Set the value of a widget."""
        if param_name not in self._widgets:
            return

        entry = self._widgets[param_name]
        widget = entry["widget"]

        widget.blockSignals(True)

        if isinstance(widget, QtWidgets.QComboBox):
            # Try to find by data first
            idx = -1
            for i in range(widget.count()):
                if widget.itemData(i) == value:
                    idx = i
                    break

            if idx < 0:
                # Try by text
                idx = widget.findText(str(value))

            if idx >= 0:
                widget.setCurrentIndex(idx)
            elif widget.isEditable():
                widget.setEditText(str(value))

        elif isinstance(widget, QtWidgets.QSpinBox):
            widget.setValue(int(value))
        elif isinstance(widget, QtWidgets.QDoubleSpinBox):
            widget.setValue(float(value))
        elif isinstance(widget, QtWidgets.QCheckBox):
            widget.setChecked(bool(value))
        elif isinstance(widget, QtWidgets.QLineEdit):
            widget.setText(str(value))

        widget.blockSignals(False)

    def set_values(self, values: Dict[str, Any]):
        """Set multiple parameter values."""
        for name, value in values.items():
            self._set_widget_value(name, value)

        # Update visibility and dependencies after setting values
        self._update_all_visibility()
        self._update_all_dependent_options()

    def has_parameter(self, name: str) -> bool:
        """Check if a parameter exists in this form."""
        return name in self._widgets

    def get_visible_values(self) -> Dict[str, Any]:
        """Get values only for currently visible parameters."""
        current_values = self.get_values()
        visible_values = {}

        for param_name, entry in self._widgets.items():
            param = entry["param"]
            if param.check_visibility(current_values):
                val = self.get_value(param_name)
                if val is not None:
                    visible_values[param_name] = val

        return visible_values


def build_form_from_global_config(
    definition: DeviceGlobalConfigDefinition,
    initial_values: Dict[str, Any] = None
) -> DynamicFormWidget:
    """
    Build a DynamicFormWidget from a DeviceGlobalConfigDefinition.

    Args:
        definition: The global config definition from the driver
        initial_values: Optional initial values to populate

    Returns:
        A DynamicFormWidget ready to be added to a layout
    """
    form = DynamicFormWidget()
    form.set_parameters(definition.parameters, initial_values)
    return form


def build_form_from_signal_config(
    definition: DeviceSignalConfigDefinition,
    initial_values: Dict[str, Any] = None
) -> DynamicFormWidget:
    """
    Build a DynamicFormWidget from a DeviceSignalConfigDefinition.

    Args:
        definition: The signal config definition from the driver
        initial_values: Optional initial values to populate

    Returns:
        A DynamicFormWidget ready to be added to a layout
    """
    form = DynamicFormWidget()
    form.set_parameters(definition.parameters, initial_values)
    return form

