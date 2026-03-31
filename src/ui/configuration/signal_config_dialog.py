"""UI dialog for signal configuration driven by driver schema definitions."""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from PyQt5 import QtCore, QtWidgets

from src.core.contracts import ReadMode, ReadSettings
from src.drivers.registry import get_driver_class
from src.ui.common_controls import FormattedDoubleSpinBox, FormattedSpinBox

logger = logging.getLogger(__name__)


class SignalConfigDialog(QtWidgets.QDialog):
    """Dialog for configuring one signal entry."""

    def __init__(self, devices: List[Dict[str, Any]], parent=None, signal_data=None):
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)

        self.devices = devices
        self.signal_data = signal_data or {}

        self._signal_dynamic_form = None
        self._signal_definition = None

        self.setWindowTitle("Configure Signal")
        self.resize(560, 440)

        self._setup_ui()
        self._load_data()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QFormLayout(self)
        layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.setLabelAlignment(QtCore.Qt.AlignRight)
        layout.setSpacing(10)

        self.id_edit = QtWidgets.QLineEdit()
        self.id_edit.setPlaceholderText("e.g. voltage_monitor")
        layout.addRow("Signal ID:", self.id_edit)

        self.device_combo = QtWidgets.QComboBox()
        for dev in self.devices:
            driver = str(dev.get("driver", "unknown"))
            self.device_combo.addItem(f"{dev.get('id', '')} ({driver})", dev.get("id"))
        self.device_combo.currentIndexChanged.connect(self._on_device_changed)
        layout.addRow("Device:", self.device_combo)

        self.channel_combo = QtWidgets.QComboBox()
        layout.addRow("Channel:", self.channel_combo)

        self.acq_mode_combo = QtWidgets.QComboBox()
        self.acq_mode_combo.addItem("Single", ReadMode.SINGLE.value)
        self.acq_mode_combo.addItem("Buffered", ReadMode.BUFFERED.value)
        self.acq_mode_combo.currentIndexChanged.connect(self._on_acq_mode_changed)
        layout.addRow("Read Mode:", self.acq_mode_combo)

        self.rate_spin = FormattedDoubleSpinBox()
        self.rate_spin.setRange(0.001, 100000.0)
        self.rate_spin.setValue(1.0)
        layout.addRow("Rate (Hz):", self.rate_spin)

        self.batch_spin = FormattedSpinBox()
        self.batch_spin.setRange(1, 1_000_000)
        self.batch_spin.setValue(1)
        self.batch_label = QtWidgets.QLabel("Batch Size:")
        layout.addRow(self.batch_label, self.batch_spin)

        self.signal_options_group = QtWidgets.QGroupBox("Signal Options")
        self.signal_options_layout = QtWidgets.QVBoxLayout(self.signal_options_group)
        self.signal_options_layout.setContentsMargins(6, 6, 6, 6)
        self.signal_options_layout.setSpacing(6)
        self.signal_options_group.setVisible(False)
        layout.addRow(self.signal_options_group)

        btn_box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btn_box.accepted.connect(self.validate_and_accept)
        btn_box.rejected.connect(self.reject)
        layout.addRow(btn_box)

        self._on_acq_mode_changed()

    def _current_device_conf(self) -> Dict[str, Any]:
        dev_id = self.device_combo.currentData()
        for dev in self.devices:
            if dev.get("id") == dev_id:
                return dev
        return {}

    def _current_driver_class(self):
        dev_conf = self._current_device_conf()
        driver_name = str(dev_conf.get("driver", "")).strip()
        if not driver_name:
            return None
        return get_driver_class(driver_name)

    def _clear_dynamic_form(self) -> None:
        if self._signal_dynamic_form is not None:
            self._signal_dynamic_form.deleteLater()
            self._signal_dynamic_form = None

    def _rebuild_dynamic_form(self, *, initial_values: Dict[str, Any] | None = None) -> None:
        self._clear_dynamic_form()
        self._signal_definition = None

        cls = self._current_driver_class()
        if cls is None:
            self.signal_options_group.setVisible(False)
            return

        try:
            signal_def = cls.get_signal_config_definition()
            self._signal_definition = signal_def
        except Exception as exc:
            logger.error(
                "Failed loading signal config definition for %s: %s", cls, exc, exc_info=True
            )
            self.signal_options_group.setVisible(False)
            return

        params = list(signal_def.parameters or [])
        if not params:
            self.signal_options_group.setVisible(False)
            return

        from src.ui.dynamic_form import DynamicFormWidget

        # Driver capabilities defaults can override schema defaults when present.
        caps_defaults: Dict[str, Any] = {}
        try:
            caps_defaults = dict((cls.get_capabilities() or {}).get("defaults", {}) or {})
        except Exception:
            caps_defaults = {}

        merged_initial = dict(caps_defaults)
        if initial_values:
            merged_initial.update(initial_values)

        self._signal_dynamic_form = DynamicFormWidget()
        self._signal_dynamic_form.set_parameters(params, merged_initial)
        self.signal_options_layout.addWidget(self._signal_dynamic_form)
        self.signal_options_group.setVisible(True)

    def _resolve_channels(self) -> List[str]:
        cls = self._current_driver_class()
        if cls is None:
            return []

        channels: List[str] = []
        try:
            signal_def = cls.get_signal_config_definition()
            channels = list(signal_def.channels or [])
        except Exception:
            channels = []

        if channels:
            return channels

        try:
            channels = list((cls.get_capabilities() or {}).get("channels", []) or [])
        except Exception:
            channels = []
        return channels

    def _on_acq_mode_changed(self) -> None:
        is_buffered = str(self.acq_mode_combo.currentData()) == ReadMode.BUFFERED.value
        self.batch_label.setVisible(is_buffered)
        self.batch_spin.setVisible(is_buffered)

    def _on_device_changed(self) -> None:
        channels = self._resolve_channels()
        self.channel_combo.blockSignals(True)
        self.channel_combo.clear()
        self.channel_combo.addItems([str(ch) for ch in channels])
        if channels and self.channel_combo.currentIndex() < 0:
            self.channel_combo.setCurrentIndex(0)
        self.channel_combo.blockSignals(False)

        initial_values = None
        if self.signal_data:
            if str(self.signal_data.get("device", "")) == str(self.device_combo.currentData()):
                initial_values = dict(self.signal_data.get("read", {}).get("options", {}) or {})
        self._rebuild_dynamic_form(initial_values=initial_values)

    def _load_data(self) -> None:
        if not self.signal_data:
            if self.device_combo.count() > 0:
                self._on_device_changed()
            return

        self.id_edit.setText(str(self.signal_data.get("id", "")))

        dev_idx = self.device_combo.findData(self.signal_data.get("device"))
        if dev_idx >= 0:
            self.device_combo.blockSignals(True)
            self.device_combo.setCurrentIndex(dev_idx)
            self.device_combo.blockSignals(False)
        # Always initialize channel list + dynamic options for the selected device.
        # setCurrentIndex() does not emit when index stays unchanged (common when editing
        # the only/first device), which previously left the dialog unpopulated.
        self._on_device_changed()

        channel_text = str(self.signal_data.get("channel", ""))
        ch_idx = self.channel_combo.findText(channel_text)
        if ch_idx >= 0:
            self.channel_combo.setCurrentIndex(ch_idx)

        read_cfg = dict(self.signal_data.get("read", {}) or {})
        self.rate_spin.setValue(float(read_cfg.get("rate_hz", 1.0) or 1.0))

        read_mode = str(read_cfg.get("mode", ReadMode.SINGLE.value)).strip().lower()
        mode_idx = self.acq_mode_combo.findData(read_mode)
        if mode_idx >= 0:
            self.acq_mode_combo.setCurrentIndex(mode_idx)
        self.batch_spin.setValue(int(read_cfg.get("batch_size", 1) or 1))
        self._on_acq_mode_changed()

        options = dict(read_cfg.get("options", {}) or {})
        if self._signal_dynamic_form is not None and options:
            self._signal_dynamic_form.set_values(options)

    def validate_and_accept(self) -> None:
        if not self.id_edit.text().strip():
            QtWidgets.QMessageBox.warning(self, "Validation Error", "Signal ID cannot be empty.")
            return

        cls = self._current_driver_class()
        if cls is not None:
            cfg = self.get_config()
            read_cfg = cfg.get("read", {})
            settings = ReadSettings(
                mode=ReadMode(read_cfg.get("mode", ReadMode.SINGLE.value)),
                rate_hz=float(read_cfg.get("rate_hz", 1.0)),
                batch_size=int(read_cfg.get("batch_size", 1)),
                options=dict(read_cfg.get("options", {}) or {}),
            )
            try:
                cls.validate_signal_configuration(settings, str(cfg.get("channel", "")))
            except ValueError as exc:
                QtWidgets.QMessageBox.warning(
                    self, "Validation Error", f"Invalid signal configuration:\n\n{exc}"
                )
                return
            except Exception as exc:
                logger.warning("Could not validate signal config for %s: %s", cls, exc)

        self.accept()

    def get_config(self) -> Dict[str, Any]:
        mode = str(self.acq_mode_combo.currentData() or ReadMode.SINGLE.value)
        batch_size = int(self.batch_spin.value()) if mode == ReadMode.BUFFERED.value else 1

        options: Dict[str, Any] = {}
        if self._signal_dynamic_form is not None:
            options = self._signal_dynamic_form.get_visible_values()

        return {
            "id": self.id_edit.text(),
            "device": self.device_combo.currentData(),
            "channel": self.channel_combo.currentText(),
            "unit": "",
            "read": {
                "mode": mode,
                "rate_hz": float(self.rate_spin.value()),
                "batch_size": batch_size,
                "options": options,
            },
            "plugins": [],
        }
