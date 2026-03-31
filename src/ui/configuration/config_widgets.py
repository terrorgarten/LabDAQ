from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from PyQt5 import QtCore, QtWidgets

from src.core.config.models import (
    DEFAULT_NOTIFICATION_FROM_ADDR,
    DEFAULT_NOTIFICATION_SMTP_HOST,
    DEFAULT_NOTIFICATION_SMTP_PORT,
    DEFAULT_NOTIFICATION_SMTP_USE_STARTTLS,
)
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

        self.auto_timestamp_cb = QtWidgets.QCheckBox(
            "Auto-add timestamp prefix at acquisition start"
        )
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


class NotificationsConfigWidget(QtWidgets.QWidget):
    config_changed = QtCore.pyqtSignal()

    def __init__(self, config: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.config = config
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        form = QtWidgets.QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)

        self.enabled_cb = QtWidgets.QCheckBox("Enable Email Notifications")
        self.enabled_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.enabled_cb.toggled.connect(self._on_value_changed)
        form.addRow("", self.enabled_cb)

        self.recipients_edit = QtWidgets.QLineEdit()
        self.recipients_edit.setPlaceholderText("expert1@cern.ch, expert2@cern.ch")
        self.recipients_edit.textChanged.connect(self._on_value_changed)
        form.addRow("Recipients:", self.recipients_edit)

        self.subject_prefix_edit = QtWidgets.QLineEdit()
        self.subject_prefix_edit.setPlaceholderText("[LabDAQ]")
        self.subject_prefix_edit.textChanged.connect(self._on_value_changed)
        form.addRow("Subject Prefix:", self.subject_prefix_edit)

        self.cooldown_spin = FormattedDoubleSpinBox()
        self.cooldown_spin.setRange(0.0, 86400.0)
        self.cooldown_spin.setDecimals(1)
        self.cooldown_spin.setSuffix(" s")
        self.cooldown_spin.valueChanged.connect(self._on_value_changed)
        form.addRow("Cooldown:", self.cooldown_spin)

        layout.addLayout(form)

        events_group = QtWidgets.QGroupBox("Alert Levels")
        events_layout = QtWidgets.QVBoxLayout(events_group)
        self.acquisition_error_cb = QtWidgets.QCheckBox("Acquisition error")
        self.acquisition_halted_cb = QtWidgets.QCheckBox("Acquisition halted")
        self.device_issue_cb = QtWidgets.QCheckBox("Device stopped responding")
        self.device_unavailable_cb = QtWidgets.QCheckBox("Device unable to restart")
        for checkbox in (
            self.acquisition_error_cb,
            self.acquisition_halted_cb,
            self.device_issue_cb,
            self.device_unavailable_cb,
        ):
            checkbox.setStyleSheet("QCheckBox { background: transparent; }")
            checkbox.toggled.connect(self._on_value_changed)
            events_layout.addWidget(checkbox)
        layout.addWidget(events_group)

        smtp_group = QtWidgets.QGroupBox("SMTP Relay")
        smtp_form = QtWidgets.QFormLayout(smtp_group)

        self.smtp_host_edit = QtWidgets.QLineEdit()
        self.smtp_host_edit.setPlaceholderText(DEFAULT_NOTIFICATION_SMTP_HOST)
        self.smtp_host_edit.textChanged.connect(self._on_value_changed)
        smtp_form.addRow("Host:", self.smtp_host_edit)

        self.smtp_port_spin = FormattedSpinBox()
        self.smtp_port_spin.setRange(1, 65535)
        self.smtp_port_spin.valueChanged.connect(self._on_value_changed)
        smtp_form.addRow("Port:", self.smtp_port_spin)

        self.smtp_starttls_cb = QtWidgets.QCheckBox("Use STARTTLS")
        self.smtp_starttls_cb.setStyleSheet("QCheckBox { background: transparent; }")
        self.smtp_starttls_cb.toggled.connect(self._on_value_changed)
        smtp_form.addRow("", self.smtp_starttls_cb)

        self.smtp_from_edit = QtWidgets.QLineEdit()
        self.smtp_from_edit.setPlaceholderText(DEFAULT_NOTIFICATION_FROM_ADDR)
        self.smtp_from_edit.textChanged.connect(self._on_value_changed)
        smtp_form.addRow("From Address:", self.smtp_from_edit)

        self.smtp_username_edit = QtWidgets.QLineEdit()
        self.smtp_username_edit.textChanged.connect(self._on_value_changed)
        smtp_form.addRow("Username:", self.smtp_username_edit)

        self.smtp_password_edit = QtWidgets.QLineEdit()
        self.smtp_password_edit.setEchoMode(QtWidgets.QLineEdit.Password)
        self.smtp_password_edit.setPlaceholderText(
            "Optional; leave blank for CERN anonymous SMTP"
        )
        self.smtp_password_edit.textChanged.connect(self._on_value_changed)
        smtp_form.addRow("Password:", self.smtp_password_edit)

        self.smtp_timeout_spin = FormattedDoubleSpinBox()
        self.smtp_timeout_spin.setRange(0.1, 120.0)
        self.smtp_timeout_spin.setDecimals(1)
        self.smtp_timeout_spin.setSuffix(" s")
        self.smtp_timeout_spin.valueChanged.connect(self._on_value_changed)
        smtp_form.addRow("Timeout:", self.smtp_timeout_spin)

        layout.addWidget(smtp_group)

        help_label = create_help_label(
            "Notifications are sent by the supervisor on fault transitions, not from the UI. "
            "Configure the operator recipient list and choose which acquisition/device issues should generate email. "
            f"The default CERN anonymous SMTP setup is {DEFAULT_NOTIFICATION_SMTP_HOST}:{DEFAULT_NOTIFICATION_SMTP_PORT} "
            f"with sender {DEFAULT_NOTIFICATION_FROM_ADDR} and no authentication. "
            "Use cernmxqa.cern.ch instead when you need a QA relay. "
            "The SMTP password is kept only in memory for the current UI session and is not saved into the YAML config."
        )
        layout.addWidget(help_label)
        layout.addStretch(1)
        self.set_config(self.config)

    def _on_value_changed(self, *_args) -> None:
        self.config_changed.emit()

    @staticmethod
    def _parse_recipients(raw_value: str) -> list[str]:
        parts = [part.strip() for part in str(raw_value or "").replace(";", ",").split(",")]
        return [part for part in parts if part]

    def get_config(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled_cb.isChecked(),
            "recipients": self._parse_recipients(self.recipients_edit.text()),
            "cooldown_s": self.cooldown_spin.value(),
            "subject_prefix": self.subject_prefix_edit.text().strip() or "[LabDAQ]",
            "events": {
                "acquisition_error": self.acquisition_error_cb.isChecked(),
                "acquisition_halted": self.acquisition_halted_cb.isChecked(),
                "device_stopped_responding": self.device_issue_cb.isChecked(),
                "device_unable_to_restart": self.device_unavailable_cb.isChecked(),
            },
            "smtp": {
                "host": self.smtp_host_edit.text().strip() or None,
                "port": self.smtp_port_spin.value(),
                "use_starttls": self.smtp_starttls_cb.isChecked(),
                "username": self.smtp_username_edit.text().strip() or None,
                "from_addr": self.smtp_from_edit.text().strip() or None,
                "timeout_s": self.smtp_timeout_spin.value(),
            },
        }

    def get_runtime_secrets(self) -> Dict[str, Any]:
        return {
            "smtp_password": self.smtp_password_edit.text(),
        }

    def set_config(self, config: Dict[str, Any]) -> None:
        self.config = config
        smtp_config = dict(config.get("smtp", {}) or {})
        events_config = dict(config.get("events", {}) or {})
        self.enabled_cb.setChecked(bool(config.get("enabled", False)))
        self.recipients_edit.setText(", ".join(config.get("recipients", []) or []))
        self.subject_prefix_edit.setText(
            str(config.get("subject_prefix", "[LabDAQ]") or "[LabDAQ]")
        )
        self.cooldown_spin.setValue(float(config.get("cooldown_s", 1800.0)))
        self.acquisition_error_cb.setChecked(bool(events_config.get("acquisition_error", True)))
        self.acquisition_halted_cb.setChecked(bool(events_config.get("acquisition_halted", True)))
        self.device_issue_cb.setChecked(bool(events_config.get("device_stopped_responding", False)))
        self.device_unavailable_cb.setChecked(
            bool(events_config.get("device_unable_to_restart", True))
        )
        self.smtp_host_edit.setText(
            str(smtp_config.get("host", DEFAULT_NOTIFICATION_SMTP_HOST) or "")
        )
        self.smtp_port_spin.setValue(
            int(smtp_config.get("port", DEFAULT_NOTIFICATION_SMTP_PORT))
        )
        self.smtp_starttls_cb.setChecked(
            bool(smtp_config.get("use_starttls", DEFAULT_NOTIFICATION_SMTP_USE_STARTTLS))
        )
        self.smtp_from_edit.setText(
            str(smtp_config.get("from_addr", DEFAULT_NOTIFICATION_FROM_ADDR) or "")
        )
        self.smtp_username_edit.setText(str(smtp_config.get("username", "") or ""))
        self.smtp_password_edit.clear()
        self.smtp_timeout_spin.setValue(float(smtp_config.get("timeout_s", 10.0)))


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
        self.metrics_filename_edit.setText(
            str(self.config.get("debug_metrics_filename", "ui_debug_metrics.csv"))
        )
        self.metrics_filename_edit.setToolTip("Filename used for debug metrics CSV output.")
        self.metrics_filename_edit.textChanged.connect(self._on_value_changed)
        layout.addRow("Metrics CSV File:", self.metrics_filename_edit)

        self.metrics_directory_edit = QtWidgets.QLineEdit()
        self.metrics_directory_edit.setText(
            str(self.config.get("debug_metrics_directory", "") or "")
        )
        self.metrics_directory_edit.setPlaceholderText("Leave empty to use CSV output directory")
        self.metrics_directory_edit.setToolTip(
            "Optional debug metrics directory. Leave empty to use csv_sink.directory."
        )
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
            "debug_metrics_filename": self.metrics_filename_edit.text().strip()
            or "ui_debug_metrics.csv",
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
        self.metrics_filename_edit.setText(
            str(config.get("debug_metrics_filename", "ui_debug_metrics.csv"))
        )
        self.metrics_directory_edit.setText(str(config.get("debug_metrics_directory", "") or ""))
