"""UI dialog for configuring devices using declarative driver schemas."""

from __future__ import annotations

import logging
from typing import Any, Dict

from PyQt5 import QtCore, QtWidgets

from src.drivers.registry import get_driver_class, list_registered_drivers

logger = logging.getLogger(__name__)


class DeviceConfigDialog(QtWidgets.QDialog):
    """Dialog for configuring one device entry."""

    def __init__(self, parent=None, device_data=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.device_data = device_data or {}
        self._dynamic_form = None
        self._pending_resize = False

        self.setWindowTitle("Configure Device")
        self.setMinimumWidth(680)

        self._setup_ui()
        self._load_data()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QFormLayout(self)
        layout.setSizeConstraint(QtWidgets.QLayout.SetMinAndMaxSize)
        layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.setSpacing(10)

        self.id_edit = QtWidgets.QLineEdit()
        self.id_edit.setPlaceholderText("Optional (auto-generated if empty)")
        layout.addRow("Device ID:", self.id_edit)

        self.resource_edit = QtWidgets.QLineEdit()
        self.resource_edit.setPlaceholderText(
            "e.g. TCPIP0::192.168.1.10::INSTR or MOCK_DMM6500::SIM"
        )
        layout.addRow("Resource:", self.resource_edit)

        self.driver_combo = QtWidgets.QComboBox()
        try:
            drivers = sorted(list_registered_drivers())
        except Exception:
            drivers = []
        self.driver_combo.addItems(drivers)
        self.driver_combo.currentTextChanged.connect(self._on_driver_changed)
        layout.addRow("Driver:", self.driver_combo)

        self.options_group = QtWidgets.QGroupBox("Driver Options")
        options_group_layout = QtWidgets.QVBoxLayout(self.options_group)
        options_group_layout.setContentsMargins(6, 8, 6, 6)

        self.options_scroll = QtWidgets.QScrollArea()
        self.options_scroll.setWidgetResizable(True)
        self.options_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.options_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.options_scroll.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding,
            QtWidgets.QSizePolicy.Fixed,
        )
        self.options_scroll.setMinimumHeight(0)
        self.options_scroll.setMaximumHeight(0)

        self.options_content = QtWidgets.QWidget()
        self.options_layout = QtWidgets.QVBoxLayout(self.options_content)
        self.options_layout.setContentsMargins(0, 0, 0, 0)
        self.options_layout.setSpacing(8)

        self.options_scroll.setWidget(self.options_content)
        options_group_layout.addWidget(self.options_scroll)
        self.options_group.setVisible(False)
        layout.addRow(self.options_group)

        btn_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btn_box.accepted.connect(self.validate_and_accept)
        btn_box.rejected.connect(self.reject)
        layout.addRow(btn_box)

        QtCore.QTimer.singleShot(0, self._update_dialog_size)

    def _clear_options_ui(self) -> None:
        if self._dynamic_form is not None:
            self._dynamic_form.deleteLater()
            self._dynamic_form = None

        while self.options_layout.count():
            item = self.options_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _on_driver_changed(self, driver_name: str) -> None:
        self._clear_options_ui()

        cls = get_driver_class(driver_name)
        if cls is None:
            self.options_group.setVisible(False)
            self._schedule_dialog_resize()
            return

        try:
            global_def = cls.get_global_config_definition()
            params = list(global_def.parameters or [])
        except Exception as exc:
            logger.error(
                "Error loading global config definition for %s: %s", driver_name, exc, exc_info=True
            )
            self.options_group.setVisible(False)
            self._schedule_dialog_resize()
            return

        if not params:
            self.options_group.setVisible(False)
            self._schedule_dialog_resize()
            return

        from src.ui.dynamic_form import DynamicFormWidget

        self._dynamic_form = DynamicFormWidget()
        initial_values: Dict[str, Any] = {}
        if str(self.device_data.get("driver", "")).strip().lower() == driver_name.strip().lower():
            initial_values.update(dict(self.device_data.get("options", {}) or {}))

        self._dynamic_form.set_parameters(params, initial_values)
        self._dynamic_form.valueChanged.connect(lambda *_args: self._schedule_dialog_resize())
        self.options_layout.addWidget(self._dynamic_form)
        self.options_group.setVisible(True)
        self._schedule_dialog_resize()

    def _load_data(self) -> None:
        self.id_edit.setText(str(self.device_data.get("id", "")))
        self.resource_edit.setText(str(self.device_data.get("resource", "")))

        driver = str(self.device_data.get("driver", "")).strip()
        idx = self.driver_combo.findText(driver)
        if idx >= 0:
            self.driver_combo.setCurrentIndex(idx)
        else:
            # Build options for default/first driver.
            self._on_driver_changed(self.driver_combo.currentText())
        self._schedule_dialog_resize()

    def _schedule_dialog_resize(self) -> None:
        if self._pending_resize:
            return
        self._pending_resize = True
        QtCore.QTimer.singleShot(0, self._update_dialog_size)

    def _update_dialog_size(self) -> None:
        self._pending_resize = False

        content_hint = self.options_content.sizeHint().height() if self.options_group.isVisible() else 0
        if content_hint > 0:
            scroll_height = min(max(content_hint + 12, 120), 360)
            self.options_scroll.setMinimumHeight(scroll_height)
            self.options_scroll.setMaximumHeight(scroll_height)
        else:
            self.options_scroll.setMinimumHeight(0)
            self.options_scroll.setMaximumHeight(0)

        screen = self.screen() or QtWidgets.QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else None
        max_width = min(available.width() - 120, 920) if available is not None else 920
        max_height = int(available.height() * 0.85) if available is not None else 820

        target_width = min(max(self.sizeHint().width(), 680), max_width)
        target_height = min(max(self.sizeHint().height(), 220), max_height)
        self.resize(target_width, target_height)

    def _get_options(self) -> Dict[str, Any]:
        if self._dynamic_form is None:
            return {}
        return self._dynamic_form.get_visible_values()

    def validate_and_accept(self) -> None:
        if not self.resource_edit.text().strip():
            QtWidgets.QMessageBox.warning(self, "Validation Error", "Resource cannot be empty.")
            return

        driver_name = self.driver_combo.currentText().strip()
        cls = get_driver_class(driver_name)
        if cls is None:
            QtWidgets.QMessageBox.warning(
                self, "Validation Error", f"Driver '{driver_name}' is not available."
            )
            return

        options = self._get_options()
        try:
            cls.validate_global_configuration(options)
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, "Validation Error", str(exc))
            return
        except Exception as exc:
            logger.warning("Could not validate device config for %s: %s", driver_name, exc)

        self.accept()

    def get_config(self) -> Dict[str, Any]:
        return {
            "id": self.id_edit.text(),
            "resource": self.resource_edit.text(),
            "driver": self.driver_combo.currentText(),
            "options": self._get_options(),
        }
