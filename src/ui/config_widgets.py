from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from PyQt5 import QtCore, QtWidgets

from src.ui.common_controls import (
    FormattedDoubleSpinBox,
    FormattedSpinBox,
    create_help_label,
)


class CsvConfigWidget(QtWidgets.QWidget):
    def __init__(self, config: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.config = config
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QFormLayout(self)

        self.enabled_cb = QtWidgets.QCheckBox("Enable CSV Logging")
        self.enabled_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.enabled_cb.setChecked(self.config.get("enabled", True))
        layout.addRow("", self.enabled_cb)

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

        self.auto_timestamp_cb = QtWidgets.QCheckBox("Auto-add timestamp prefix at acquisition start")
        self.auto_timestamp_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.auto_timestamp_cb.setChecked(self.config.get("auto_timestamp", True))
        self.auto_timestamp_cb.setToolTip(
            "When enabled, timestamp (YYYY-MM-DD_HH-MM-SS) will be automatically\n"
            "added as prefix to the filename when starting acquisition"
        )
        layout.addRow("", self.auto_timestamp_cb)

        help_label = create_help_label(
            "Configure CSV data logging. All signals are saved to a single wide-format CSV file. "
            "Enable auto-timestamp to automatically add acquisition start time to filenames."
        )
        layout.addRow(help_label)

    def _open_data_folder(self) -> None:
        import platform
        import subprocess

        try:
            data_dir = self.dir_edit.text() or "data"
            data_path = Path(data_dir)
            if not data_path.is_absolute():
                data_path = Path.cwd() / data_path

            data_path.mkdir(parents=True, exist_ok=True)
            if platform.system() == "Windows":
                subprocess.run(["explorer", str(data_path.absolute())], check=False)
            elif platform.system() == "Darwin":
                subprocess.run(["open", str(data_path.absolute())], check=False)
            else:
                subprocess.run(["xdg-open", str(data_path.absolute())], check=False)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Error", f"Failed to open folder: {exc}")

    def get_config(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled_cb.isChecked(),
            "directory": self.dir_edit.text(),
            "filename": self.file_edit.text(),
            "auto_timestamp": self.auto_timestamp_cb.isChecked(),
            "flush_every": 50,
            "topic_prefix": self.config.get("topic_prefix", "data."),
        }

    def set_config(self, config: Dict[str, Any]) -> None:
        self.config = config
        self.enabled_cb.setChecked(config.get("enabled", True))
        self.dir_edit.setText(config.get("directory", "data"))
        self.file_edit.setText(config.get("filename", "labdaq.csv"))
        self.auto_timestamp_cb.setChecked(config.get("auto_timestamp", False))


class DebugUiConfigWidget(QtWidgets.QWidget):
    config_changed = QtCore.pyqtSignal()

    def __init__(self, config: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.config = config
        self._setup_ui()

    def _setup_ui(self) -> None:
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

    def _on_value_changed(self, *args) -> None:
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

    def set_config(self, config: Dict[str, Any]) -> None:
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
