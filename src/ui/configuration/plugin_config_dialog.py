"""UI dialog for LabDAQ configuration."""

from __future__ import annotations

import logging
from typing import Any, Iterable

from PyQt5 import QtCore, QtWidgets

from src.plugins.registry import get_plugin_class, list_registered_plugins
from src.ui.common_controls import (
    FormattedDoubleSpinBox,
    FormattedSpinBox,
)

logger = logging.getLogger(__name__)


class PluginConfigDialog(QtWidgets.QDialog):
    def __init__(
        self,
        parent=None,
        plugin_data=None,
        available_signals=None,
        search_paths: Iterable[str] | None = None,
    ):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.setWindowTitle("Plugin Configuration")
        self.resize(500, 600)
        self.plugin_data = plugin_data or {}
        self.available_signals = available_signals or []
        self.search_paths = list(search_paths or [])
        self._existing_plugin_id = str(self.plugin_data.get("id", "")).strip()
        self._existing_output_ids = {
            str(o.get("id", "")).strip() for o in self.plugin_data.get("outputs", [])
        }

        # Storage for dynamic widgets
        self.input_widgets = []
        self.output_widgets = []
        self.param_widgets = {}
        self._input_specs: list[dict[str, Any]] = []
        self._output_specs: list[dict[str, Any]] = []

        self._setup_ui()
        self._load_initial_data()

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        # Plugin Type Selection
        type_layout = QtWidgets.QHBoxLayout()
        type_layout.addWidget(QtWidgets.QLabel("Plugin Type:"))
        self.type_combo = QtWidgets.QComboBox()
        self.type_combo.addItems(sorted(list_registered_plugins(self.search_paths)))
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
            if self.type_combo.findText(self.plugin_data["type"]) < 0:
                self.type_combo.addItem(self.plugin_data["type"])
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
        self._input_specs = []
        self._output_specs = []

        plugin_type = self.type_combo.currentText()
        if not plugin_type:
            return

        cls = get_plugin_class(plugin_type, self.search_paths)
        if not cls:
            self.desc_label.setText("Plugin script not found in the configured plugin folders.")
            return

        schema = cls.describe()
        self.desc_label.setText(schema.get("description", ""))

        # --- Inputs Section ---
        inputs = list(schema.get("inputs", []))
        self._input_specs = inputs
        if inputs:
            group = QtWidgets.QGroupBox("Inputs")
            layout = QtWidgets.QFormLayout(group)
            for i, inp in enumerate(inputs):
                label = inp.get("label", f"Input {i + 1}")
                combo = QtWidgets.QComboBox()
                if inp.get("optional"):
                    combo.addItem("")
                combo.addItems(sorted(self.available_signals))
                layout.addRow(label + ":", combo)
                self.input_widgets.append(combo)
            self.dynamic_layout.addWidget(group)

        # --- Outputs Section ---
        outputs = list(schema.get("outputs", []))
        self._output_specs = outputs
        if outputs:
            group = QtWidgets.QGroupBox("Outputs")
            layout = QtWidgets.QFormLayout(group)
            for i, out in enumerate(outputs):
                label = out.get("label", f"Output {i + 1}")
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
                    widget.setStyleSheet(
                        "QCheckBox { background: transparent; }"
                    )  # Fix dark background
                    if default is not None:
                        widget.setChecked(bool(default))
                elif ptype == "choice":
                    # Dropdown with predefined choices
                    widget = QtWidgets.QComboBox()
                    choices = p.get("choices", [])
                    for choice in sorted(
                        choices,
                        key=lambda item: str(
                            item.get("label", item.get("value")) if isinstance(item, dict) else item
                        ).casefold(),
                    ):
                        if isinstance(choice, dict):
                            # choice = {"value": ..., "label": ...}
                            widget.addItem(
                                str(choice.get("label", choice.get("value"))), choice.get("value")
                            )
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
            str(sig_id).strip() for sig_id in self.available_signals if str(sig_id).strip()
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
        inputs = [w.currentText().strip() for w in self.input_widgets if w.currentText().strip()]
        outputs = []
        for widget, output_spec in zip(self.output_widgets, self._output_specs, strict=False):
            outputs.append(
                {
                    "id": widget.text().strip(),
                    "kind": output_spec.get("kind", "time_series"),
                }
            )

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
            "params": params,
        }
