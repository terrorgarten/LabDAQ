from __future__ import annotations

from collections import deque
import logging
from pathlib import Path
from typing import Any

import pyqtgraph as pg
from PyQt5 import QtCore, QtWidgets

from src.core.config.loader import load_system_config
from src.core.services.common.protocol import (
    COMMAND_PSU_CONTROL,
    COMMAND_START_PSU,
    COMMAND_STATUS,
    COMMAND_STOP_PSU,
    COMMAND_TEST_PSU_CONNECTION,
    SupervisorClientError,
    send_supervisor_command,
)
from src.core.services.common.status_snapshot import service_payloads_by_kind
from src.core.services.live_plot.plot_style import (
    LIVE_CURVE_PALETTE,
    configure_pyqtgraph_defaults,
    style_plot_widget,
)
from src.core.services.psu.contracts import PSU_SIMULATED_SIGNAL_ID
from src.ui.common_controls import FormattedDoubleSpinBox, create_help_label
from src.ui.theme import COLORS, configure_table_modern

logger = logging.getLogger(__name__)

DEVICE_TYPE_LABELS = {
    "simulated_sm15": "Simulated SM15",
    "sm15": "SM15",
}

SECTION_NOTE_STYLE = f"color: {COLORS['text_secondary']};"
LARGE_VALUE_STYLE = f"color: {COLORS['text_primary']}; font-size: 22pt; font-weight: 700;"
MEDIUM_VALUE_STYLE = f"color: {COLORS['text_primary']}; font-size: 13pt; font-weight: 600;"
LABEL_STYLE = f"color: {COLORS['text_secondary']}; font-size: 8.5pt; font-weight: 600;"
DETAIL_STYLE = f"color: {COLORS['text_secondary']};"


class PsuDeviceDialog(QtWidgets.QDialog):
    def __init__(self, parent: QtWidgets.QWidget | None = None, device_data: dict[str, Any] | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.setWindowTitle("Configure PSU Device")
        self.setMinimumWidth(520)
        self._device_data = dict(device_data or {})
        self._setup_ui()
        self._load_data()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QFormLayout(self)
        layout.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(10)

        self.id_edit = QtWidgets.QLineEdit()
        self.type_combo = QtWidgets.QComboBox()
        self.type_combo.addItem("Simulated SM15", "simulated_sm15")
        self.type_combo.addItem("SM15", "sm15")
        self.type_combo.currentIndexChanged.connect(self._update_field_visibility)
        self.limit_spin = FormattedDoubleSpinBox()
        self.limit_spin.setDecimals(3)
        self.limit_spin.setRange(0.001, 999999.0)
        self.limit_spin.setSingleStep(5.0)
        self.limit_spin.setSuffix(" A")
        self.limit_spin.setValue(200.0)
        self.host_edit = QtWidgets.QLineEdit()
        self.host_edit.setPlaceholderText("192.168.0.50")
        self.voltage_spin = FormattedDoubleSpinBox()
        self.voltage_spin.setDecimals(3)
        self.voltage_spin.setRange(0.001, 999999.0)
        self.voltage_spin.setSingleStep(0.5)
        self.voltage_spin.setSuffix(" V")
        self.voltage_spin.setValue(15.0)
        self.watchdog_spin = QtWidgets.QSpinBox()
        self.watchdog_spin.setRange(0, 10000)
        self.watchdog_spin.setValue(1000)
        self.watchdog_spin.setSuffix(" ms")
        self.timeout_spin = FormattedDoubleSpinBox()
        self.timeout_spin.setDecimals(2)
        self.timeout_spin.setRange(0.1, 60.0)
        self.timeout_spin.setSingleStep(0.1)
        self.timeout_spin.setSuffix(" s")
        self.timeout_spin.setValue(1.0)

        layout.addRow("Device ID", self.id_edit)
        layout.addRow("Type", self.type_combo)
        layout.addRow("Current Limit", self.limit_spin)
        layout.addRow("Host", self.host_edit)
        layout.addRow("V Compliance", self.voltage_spin)
        layout.addRow("Watchdog", self.watchdog_spin)
        layout.addRow("Timeout", self.timeout_spin)
        self.help_label = create_help_label("")
        layout.addRow(self.help_label)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _load_data(self) -> None:
        device_type = str(self._device_data.get("device_type") or "simulated_sm15")
        combo_index = self.type_combo.findData(device_type)
        self.type_combo.setCurrentIndex(combo_index if combo_index >= 0 else 0)
        self.id_edit.setText(str(self._device_data.get("device_id") or ""))
        self.limit_spin.setValue(float(self._device_data.get("max_output_current_a", 200.0)))
        options = dict(self._device_data.get("device_options") or {})
        self.host_edit.setText(str(options.get("host") or ""))
        self.voltage_spin.setValue(float(options.get("voltage_compliance_v", 15.0)))
        self.watchdog_spin.setValue(int(options.get("watchdog_ms", 1000) or 0))
        self.timeout_spin.setValue(float(options.get("timeout_s", 1.0)))
        self._update_field_visibility()

    def _update_field_visibility(self) -> None:
        is_sm15 = str(self.type_combo.currentData() or "").strip().lower() == "sm15"
        for widget in (self.host_edit, self.voltage_spin, self.watchdog_spin, self.timeout_spin):
            widget.setEnabled(is_sm15)
        self.help_label.setText(
            "Configure host, compliance, watchdog, and timeout for a real SM15."
            if is_sm15
            else "Simulated SM15 uses only the current limit."
        )

    def _validate_and_accept(self) -> None:
        device_id = str(self.id_edit.text() or "").strip()
        if not device_id:
            QtWidgets.QMessageBox.warning(self, "Validation Error", "Device ID cannot be empty.")
            return
        if float(self.limit_spin.value()) <= 0.0:
            QtWidgets.QMessageBox.warning(self, "Validation Error", "Current limit must be positive.")
            return
        if str(self.type_combo.currentData() or "") == "sm15":
            if not str(self.host_edit.text() or "").strip():
                QtWidgets.QMessageBox.warning(self, "Validation Error", "SM15 host cannot be empty.")
                return
            if float(self.voltage_spin.value()) <= 0.0:
                QtWidgets.QMessageBox.warning(self, "Validation Error", "Compliance voltage must be positive.")
                return
        self.accept()

    def get_config(self) -> dict[str, Any]:
        device_type = str(self.type_combo.currentData() or "simulated_sm15")
        options: dict[str, Any] = {}
        if device_type == "sm15":
            options = {
                "host": str(self.host_edit.text() or "").strip(),
                "voltage_compliance_v": float(self.voltage_spin.value()),
                "timeout_s": float(self.timeout_spin.value()),
            }
            if int(self.watchdog_spin.value()) > 0:
                options["watchdog_ms"] = int(self.watchdog_spin.value())
        return {
            "device_id": str(self.id_edit.text() or "").strip(),
            "device_type": device_type,
            "max_output_current_a": float(self.limit_spin.value()),
            "share_weight": 1.0,
            "device_options": options,
        }


class PsuControlWindow(QtWidgets.QDialog):
    _BADGE_STYLES = {
        "idle": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #2D3648; color: #C9D4E5;",
        "progress": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #2F3A4F; color: #8FD3FF;",
        "active": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #1E4A37; color: #7AE8B6;",
        "warn": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #4B3A21; color: #FFD166;",
        "error": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #4A2330; color: #FF9AAE;",
    }

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        configure_pyqtgraph_defaults()
        self.setWindowTitle("PSU Ramping")
        self.setModal(False)
        self.setWindowFlag(QtCore.Qt.WindowMaximizeButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowMinimizeButtonHint, True)
        self.resize(1220, 860)
        self._device_rows: list[dict[str, Any]] = []
        self._probe_results_by_id: dict[str, dict[str, Any]] = {}
        self._live_results_by_id: dict[str, dict[str, Any]] = {}
        self._connection_busy = False
        self._session_locked = False
        self._last_status: dict[str, Any] | None = None
        self._last_connection_error: str | None = None
        self._history_started_s: float | None = None
        self._history_t_s: deque[float] = deque(maxlen=600)
        self._history_target_a: deque[float] = deque(maxlen=600)
        self._history_max_a: deque[float] = deque(maxlen=600)
        self._history_command_a: deque[float] = deque(maxlen=600)
        self._history_device_a: deque[float] = deque(maxlen=600)
        self._history_feedback_a: deque[float] = deque(maxlen=600)
        self._setup_ui()
        self._install_initial_devices()
        self._poll_timer = QtCore.QTimer(self)
        self._poll_timer.setInterval(750)
        self._poll_timer.timeout.connect(self.refresh_status)
        self._poll_timer.start()
        self.refresh_signal_choices()
        self.refresh_status()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        overview_widget = QtWidgets.QWidget()
        overview_layout = QtWidgets.QVBoxLayout(overview_widget)
        overview_layout.setContentsMargins(0, 0, 0, 0)
        overview_layout.setSpacing(6)
        self.service_state_value = self._create_status_badge("DISABLED")
        self.control_state_value = self._create_status_badge("IDLE")
        self.output_state_value = self._create_status_badge("OFF", minimum_width=84)
        self.connection_badge = self._create_status_badge("NOT TESTED", minimum_width=124)
        badge_row = QtWidgets.QHBoxLayout()
        badge_row.setContentsMargins(0, 0, 0, 0)
        badge_row.setSpacing(10)
        for label_text, value_label in (
            ("Service", self.service_state_value),
            ("Control", self.control_state_value),
            ("Output", self.output_state_value),
            ("Connection", self.connection_badge),
        ):
            name_label = QtWidgets.QLabel(label_text)
            name_label.setStyleSheet(f"font-weight: 600; color: {COLORS['text_primary']};")
            badge_row.addWidget(name_label)
            badge_row.addWidget(value_label, 0, QtCore.Qt.AlignLeft)
        badge_row.addStretch(1)
        overview_layout.addLayout(badge_row)
        self.connection_state_value = QtWidgets.QLabel("Configure one or more devices, then test connectivity.")
        self.connection_state_value.setWordWrap(True)
        self.connection_state_value.setStyleSheet(DETAIL_STYLE)
        self.connection_state_value.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        overview_layout.addWidget(self.connection_state_value)
        layout.addWidget(overview_widget)

        content_splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        content_splitter.setChildrenCollapsible(False)
        layout.addWidget(content_splitter, 1)

        controls_scroll = QtWidgets.QScrollArea()
        controls_scroll.setWidgetResizable(True)
        controls_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        controls_panel = QtWidgets.QWidget()
        controls_layout = QtWidgets.QVBoxLayout(controls_panel)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(12)
        controls_scroll.setWidget(controls_panel)

        self.devices_group = QtWidgets.QGroupBox("1. Device Management")
        devices_layout = QtWidgets.QVBoxLayout(self.devices_group)
        devices_layout.setSpacing(10)

        self.device_table = QtWidgets.QTableWidget()
        self.device_table.setColumnCount(5)
        self.device_table.setHorizontalHeaderLabels(["ID", "Type", "Host / Mode", "Limit", "Status"])
        self.device_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.device_table.doubleClicked.connect(self._edit_selected_device)
        configure_table_modern(self.device_table)
        self.device_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.device_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.device_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        self.device_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        self.device_table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        self.device_table.itemSelectionChanged.connect(self._on_device_selection_changed)
        devices_layout.addWidget(self.device_table)

        self.device_summary_value = QtWidgets.QLabel("No devices configured.")
        self.device_summary_value.setStyleSheet(SECTION_NOTE_STYLE)
        self.device_summary_value.setWordWrap(True)
        devices_layout.addWidget(self.device_summary_value)

        device_actions_row = QtWidgets.QHBoxLayout()
        device_actions_row.setSpacing(8)
        self.btn_add_device = QtWidgets.QPushButton("Add Device")
        self.btn_add_device.clicked.connect(self._add_device_dialog)
        self.btn_edit_device = QtWidgets.QPushButton("Edit Device")
        self.btn_edit_device.clicked.connect(self._edit_selected_device)
        self.btn_remove_device = QtWidgets.QPushButton("Remove Device")
        self.btn_remove_device.clicked.connect(self._remove_selected_device)
        device_actions_row.addWidget(self.btn_add_device)
        device_actions_row.addWidget(self.btn_edit_device)
        device_actions_row.addWidget(self.btn_remove_device)
        device_actions_row.addStretch(1)
        devices_layout.addLayout(device_actions_row)
        self.device_editor_note = create_help_label(
            "Devices are configured per row. Double-click a row to edit it."
        )
        devices_layout.addWidget(self.device_editor_note)
        controls_layout.addWidget(self.devices_group)

        self.connection_group = QtWidgets.QGroupBox("2. Connection Test And Status")
        connection_layout = QtWidgets.QVBoxLayout(self.connection_group)
        connection_layout.setSpacing(10)
        connection_buttons = QtWidgets.QHBoxLayout()
        connection_buttons.setSpacing(8)
        self.btn_test_selected = QtWidgets.QPushButton("Test Selected")
        self.btn_test_selected.clicked.connect(lambda: self.test_connection(selected_only=True))
        self.btn_test_all = QtWidgets.QPushButton("Test All")
        self.btn_test_all.clicked.connect(lambda: self.test_connection(selected_only=False))
        connection_buttons.addWidget(self.btn_test_selected)
        connection_buttons.addWidget(self.btn_test_all)
        connection_buttons.addStretch(1)
        connection_layout.addLayout(connection_buttons)
        self.connection_summary_value = QtWidgets.QLabel("No connection test has been run.")
        self.connection_summary_value.setStyleSheet(SECTION_NOTE_STYLE)
        self.connection_summary_value.setWordWrap(True)
        connection_layout.addWidget(self.connection_summary_value)
        self.selected_device_status_group = QtWidgets.QGroupBox("Selected Device")
        selected_status_layout = QtWidgets.QFormLayout(self.selected_device_status_group)
        selected_status_layout.setLabelAlignment(QtCore.Qt.AlignRight)
        selected_status_layout.setHorizontalSpacing(12)
        selected_status_layout.setVerticalSpacing(6)
        self.selected_device_value = QtWidgets.QLabel("-")
        self.selected_device_state_value = QtWidgets.QLabel("-")
        self.selected_device_mode_value = QtWidgets.QLabel("-")
        self.selected_device_current_value = QtWidgets.QLabel("-")
        self.selected_device_message_value = QtWidgets.QLabel("-")
        self.selected_device_message_value.setWordWrap(True)
        for label in (
            self.selected_device_value,
            self.selected_device_state_value,
            self.selected_device_mode_value,
            self.selected_device_current_value,
            self.selected_device_message_value,
        ):
            label.setStyleSheet(DETAIL_STYLE)
            label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        selected_status_layout.addRow("Device", self.selected_device_value)
        selected_status_layout.addRow("State", self.selected_device_state_value)
        selected_status_layout.addRow("Mode", self.selected_device_mode_value)
        selected_status_layout.addRow("Current", self.selected_device_current_value)
        selected_status_layout.addRow("Message", self.selected_device_message_value)
        connection_layout.addWidget(self.selected_device_status_group)
        controls_layout.addWidget(self.connection_group)

        signal_group = QtWidgets.QGroupBox("3. Input Signal")
        signal_layout = QtWidgets.QFormLayout(signal_group)
        signal_layout.setLabelAlignment(QtCore.Qt.AlignRight)
        signal_layout.setHorizontalSpacing(12)
        signal_layout.setVerticalSpacing(8)
        signal_row = QtWidgets.QHBoxLayout()
        signal_row.setSpacing(8)
        self.input_signal_combo = QtWidgets.QComboBox()
        self.input_signal_combo.setMinimumWidth(260)
        self.btn_refresh_signals = QtWidgets.QPushButton("Refresh")
        self.btn_refresh_signals.clicked.connect(self.refresh_signal_choices)
        signal_row.addWidget(self.input_signal_combo, 1)
        signal_row.addWidget(self.btn_refresh_signals)
        signal_widget = QtWidgets.QWidget()
        signal_widget.setLayout(signal_row)
        signal_layout.addRow("Signal", signal_widget)
        signal_layout.addRow(
            create_help_label(
                "Real hardware should normally use a live acquisition signal. The simulated signal is useful for dry runs."
            )
        )
        controls_layout.addWidget(signal_group)

        ramp_group = QtWidgets.QGroupBox("4. Ramp Setup")
        ramp_layout = QtWidgets.QFormLayout(ramp_group)
        ramp_layout.setLabelAlignment(QtCore.Qt.AlignRight)
        ramp_layout.setHorizontalSpacing(12)
        ramp_layout.setVerticalSpacing(8)
        self.target_spin = self._make_spinbox(
            decimals=3, minimum=-999999.0, maximum=999999.0, value=25.0, single_step=1.0, suffix=" A"
        )
        self.ramp_spin = self._make_spinbox(
            decimals=3, minimum=0.001, maximum=999999.0, value=5.0, single_step=0.5, suffix=" A/s"
        )
        self.max_output_spin = self._make_spinbox(
            decimals=3, minimum=0.001, maximum=999999.0, value=200.0, single_step=5.0, suffix=" A"
        )
        self.tick_rate_spin = self._make_spinbox(
            decimals=2, minimum=0.5, maximum=200.0, value=10.0, single_step=0.5, suffix=" Hz"
        )
        self.output_enabled_checkbox = QtWidgets.QCheckBox("Enable output when session is running")
        self.output_enabled_checkbox.setChecked(False)
        ramp_layout.addRow("Setpoint", self.target_spin)
        ramp_layout.addRow("Ramp Rate", self.ramp_spin)
        ramp_layout.addRow("Session Limit", self.max_output_spin)
        ramp_layout.addRow("Tick Rate", self.tick_rate_spin)
        ramp_layout.addRow("Output", self.output_enabled_checkbox)
        self.capacity_summary_value = QtWidgets.QLabel("Configured capacity: -")
        self.capacity_summary_value.setWordWrap(True)
        self.capacity_summary_value.setStyleSheet(SECTION_NOTE_STYLE)
        ramp_layout.addRow("Capacity", self.capacity_summary_value)
        controls_layout.addWidget(ramp_group)

        controls_group = QtWidgets.QGroupBox("5. Control Panel")
        actions_layout = QtWidgets.QGridLayout(controls_group)
        actions_layout.setHorizontalSpacing(10)
        actions_layout.setVerticalSpacing(10)
        self.btn_run = QtWidgets.QPushButton("Start Session")
        self.btn_run.setProperty("class", "success")
        self.btn_run.setMinimumHeight(38)
        self.btn_run.setStyle(self.btn_run.style())
        self.btn_hold = QtWidgets.QPushButton("Hold Output")
        self.btn_hold.setMinimumHeight(38)
        self.btn_resume = QtWidgets.QPushButton("Resume")
        self.btn_resume.setProperty("class", "primary")
        self.btn_resume.setMinimumHeight(38)
        self.btn_resume.setStyle(self.btn_resume.style())
        self.btn_end = QtWidgets.QPushButton("End Session")
        self.btn_end.setProperty("class", "danger")
        self.btn_end.setMinimumHeight(38)
        self.btn_end.setStyle(self.btn_end.style())
        self.btn_run.clicked.connect(self.run_or_apply)
        self.btn_hold.clicked.connect(self.hold_loop)
        self.btn_resume.clicked.connect(self.resume_loop)
        self.btn_end.clicked.connect(self.end_session)
        actions_layout.addWidget(self.btn_run, 0, 0)
        actions_layout.addWidget(self.btn_hold, 0, 1)
        actions_layout.addWidget(self.btn_resume, 1, 0)
        actions_layout.addWidget(self.btn_end, 1, 1)
        self.action_hint_value = QtWidgets.QLabel(
            "Device selection and input signal are fixed while a session is active. Ramp values remain editable."
        )
        self.action_hint_value.setWordWrap(True)
        self.action_hint_value.setStyleSheet(DETAIL_STYLE)
        actions_layout.addWidget(self.action_hint_value, 2, 0, 1, 2)
        controls_layout.addWidget(controls_group)
        controls_layout.addStretch(1)

        monitor_panel = QtWidgets.QWidget()
        monitor_layout = QtWidgets.QVBoxLayout(monitor_panel)
        monitor_layout.setContentsMargins(0, 0, 0, 0)
        monitor_layout.setSpacing(12)

        status_group = QtWidgets.QGroupBox("6. Live Values")
        status_layout = QtWidgets.QVBoxLayout(status_group)
        status_layout.setSpacing(8)
        primary_row = QtWidgets.QHBoxLayout()
        primary_row.setSpacing(24)
        target_frame, self.target_focus_value, self.target_focus_meta = self._create_value_panel("Setpoint", large=True)
        measured_frame, self.measured_focus_value, self.measured_focus_meta = self._create_value_panel(
            "Measured Current",
            large=True,
        )
        primary_row.addWidget(target_frame, 1)
        primary_row.addWidget(measured_frame, 1)
        status_layout.addLayout(primary_row)
        self.error_summary_value = QtWidgets.QLabel("Error: -")
        self.error_summary_value.setStyleSheet(f"color: {COLORS['text_secondary']}; font-weight: 600;")
        status_layout.addWidget(self.error_summary_value)

        metrics_grid = QtWidgets.QGridLayout()
        metrics_grid.setHorizontalSpacing(16)
        metrics_grid.setVerticalSpacing(10)
        self.commanded_value = self._create_metric_block("Commanded Current", metrics_grid, 0, 0)
        self.device_output_value = self._create_metric_block("Device Output", metrics_grid, 0, 1)
        self.device_voltage_value = self._create_metric_block("Device Voltage", metrics_grid, 0, 2)
        self.device_power_value = self._create_metric_block("Device Power", metrics_grid, 1, 0)
        self.feedback_value = self._create_metric_block("Feedback Age", metrics_grid, 1, 1)
        self.measured_value = self._create_metric_block("Input Feedback", metrics_grid, 1, 2)
        status_layout.addLayout(metrics_grid)

        detail_layout = QtWidgets.QFormLayout()
        detail_layout.setLabelAlignment(QtCore.Qt.AlignRight)
        detail_layout.setHorizontalSpacing(12)
        detail_layout.setVerticalSpacing(8)
        self.device_mode_value = QtWidgets.QLabel("-")
        self.device_status_value = QtWidgets.QLabel("-")
        self.reason_value = QtWidgets.QLabel("-")
        for label in (
            self.device_mode_value,
            self.device_status_value,
            self.reason_value,
        ):
            label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            label.setStyleSheet(DETAIL_STYLE)
        self.reason_value.setWordWrap(True)
        detail_layout.addRow("Device Mode", self.device_mode_value)
        detail_layout.addRow("Device Status", self.device_status_value)
        detail_layout.addRow("Reason", self.reason_value)
        status_layout.addLayout(detail_layout)
        monitor_layout.addWidget(status_group)

        plots_group = QtWidgets.QGroupBox("7. Live Plots")
        plots_layout = QtWidgets.QVBoxLayout(plots_group)
        plots_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        plots_splitter.setChildrenCollapsible(False)
        self.loop_plot = pg.PlotWidget()
        style_plot_widget(self.loop_plot, title="Current Tracking", x_label="Time [s]", y_label="Current [A]", min_height=220)
        self.loop_plot.setMouseEnabled(x=True, y=False)
        self.loop_plot.hideButtons()
        self.loop_plot.getPlotItem().setMenuEnabled(False)
        self.loop_plot.addLegend(offset=(8, 8))
        self.loop_target_curve = self.loop_plot.plot(
            pen=pg.mkPen(LIVE_CURVE_PALETTE[2], width=2, style=QtCore.Qt.DashLine),
            name="Setpoint",
        )
        self.loop_command_curve = self.loop_plot.plot(pen=pg.mkPen(LIVE_CURVE_PALETTE[0], width=2), name="Command")
        self.loop_feedback_curve = self.loop_plot.plot(pen=pg.mkPen(LIVE_CURVE_PALETTE[1], width=2), name="Feedback")
        self.output_plot = pg.PlotWidget()
        style_plot_widget(self.output_plot, title="Device Output And Limits", x_label="Time [s]", y_label="Current [A]", min_height=220)
        self.output_plot.setMouseEnabled(x=True, y=False)
        self.output_plot.hideButtons()
        self.output_plot.getPlotItem().setMenuEnabled(False)
        self.output_plot.addLegend(offset=(8, 8))
        self.loop_max_curve = self.output_plot.plot(
            pen=pg.mkPen(COLORS["text_secondary"], width=1, style=QtCore.Qt.DotLine),
            name="+Limit",
        )
        self.loop_min_curve = self.output_plot.plot(
            pen=pg.mkPen(COLORS["text_secondary"], width=1, style=QtCore.Qt.DotLine),
            name="-Limit",
        )
        self.loop_device_curve = self.output_plot.plot(pen=pg.mkPen(LIVE_CURVE_PALETTE[3], width=2), name="Device Output")
        plots_splitter.addWidget(self.loop_plot)
        plots_splitter.addWidget(self.output_plot)
        plots_splitter.setSizes([330, 230])
        plots_layout.addWidget(plots_splitter)
        monitor_layout.addWidget(plots_group, 1)

        content_splitter.addWidget(controls_scroll)
        content_splitter.addWidget(monitor_panel)
        content_splitter.setStretchFactor(0, 0)
        content_splitter.setStretchFactor(1, 1)
        content_splitter.setSizes([430, 770])

        self.message_label = QtWidgets.QLabel("Ready.")
        self.message_label.setWordWrap(True)
        self.message_label.setStyleSheet(DETAIL_STYLE)
        layout.addWidget(self.message_label)
        self._refresh_action_labels(active=False, control_state="idle")
        self._refresh_device_editor_enabled()
        self._update_connection_monitor()
        self._update_capacity_summary()
        self._update_tracking_summary(target_current=None, measured_current=None, active=False)

    def _make_spinbox(
        self,
        *,
        decimals: int,
        minimum: float,
        maximum: float,
        value: float,
        single_step: float,
        suffix: str,
    ) -> QtWidgets.QDoubleSpinBox:
        widget = FormattedDoubleSpinBox()
        widget.setDecimals(decimals)
        widget.setMinimum(minimum)
        widget.setMaximum(maximum)
        widget.setValue(value)
        widget.setSingleStep(single_step)
        widget.setSuffix(suffix)
        widget.setAccelerated(True)
        return widget

    def _install_initial_devices(self) -> None:
        self._device_rows = [self._make_default_device("simulated_sm15", index=1)]
        self._refresh_device_table(select_index=0)

    def _make_default_device(self, device_type: str, *, index: int | None = None) -> dict[str, Any]:
        normalized = str(device_type or "simulated_sm15").strip().lower() or "simulated_sm15"
        index_value = index if index is not None else len(self._device_rows) + 1
        device_id = f"{'sm15' if normalized == 'sm15' else 'sim'}-{index_value}"
        options: dict[str, Any] = {}
        if normalized == "sm15":
            options = {
                "host": "",
                "voltage_compliance_v": 15.0,
                "timeout_s": 1.0,
                "watchdog_ms": 1000,
            }
        return {
            "device_id": device_id,
            "device_type": normalized,
            "max_output_current_a": 200.0,
            "share_weight": 1.0,
            "device_options": options,
        }

    def _create_status_badge(self, text: str, *, minimum_width: int = 110) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(str(text))
        label.setMinimumWidth(minimum_width)
        label.setAlignment(QtCore.Qt.AlignCenter)
        label.setStyleSheet(self._BADGE_STYLES["idle"])
        return label

    def _set_status_badge(self, label: QtWidgets.QLabel, text: str, tone: str) -> None:
        label.setText(str(text))
        label.setStyleSheet(self._BADGE_STYLES.get(str(tone or "idle").lower(), self._BADGE_STYLES["idle"]))

    def _create_value_panel(self, title: str, *, large: bool) -> tuple[QtWidgets.QWidget, QtWidgets.QLabel, QtWidgets.QLabel]:
        frame = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(frame)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        title_label = QtWidgets.QLabel(title)
        title_label.setStyleSheet(LABEL_STYLE)
        value_label = QtWidgets.QLabel("-")
        value_label.setStyleSheet(LARGE_VALUE_STYLE if large else MEDIUM_VALUE_STYLE)
        value_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        meta_label = QtWidgets.QLabel("-")
        meta_label.setStyleSheet(DETAIL_STYLE)
        meta_label.setWordWrap(True)
        layout.addWidget(title_label)
        layout.addWidget(value_label)
        layout.addWidget(meta_label)
        return frame, value_label, meta_label

    def _create_metric_block(
        self,
        title: str,
        grid: QtWidgets.QGridLayout,
        row: int,
        column: int,
    ) -> QtWidgets.QLabel:
        widget = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        title_label = QtWidgets.QLabel(title)
        title_label.setStyleSheet(LABEL_STYLE)
        value_label = QtWidgets.QLabel("-")
        value_label.setStyleSheet(MEDIUM_VALUE_STYLE)
        value_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(title_label)
        layout.addWidget(value_label)
        grid.addWidget(widget, row, column)
        return value_label

    def _add_device_dialog(self, *_args: Any) -> None:
        if self._session_locked:
            return
        next_sim_index = len(self._device_rows) + 1
        dialog = PsuDeviceDialog(self, self._make_default_device("simulated_sm15", index=next_sim_index))
        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return
        self._device_rows.append(dialog.get_config())
        self._refresh_device_table(select_index=len(self._device_rows) - 1)

    def _edit_selected_device(self, *_args: Any) -> None:
        if self._session_locked:
            return
        index = self._selected_device_index()
        if index is None:
            return
        device = dict(self._device_rows[index])
        dialog = PsuDeviceDialog(self, device)
        if dialog.exec_() != QtWidgets.QDialog.Accepted:
            return
        old_device_id = str(self._device_rows[index].get("device_id") or "")
        self._device_rows[index] = dialog.get_config()
        new_device_id = str(self._device_rows[index].get("device_id") or "")
        if old_device_id and old_device_id != new_device_id:
            self._probe_results_by_id.pop(old_device_id, None)
            self._live_results_by_id.pop(old_device_id, None)
        self._refresh_device_table(select_index=index)

    def _remove_selected_device(self, *_args: Any) -> None:
        if self._session_locked:
            return
        index = self._selected_device_index()
        if index is None:
            return
        removed = self._device_rows.pop(index)
        device_id = str(removed.get("device_id") or "")
        self._probe_results_by_id.pop(device_id, None)
        self._live_results_by_id.pop(device_id, None)
        next_index = min(index, len(self._device_rows) - 1)
        self._refresh_device_table(select_index=next_index if next_index >= 0 else None)

    def _selected_device_index(self) -> int | None:
        current_row = self.device_table.currentRow()
        if current_row < 0 or current_row >= len(self._device_rows):
            return None
        return current_row

    def _on_device_selection_changed(self) -> None:
        self._refresh_device_editor_enabled()
        self._update_selected_device_status()

    def _refresh_device_table(self, *, select_index: int | None) -> None:
        self.device_table.blockSignals(True)
        self.device_table.setRowCount(len(self._device_rows))
        for row_index, device in enumerate(self._device_rows):
            probe_row = self._probe_results_by_id.get(str(device.get("device_id") or ""), {})
            live_row = self._live_results_by_id.get(str(device.get("device_id") or ""), {})
            host_text = self._device_host_text(device)
            status_text = (
                "LIVE"
                if live_row
                else ("READY" if probe_row.get("ok") else ("ERROR" if probe_row else "NOT TESTED"))
            )
            values = [
                str(device.get("device_id") or ""),
                DEVICE_TYPE_LABELS.get(str(device.get("device_type") or ""), str(device.get("device_type") or "")),
                host_text,
                self._format_number(device.get("max_output_current_a"), suffix=" A"),
                status_text,
            ]
            for column, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(value)
                if column == 4:
                    item.setTextAlignment(QtCore.Qt.AlignCenter)
                self.device_table.setItem(row_index, column, item)
        self.device_table.blockSignals(False)
        if select_index is not None and 0 <= select_index < self.device_table.rowCount():
            self.device_table.selectRow(select_index)
        elif self.device_table.rowCount() > 0 and self._selected_device_index() is None:
            self.device_table.selectRow(0)
        self._update_capacity_summary()
        self._update_selected_device_status()

    def _device_host_text(self, device: dict[str, Any]) -> str:
        host = str((device.get("device_options") or {}).get("host") or "").strip()
        return host if host else "simulated"

    def _refresh_device_editor_enabled(self) -> None:
        has_selection = self._selected_device_index() is not None
        editable = has_selection and not self._session_locked
        self.btn_add_device.setEnabled(not self._session_locked)
        self.btn_edit_device.setEnabled(editable)
        self.btn_remove_device.setEnabled(editable)
        self._refresh_connection_buttons()

    def _refresh_action_labels(self, *, active: bool, control_state: str) -> None:
        control_state_normalized = str(control_state or "idle").strip().lower()
        self.btn_run.setText("Apply Update" if active else "Start Session")
        self.btn_hold.setEnabled(active and control_state_normalized != "hold")
        self.btn_resume.setEnabled(active and control_state_normalized == "hold")
        self.btn_end.setEnabled(active)
        self.action_hint_value.setText(
            "Device selection and input signal are locked while the session is active."
            if active
            else "Start a session after device configuration and connection testing are complete."
        )

    def _set_connection_state(self, badge_text: str, detail_text: str, tone: str) -> None:
        self._set_status_badge(self.connection_badge, badge_text, tone)
        self.connection_state_value.setText(detail_text)
        self.connection_summary_value.setText(detail_text)

    @staticmethod
    def _service_tone(service_state: str) -> str:
        normalized = str(service_state or "").strip().lower()
        if normalized == "running":
            return "active"
        if normalized in {"starting", "stopping"}:
            return "progress"
        if normalized in {"failed", "degraded"}:
            return "error"
        if normalized in {"disabled", "stopped"}:
            return "idle"
        return "warn"

    @staticmethod
    def _control_tone(control_state: str) -> str:
        normalized = str(control_state or "").strip().lower()
        if normalized in {"tracking", "resume", "running"}:
            return "active"
        if normalized in {"hold", "paused"}:
            return "warn"
        if normalized in {"fault", "error", "failed"}:
            return "error"
        return "idle"

    @staticmethod
    def _output_tone(output_enabled: Any) -> str:
        return "active" if bool(output_enabled) else "idle"

    def refresh_signal_choices(self) -> None:
        current_value = self.input_signal_combo.currentData()
        self.input_signal_combo.blockSignals(True)
        self.input_signal_combo.clear()
        self.input_signal_combo.addItem("Simulated Device Current", PSU_SIMULATED_SIGNAL_ID)
        for signal_id in self._discover_signal_ids():
            self.input_signal_combo.addItem(signal_id, signal_id)
        if current_value:
            index = self.input_signal_combo.findData(current_value)
            if index >= 0:
                self.input_signal_combo.setCurrentIndex(index)
        self.input_signal_combo.blockSignals(False)

    def _discover_signal_ids(self) -> list[str]:
        signal_ids: set[str] = set()
        parent = self.parent()
        config_editor = getattr(parent, "config_editor", None)
        if config_editor is not None and hasattr(config_editor, "get_full_config"):
            try:
                config = config_editor.get_full_config()
                for item in config.get("signals", []) if isinstance(config, dict) else []:
                    if isinstance(item, dict) and item.get("id"):
                        signal_ids.add(str(item["id"]))
            except Exception:
                logger.debug("Failed loading signal ids from current config", exc_info=True)
        try:
            status_response = send_supervisor_command(COMMAND_STATUS, timeout_s=0.4)
        except SupervisorClientError:
            status_response = {}
        status = status_response.get("status", {}) if isinstance(status_response, dict) else {}
        run_payload = status.get("run") if isinstance(status, dict) else None
        config_path = str(run_payload.get("config_path") or "").strip() if isinstance(run_payload, dict) else ""
        if config_path:
            try:
                cfg = load_system_config(Path(config_path))
                signal_ids.update(str(sig.id) for sig in getattr(cfg, "signals", []) or [])
            except Exception:
                logger.debug("Failed loading run snapshot signal ids from %s", config_path, exc_info=True)
        return sorted(signal_ids)

    def run_or_apply(self) -> None:
        try:
            payload = self._build_session_payload()
        except ValueError as exc:
            detail = str(exc)
            self.message_label.setText(detail)
            self._set_connection_state("ERROR", detail, "error")
            return
        active = self._active_psu_payload()
        try:
            if active is None or str(active.get("state") or "").lower() in {"disabled", "stopped", "failed"}:
                self._reset_history()
                self.message_label.setText("Starting PSU session...")
                QtWidgets.QApplication.processEvents()
                response = send_supervisor_command(COMMAND_START_PSU, payload=payload, timeout_s=6.0)
            else:
                response = send_supervisor_command(
                    COMMAND_PSU_CONTROL,
                    payload={
                        "action": "update",
                        "payload": {
                            "target_current_a": payload["target_current_a"],
                            "ramp_rate_a_per_s": payload["ramp_rate_a_per_s"],
                            "max_output_current_a": payload["max_output_current_a"],
                            "tick_rate_hz": payload["tick_rate_hz"],
                            "output_enabled": payload["output_enabled"],
                            "resume": True,
                        },
                    },
                    timeout_s=1.5,
                )
        except SupervisorClientError as exc:
            self.message_label.setText(f"Supervisor request failed: {exc}")
            return
        if isinstance(response, dict) and isinstance(response.get("device_status"), dict):
            self._store_probe_snapshot(response["device_status"])
        if not response.get("ok"):
            detail = self._describe_error(response.get("error"))
            self._last_connection_error = detail
            self.message_label.setText(detail)
            self._set_connection_state("ERROR", detail, "error")
        else:
            self._last_connection_error = None
            self.message_label.setText("PSU session updated.")
        self._last_status = response.get("status") if isinstance(response, dict) else None
        self._apply_status(self._last_status or {})

    def hold_loop(self) -> None:
        self._send_control({"action": "hold"})

    def resume_loop(self) -> None:
        self._send_control({"action": "resume"})

    def end_session(self) -> None:
        answer = QtWidgets.QMessageBox.question(
            self,
            "End PSU Session",
            "End the current PSU session?",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if answer != QtWidgets.QMessageBox.Yes:
            return
        try:
            response = send_supervisor_command(COMMAND_STOP_PSU, payload={"reason": "ui_stop_psu"}, timeout_s=2.0)
        except SupervisorClientError as exc:
            self.message_label.setText(f"Supervisor request failed: {exc}")
            return
        if not response.get("ok"):
            self.message_label.setText(self._describe_error(response.get("error")))
        else:
            self.message_label.setText("PSU session ended.")
        self._last_status = response.get("status") if isinstance(response, dict) else None
        self._apply_status(self._last_status or {})

    def test_connection(self, *, selected_only: bool) -> None:
        try:
            payload = self._build_devices_payload(selected_only=selected_only)
        except ValueError as exc:
            detail = str(exc)
            self._last_connection_error = detail
            self._set_connection_state("ERROR", detail, "error")
            self._update_connection_monitor()
            return
        self._set_connection_action_busy(True)
        self._set_connection_state(
            "TESTING",
            "Testing selected device..." if selected_only else "Testing all configured devices...",
            "progress",
        )
        try:
            response = send_supervisor_command(
                COMMAND_TEST_PSU_CONNECTION,
                payload=payload,
                timeout_s=4.5,
            )
        except SupervisorClientError as exc:
            detail = f"Request failed: {exc}"
            self._last_connection_error = detail
            self._set_connection_state("ERROR", detail, "error")
            self.message_label.setText(detail)
            return
        finally:
            self._set_connection_action_busy(False)
        device_status = response.get("device_status", {}) if isinstance(response, dict) else {}
        if isinstance(device_status, dict):
            self._store_probe_snapshot(device_status)
        if not response.get("ok"):
            detail = self._describe_error(response.get("error"))
            self._last_connection_error = detail
            self._set_connection_state("ERROR", detail, "error")
            self.message_label.setText(detail)
            return
        self._last_connection_error = None
        self._set_connection_state("READY", self._probe_summary_text(), "active")
        self.message_label.setText("Connection test succeeded.")

    def _send_control(self, payload: dict[str, Any]) -> None:
        try:
            response = send_supervisor_command(COMMAND_PSU_CONTROL, payload=payload, timeout_s=1.0)
        except SupervisorClientError as exc:
            self.message_label.setText(f"Supervisor request failed: {exc}")
            return
        if not response.get("ok"):
            self.message_label.setText(self._describe_error(response.get("error")))
        else:
            self.message_label.setText("PSU command sent.")
        self._last_status = response.get("status") if isinstance(response, dict) else None
        self._apply_status(self._last_status or {})

    def _build_session_payload(self) -> dict[str, Any]:
        signal_id = str(self.input_signal_combo.currentData() or PSU_SIMULATED_SIGNAL_ID)
        target_current_a = float(self.target_spin.value())
        device_payload = self._build_devices_payload(selected_only=False)
        return {
            **device_payload,
            "input_signal_id": signal_id,
            "target_current_a": target_current_a,
            "ramp_rate_a_per_s": float(self.ramp_spin.value()),
            "tick_rate_hz": float(self.tick_rate_spin.value()),
            "output_enabled": bool(self.output_enabled_checkbox.isChecked()),
            "safe_current_a": 0.0,
        }

    def _build_devices_payload(self, *, selected_only: bool) -> dict[str, Any]:
        if not self._device_rows:
            raise ValueError("Add at least one PSU device first.")
        indices = [self._selected_device_index()] if selected_only else list(range(len(self._device_rows)))
        payload_devices: list[dict[str, Any]] = []
        used_ids: set[str] = set()
        for index in indices:
            if index is None:
                raise ValueError("Select a PSU device first.")
            device = self._device_rows[index]
            device_id = str(device.get("device_id") or "").strip()
            if not device_id:
                raise ValueError(f"Device {index + 1} is missing a device ID.")
            if device_id in used_ids:
                raise ValueError(f"Duplicate PSU device ID: {device_id}")
            used_ids.add(device_id)
            device_type = str(device.get("device_type") or "").strip().lower()
            if not device_type:
                raise ValueError(f"Device {device_id} is missing a type.")
            max_output_current_a = float(device.get("max_output_current_a", 0.0))
            if max_output_current_a <= 0.0:
                raise ValueError(f"Device {device_id} must have a positive current limit.")
            options = dict(device.get("device_options") or {})
            if device_type == "sm15":
                host = str(options.get("host") or "").strip()
                if not host:
                    raise ValueError(f"Device {device_id} is missing an SM15 host.")
                voltage_compliance = float(options.get("voltage_compliance_v", 0.0))
                if voltage_compliance <= 0.0:
                    raise ValueError(f"Device {device_id} needs a positive compliance voltage.")
                options = {
                    "host": host,
                    "voltage_compliance_v": voltage_compliance,
                    "timeout_s": float(options.get("timeout_s", 1.0)),
                    "verify_remote": True,
                    "poll_errors_after_write": True,
                    "allow_negative_current": False,
                    **({"watchdog_ms": int(options["watchdog_ms"])} if options.get("watchdog_ms") else {}),
                }
            payload_devices.append(
                {
                    "device_id": device_id,
                    "device_type": device_type,
                    "max_output_current_a": max_output_current_a,
                    "share_weight": 1.0,
                    "device_options": options,
                }
            )
        return {
            "devices": payload_devices,
            "max_output_current_a": sum(float(device["max_output_current_a"]) for device in payload_devices),
        }

    def refresh_status(self) -> None:
        try:
            response = send_supervisor_command(COMMAND_STATUS, timeout_s=0.4)
        except SupervisorClientError as exc:
            self.message_label.setText(f"Supervisor unavailable: {exc}")
            return
        self._last_status = response.get("status") if isinstance(response, dict) else None
        self._apply_status(self._last_status or {})

    def _active_psu_payload(self) -> dict[str, Any] | None:
        status = self._last_status or {}
        grouped = service_payloads_by_kind(status)
        payloads = grouped.get("psu", [])
        return payloads[0] if payloads else None

    def _apply_status(self, status: dict[str, Any]) -> None:
        payload = self._active_psu_payload()
        if payload is None:
            self._live_results_by_id.clear()
            self._set_session_locked(False)
            self._set_status_badge(self.service_state_value, "DISABLED", "idle")
            self._set_status_badge(self.control_state_value, "IDLE", "idle")
            self._set_status_badge(self.output_state_value, "OFF", "idle")
            self._update_tracking_summary(target_current=None, measured_current=None, active=False)
            self.measured_value.setText("-")
            self.commanded_value.setText("-")
            self.feedback_value.setText("-")
            self.reason_value.setText("-")
            self.device_output_value.setText("-")
            self.device_voltage_value.setText("-")
            self.device_power_value.setText("-")
            self.device_mode_value.setText("-")
            self.device_status_value.setText("-")
            if self._last_connection_error:
                self._set_connection_state("ERROR", self._last_connection_error, "error")
            elif self._probe_results_by_id:
                self._set_connection_state("READY", self._probe_summary_text(), "active")
            else:
                self._set_connection_state("NOT TESTED", "Configure one or more devices, then test connectivity.", "idle")
            self._refresh_action_labels(active=False, control_state="idle")
            self._update_connection_monitor()
            self._update_plots()
            return
        service_state = str(payload.get("state") or "unknown").upper()
        service_status = payload.get("status") if isinstance(payload.get("status"), dict) else {}
        service_metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
        control_state = str(service_status.get("control_state") or "IDLE").upper()
        self._set_session_locked(service_state not in {"DISABLED", "STOPPED", "FAILED"})
        self._set_status_badge(self.service_state_value, service_state, self._service_tone(service_state))
        self._set_status_badge(self.control_state_value, control_state, self._control_tone(control_state))
        self._set_status_badge(
            self.output_state_value,
            "ON" if service_status.get("output_enabled") else "OFF",
            self._output_tone(service_status.get("output_enabled")),
        )
        measured_current = service_status.get("measured_current_a")
        command_current = service_status.get("command_current_a")
        device_current = service_status.get("device_current_a", service_metrics.get("current_readback_a"))
        device_voltage = service_status.get("device_voltage_v", service_metrics.get("voltage_readback_v"))
        device_power = service_status.get("device_power_w", service_metrics.get("power_readback_w"))
        device_mode = service_status.get("device_mode", service_metrics.get("device_mode"))
        device_status = service_status.get("device_status", service_metrics.get("device_status"))
        feedback_age = service_status.get("feedback_age_s")
        reason = service_status.get("reason") or payload.get("reason") or service_status.get("failure_reason")
        self._update_tracking_summary(
            target_current=service_status.get("target_current_a"),
            measured_current=measured_current,
            active=True,
        )
        self.measured_value.setText(self._format_number(measured_current, suffix=" A"))
        self.commanded_value.setText(self._format_number(command_current, suffix=" A"))
        self.feedback_value.setText(self._format_number(feedback_age, suffix=" s"))
        self.reason_value.setText(str(reason or "-"))
        self.device_output_value.setText(self._format_number(device_current, suffix=" A"))
        self.device_voltage_value.setText(self._format_number(device_voltage, suffix=" V"))
        self.device_power_value.setText(self._format_number(device_power, suffix=" W"))
        self.device_mode_value.setText(str(device_mode or "-"))
        self.device_status_value.setText(self._format_device_status(device_status))
        self._store_live_snapshot(
            {
                "current_readback_a": device_current,
                "voltage_readback_v": device_voltage,
                "power_readback_w": device_power,
                "mode": device_mode,
                "output_enabled": service_status.get("output_enabled"),
                "status": device_status,
                "device_count": service_status.get("device_count", 1),
            }
        )
        self._set_connection_state("LIVE", self._live_summary_text(service_status), "active")
        active = service_state not in {"DISABLED", "STOPPED", "FAILED"}
        self._refresh_action_labels(active=active, control_state=control_state)
        self._append_history(
            payload=payload,
            target_current=service_status.get("target_current_a"),
            max_output_current=service_status.get("max_output_current_a"),
            command_current=command_current,
            device_current=device_current,
            feedback_current=measured_current,
        )
        self._update_connection_monitor()
        self._update_plots()
        if isinstance(reason, str) and reason:
            self.message_label.setText(reason)

    def _set_session_locked(self, locked: bool) -> None:
        self._session_locked = bool(locked)
        self._refresh_device_editor_enabled()
        self.input_signal_combo.setEnabled(not self._session_locked)
        self.btn_refresh_signals.setEnabled(not self._session_locked)
        self._refresh_connection_buttons()

    def _refresh_connection_buttons(self) -> None:
        has_devices = bool(self._device_rows)
        has_selection = self._selected_device_index() is not None
        enabled = not self._session_locked and not self._connection_busy
        self.btn_test_selected.setEnabled(enabled and has_selection)
        self.btn_test_all.setEnabled(enabled and has_devices)

    def _set_connection_action_busy(self, busy: bool) -> None:
        self._connection_busy = bool(busy)
        self.btn_test_selected.setText("Testing..." if busy else "Test Selected")
        self.btn_test_all.setText("Testing..." if busy else "Test All")
        self._refresh_connection_buttons()
        if busy:
            QtWidgets.QApplication.processEvents()

    def _store_probe_snapshot(self, snapshot: dict[str, Any]) -> None:
        for row in self._extract_device_rows(snapshot):
            self._probe_results_by_id[str(row.get("device_id") or "")] = row
        self._update_connection_monitor()

    def _store_live_snapshot(self, snapshot: dict[str, Any]) -> None:
        self._live_results_by_id.clear()
        for row in self._extract_device_rows(snapshot):
            self._live_results_by_id[str(row.get("device_id") or "")] = row

    def _compose_device_monitor_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for device in self._device_rows:
            device_id = str(device.get("device_id") or "")
            probe_row = self._probe_results_by_id.get(device_id, {})
            live_row = self._live_results_by_id.get(device_id, {})
            rows.append(
                {
                    "device_id": device_id or "-",
                    "device_type": str(device.get("device_type") or "simulated_sm15"),
                    "host": str((device.get("device_options") or {}).get("host") or "").strip(),
                    "configured_limit_a": float(device.get("max_output_current_a", 0.0)),
                    "ok": probe_row.get("ok"),
                    "mode": live_row.get("mode", probe_row.get("mode")),
                    "output_enabled": live_row.get("output_enabled", probe_row.get("output_enabled")),
                    "current_readback_a": live_row.get("current_readback_a", probe_row.get("current_readback_a")),
                    "voltage_readback_v": live_row.get("voltage_readback_v", probe_row.get("voltage_readback_v")),
                    "power_readback_w": live_row.get("power_readback_w", probe_row.get("power_readback_w")),
                    "message": live_row.get("message") or probe_row.get("message"),
                    "status": live_row.get("status", probe_row.get("status")),
                    "state": "LIVE" if live_row else ("READY" if probe_row.get("ok") else ("ERROR" if probe_row else "NOT TESTED")),
                }
            )
        return rows

    def _update_connection_monitor(self) -> None:
        rows = self._compose_device_monitor_rows()
        self.device_summary_value.setText(self._configured_devices_summary())
        self._refresh_device_table(select_index=self._selected_device_index())
        self._update_selected_device_status()

    def _update_selected_device_status(self) -> None:
        index = self._selected_device_index()
        if index is None or index >= len(self._device_rows):
            self.selected_device_value.setText("-")
            self.selected_device_state_value.setText("-")
            self.selected_device_mode_value.setText("-")
            self.selected_device_current_value.setText("-")
            self.selected_device_message_value.setText("No device selected.")
            return
        row = self._compose_device_monitor_rows()[index]
        subtitle = DEVICE_TYPE_LABELS.get(str(row.get("device_type") or ""), str(row.get("device_type") or "-"))
        if row.get("host"):
            subtitle = f"{subtitle} | {row['host']}"
        self.selected_device_value.setText(f"{row.get('device_id') or '-'} | {subtitle}")
        self.selected_device_state_value.setText(str(row.get("state") or "-"))
        self.selected_device_mode_value.setText(str(row.get("mode") or "-"))
        self.selected_device_current_value.setText(self._format_number(row.get("current_readback_a"), suffix=" A"))
        self.selected_device_message_value.setText(str(row.get("message") or "No measurement yet."))

    def _configured_devices_summary(self) -> str:
        if not self._device_rows:
            return "No devices configured."
        capacity = sum(float(device.get("max_output_current_a", 0.0)) for device in self._device_rows)
        return f"{len(self._device_rows)} configured device(s), total capacity {self._format_number(capacity, suffix=' A')}."

    def _update_capacity_summary(self) -> None:
        capacity = sum(float(device.get("max_output_current_a", 0.0)) for device in self._device_rows)
        if capacity > 0.0:
            self.max_output_spin.setMaximum(capacity)
            if float(self.max_output_spin.value()) > capacity:
                self.max_output_spin.setValue(capacity)
            self.capacity_summary_value.setText(
                f"Configured capacity: {self._format_number(capacity, suffix=' A')} total across {len(self._device_rows)} device(s)."
            )
        else:
            self.max_output_spin.setMaximum(999999.0)
            self.capacity_summary_value.setText("Configured capacity: no active devices.")

    def _format_number(self, value: Any, *, suffix: str = "") -> str:
        if value is None:
            return "-"
        try:
            return f"{float(value):.3f}{suffix}"
        except (TypeError, ValueError):
            return str(value)

    def _append_history(
        self,
        *,
        payload: dict[str, Any],
        target_current: Any,
        max_output_current: Any,
        command_current: Any,
        device_current: Any,
        feedback_current: Any,
    ) -> None:
        timestamp_s = payload.get("timestamp_s")
        try:
            timestamp = float(timestamp_s)
        except (TypeError, ValueError):
            return
        if self._history_started_s is None:
            self._history_started_s = timestamp
        rel_t = max(0.0, timestamp - self._history_started_s)
        if self._history_t_s and abs(self._history_t_s[-1] - rel_t) < 1e-6:
            return
        self._history_t_s.append(rel_t)
        self._history_target_a.append(self._coerce_float(target_current))
        self._history_max_a.append(abs(self._coerce_float(max_output_current)))
        self._history_command_a.append(self._coerce_float(command_current))
        self._history_device_a.append(self._coerce_float(device_current))
        self._history_feedback_a.append(self._coerce_float(feedback_current))

    def _update_plots(self) -> None:
        x = list(self._history_t_s)
        y_max = list(self._history_max_a)
        y_min = [-value for value in y_max]
        self.loop_target_curve.setData(x, list(self._history_target_a))
        self.loop_command_curve.setData(x, list(self._history_command_a))
        self.loop_feedback_curve.setData(x, list(self._history_feedback_a))
        self.loop_max_curve.setData(x, y_max)
        self.loop_min_curve.setData(x, y_min)
        self.loop_device_curve.setData(x, list(self._history_device_a))

    def _coerce_float(self, value: Any) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    def _format_device_status(self, status: Any) -> str:
        if not isinstance(status, dict):
            return str(status or "-")
        devices = status.get("devices")
        if isinstance(devices, list) and devices:
            parts: list[str] = []
            for item in devices:
                if not isinstance(item, dict):
                    continue
                device_id = str(item.get("device_id") or "?")
                mode = str(item.get("mode") or "-")
                current = self._format_number(item.get("current_readback_a"), suffix=" A")
                parts.append(f"{device_id}:{mode}:{current}")
            return " | ".join(parts) if parts else str(status)
        return str(status)

    def _extract_device_rows(self, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
        devices = snapshot.get("devices")
        if isinstance(devices, list):
            return [item for item in devices if isinstance(item, dict)]
        status = snapshot.get("status")
        if isinstance(status, dict):
            nested = status.get("devices")
            if isinstance(nested, list):
                return [item for item in nested if isinstance(item, dict)]
        if snapshot:
            return [
                {
                    "device_id": str(snapshot.get("device_id") or "psu-1"),
                    "host": snapshot.get("host"),
                    "ok": snapshot.get("status", {}).get("probe_ok", True) if isinstance(snapshot.get("status"), dict) else True,
                    "mode": snapshot.get("mode"),
                    "output_enabled": snapshot.get("output_enabled"),
                    "current_readback_a": snapshot.get("current_readback_a"),
                    "voltage_readback_v": snapshot.get("voltage_readback_v"),
                    "power_readback_w": snapshot.get("power_readback_w"),
                    "message": snapshot.get("message") or self._format_device_status(snapshot.get("status")),
                    "status": snapshot.get("status"),
                }
            ]
        return []

    def _update_tracking_summary(
        self,
        *,
        target_current: Any,
        measured_current: Any,
        active: bool,
    ) -> None:
        if not active:
            self.target_focus_value.setText("-")
            self.target_focus_meta.setText("Requested current.")
            self.measured_focus_value.setText("-")
            self.measured_focus_meta.setText("Live feedback signal.")
            self.error_summary_value.setText("Error: -")
            return
        target = self._coerce_float(target_current)
        measured = self._coerce_float(measured_current)
        delta = target - measured
        self.target_focus_value.setText(self._format_number(target, suffix=" A"))
        self.target_focus_meta.setText("Operator setpoint.")
        self.measured_focus_value.setText(self._format_number(measured, suffix=" A"))
        self.measured_focus_meta.setText("Selected feedback signal.")
        self.error_summary_value.setText(f"Error: {self._format_number(delta, suffix=' A')}")

    def _live_summary_text(self, service_status: dict[str, Any]) -> str:
        device_count = int(service_status.get("device_count", max(len(self._device_rows), 1)) or 1)
        output_text = "ON" if service_status.get("output_enabled") else "OFF"
        mode = str(service_status.get("device_mode") or "-")
        return f"Session active on {device_count} device(s) | mode {mode} | output {output_text}."

    def _probe_summary_text(self) -> str:
        rows = self._compose_device_monitor_rows()
        if not rows:
            return "No devices configured."
        ready = sum(1 for row in rows if row.get("ok"))
        failed = sum(1 for row in rows if row.get("state") == "ERROR")
        untested = sum(1 for row in rows if row.get("state") == "NOT TESTED")
        parts = [f"{ready}/{len(rows)} ready"]
        if failed:
            parts.append(f"{failed} failed")
        if untested:
            parts.append(f"{untested} untested")
        return ", ".join(parts) + "."

    def _reset_history(self) -> None:
        self._history_started_s = None
        self._history_t_s.clear()
        self._history_target_a.clear()
        self._history_max_a.clear()
        self._history_command_a.clear()
        self._history_device_a.clear()
        self._history_feedback_a.clear()

    def _describe_error(self, error: Any) -> str:
        text = str(error or "Unknown PSU error")
        if text.startswith("unknown_command:"):
            return (
                f"{text}. The supervisor is likely still running an older process image. "
                "Restart the supervisor once, then retry."
            )
        if text.startswith("psu_connection_failed:"):
            return text[len("psu_connection_failed:") :].strip() or "PSU connection failed."
        if text.startswith("invalid_psu_request:"):
            return text[len("invalid_psu_request:") :].strip() or text
        if text.startswith("psu_start_failed:"):
            return text[len("psu_start_failed:") :].strip() or "Failed to start PSU service."
        return text
