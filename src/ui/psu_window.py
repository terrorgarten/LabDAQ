from __future__ import annotations

from collections import deque
import logging
from pathlib import Path
import time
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
from src.ui.common_controls import FormattedDoubleSpinBox
from src.ui.psu_status_model import derive_connection_presentation
from src.ui.theme import COLORS

logger = logging.getLogger(__name__)

DEVICE_TYPE_LABELS = {
    "simulated_sm15": "Simulated SM15",
    "sm15": "SM15",
}

DETAIL_STYLE = f"color: {COLORS['text_secondary']};"
LARGE_VALUE_STYLE = f"color: {COLORS['text_primary']}; font-size: 22pt; font-weight: 700;"
CARD_TITLE_STYLE = f"color: {COLORS['text_secondary']}; font-size: 9pt; font-weight: 600;"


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

        self._session_locked = False
        self._last_status: dict[str, Any] | None = None
        self._last_connection_error: str | None = None
        self._supervisor_error: str | None = None
        self._device_connected = False
        self._connection_busy = False
        self._syncing_output_checkbox = False
        self._notice_text: str | None = None
        self._notice_expires_at_s = 0.0
        self._spinbox_pending_apply = False
        self._session_was_active = False
        self._history_started_s: float | None = None
        self._history_t_s: deque[float] = deque(maxlen=900)
        self._history_target_a: deque[float] = deque(maxlen=900)
        self._history_max_a: deque[float] = deque(maxlen=900)
        self._history_command_a: deque[float] = deque(maxlen=900)
        self._history_device_a: deque[float] = deque(maxlen=900)
        self._history_feedback_a: deque[float] = deque(maxlen=900)
        self._comm_log_seen_len: int = 0

        self._setup_ui()
        self._poll_timer = QtCore.QTimer(self)
        self._poll_timer.setInterval(250)
        self._poll_timer.timeout.connect(self.refresh_status)
        self._poll_timer.start()
        self.refresh_signal_choices()
        self.refresh_status()

    def _setup_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        self._setup_status_bar(root)

        self.pages = QtWidgets.QStackedWidget()
        root.addWidget(self.pages, 1)

        self._setup_setup_page()
        self._setup_monitor_page()
        self._setup_comm_log(root)

        self.message_label = QtWidgets.QLabel("Ready.")
        self.message_label.setWordWrap(True)
        self.message_label.setStyleSheet(DETAIL_STYLE)
        root.addWidget(self.message_label)

    def _setup_status_bar(self, root: QtWidgets.QVBoxLayout) -> None:
        top = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(top)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.service_state_value = self._create_status_badge("DISABLED")
        self.control_state_value = self._create_status_badge("IDLE")
        self.output_state_value = self._create_status_badge("OFF", minimum_width=84)
        self.connection_badge = self._create_status_badge("NOT CONNECTED", minimum_width=140)

        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        for label_text, value_label in (
            ("Service", self.service_state_value),
            ("Control", self.control_state_value),
            ("Output", self.output_state_value),
            ("Connection", self.connection_badge),
        ):
            title = QtWidgets.QLabel(label_text)
            title.setStyleSheet(f"font-weight: 600; color: {COLORS['text_primary']};")
            row.addWidget(title)
            row.addWidget(value_label, 0, QtCore.Qt.AlignLeft)
        row.addStretch(1)
        layout.addLayout(row)

        self.connection_state_value = QtWidgets.QLabel("Configure PSU device and session settings.")
        self.connection_state_value.setWordWrap(True)
        self.connection_state_value.setStyleSheet(DETAIL_STYLE)
        self.connection_state_value.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(self.connection_state_value)
        root.addWidget(top)

    def _setup_setup_page(self) -> None:
        page = QtWidgets.QWidget()
        page_layout = QtWidgets.QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(12)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(12)

        device_group = QtWidgets.QGroupBox("Device")
        device_form = QtWidgets.QFormLayout(device_group)
        device_form.setLabelAlignment(QtCore.Qt.AlignRight)
        device_form.setHorizontalSpacing(12)
        device_form.setVerticalSpacing(8)

        self.device_type_combo = QtWidgets.QComboBox()
        self.device_type_combo.addItem("SM15", "sm15")
        self.device_type_combo.addItem("Simulated SM15", "simulated_sm15")
        self.device_type_combo.currentIndexChanged.connect(self._sync_device_field_visibility)

        self.device_address_edit = QtWidgets.QLineEdit("192.168.0.50")
        self.device_port_spin = QtWidgets.QSpinBox()
        self.device_port_spin.setRange(1, 65535)
        self.device_port_spin.setValue(8462)
        self.device_voltage_spin = self._make_spinbox(
            decimals=3, minimum=0.001, maximum=999999.0, value=15.0, single_step=0.5, suffix=" V"
        )
        self.device_current_limit_spin = self._make_spinbox(
            decimals=3, minimum=0.001, maximum=999999.0, value=400.0, single_step=5.0, suffix=" A"
        )
        self.device_watchdog_spin = QtWidgets.QSpinBox()
        self.device_watchdog_spin.setRange(0, 10000)
        self.device_watchdog_spin.setValue(1000)
        self.device_watchdog_spin.setSuffix(" ms")
        self.device_timeout_spin = self._make_spinbox(
            decimals=2, minimum=0.1, maximum=60.0, value=2.0, single_step=0.1, suffix=" s"
        )

        device_form.addRow("Type", self.device_type_combo)
        device_form.addRow("Address", self.device_address_edit)
        device_form.addRow("Port", self.device_port_spin)
        device_form.addRow("V Compliance", self.device_voltage_spin)
        device_form.addRow("Current Limit", self.device_current_limit_spin)
        device_form.addRow("Watchdog", self.device_watchdog_spin)
        device_form.addRow("Timeout", self.device_timeout_spin)

        self.device_hint_label = QtWidgets.QLabel()
        self.device_hint_label.setStyleSheet(DETAIL_STYLE)
        self.device_hint_label.setWordWrap(True)
        device_form.addRow(self.device_hint_label)

        session_group = QtWidgets.QGroupBox("Session")
        session_form = QtWidgets.QFormLayout(session_group)
        session_form.setLabelAlignment(QtCore.Qt.AlignRight)
        session_form.setHorizontalSpacing(12)
        session_form.setVerticalSpacing(8)

        self.input_signal_combo = QtWidgets.QComboBox()
        self.input_signal_combo.setMinimumWidth(260)
        self.btn_refresh_signals = QtWidgets.QPushButton("Refresh")
        self.btn_refresh_signals.clicked.connect(self.refresh_signal_choices)
        signal_row = QtWidgets.QHBoxLayout()
        signal_row.setContentsMargins(0, 0, 0, 0)
        signal_row.setSpacing(8)
        signal_row.addWidget(self.input_signal_combo, 1)
        signal_row.addWidget(self.btn_refresh_signals)
        signal_widget = QtWidgets.QWidget()
        signal_widget.setLayout(signal_row)

        self.target_spin = self._make_spinbox(
            decimals=3, minimum=-999999.0, maximum=999999.0, value=25.0, single_step=1.0, suffix=" A"
        )
        self.ramp_spin = self._make_spinbox(
            decimals=3, minimum=0.001, maximum=999999.0, value=5.0, single_step=0.5, suffix=" A/s"
        )
        self.tick_rate_spin = self._make_spinbox(
            decimals=2, minimum=0.5, maximum=200.0, value=10.0, single_step=0.5, suffix=" Hz"
        )

        session_form.addRow("Input", signal_widget)
        session_form.addRow("Setpoint", self.target_spin)
        session_form.addRow("Ramp Rate", self.ramp_spin)
        session_form.addRow("Tick Rate", self.tick_rate_spin)

        buttons = QtWidgets.QHBoxLayout()
        buttons.setSpacing(8)
        self.btn_connect = QtWidgets.QPushButton("Connect")
        self.btn_connect.clicked.connect(self.connect_device)
        self.btn_start = QtWidgets.QPushButton("Start Session")
        self.btn_start.setProperty("class", "success")
        self.btn_start.clicked.connect(self._start_session)
        buttons.addWidget(self.btn_connect)
        buttons.addWidget(self.btn_start)
        buttons.addStretch(1)
        session_form.addRow(buttons)

        row.addWidget(device_group, 1)
        row.addWidget(session_group, 1)
        page_layout.addLayout(row)

        note = QtWidgets.QLabel(
            "Current limit is the total available output current. In M/S mode, the device-reported max reflects chained capacity."
        )
        note.setWordWrap(True)
        note.setStyleSheet(DETAIL_STYLE)
        page_layout.addWidget(note)
        page_layout.addStretch(1)

        self.pages.addWidget(page)
        self._sync_device_field_visibility()
        self._wire_setup_change_invalidation()
        self._update_start_button_enabled()

    def _setup_monitor_page(self) -> None:
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        self.error_banner = QtWidgets.QFrame()
        self.error_banner.setVisible(False)
        banner_layout = QtWidgets.QHBoxLayout(self.error_banner)
        banner_layout.setContentsMargins(10, 8, 10, 8)
        self.error_banner_label = QtWidgets.QLabel("")
        self.error_banner_label.setWordWrap(True)
        self.error_banner_label.setStyleSheet("font-weight: 700;")
        banner_layout.addWidget(self.error_banner_label)
        layout.addWidget(self.error_banner)

        cards = QtWidgets.QHBoxLayout()
        cards.setSpacing(12)
        self.card_setpoint = self._create_value_card("Setpoint")
        self.card_measured = self._create_value_card("Measured")
        self.card_error = self._create_value_card("Error")
        cards.addWidget(self.card_setpoint[0], 1)
        cards.addWidget(self.card_measured[0], 1)
        cards.addWidget(self.card_error[0], 1)
        layout.addLayout(cards)

        inline = QtWidgets.QHBoxLayout()
        inline.setSpacing(8)
        self.monitor_setpoint_spin = self._make_spinbox(
            decimals=3, minimum=-999999.0, maximum=999999.0, value=25.0, single_step=1.0, suffix=" A"
        )
        self.monitor_rate_spin = self._make_spinbox(
            decimals=3, minimum=0.001, maximum=999999.0, value=5.0, single_step=0.5, suffix=" A/s"
        )
        self.btn_apply = QtWidgets.QPushButton("Apply")
        self.btn_apply.clicked.connect(self.apply_live_update)
        self.monitor_setpoint_spin.valueChanged.connect(self._on_monitor_spinbox_user_changed)
        self.monitor_rate_spin.valueChanged.connect(self._on_monitor_spinbox_user_changed)
        inline.addWidget(QtWidgets.QLabel("Setpoint"))
        inline.addWidget(self.monitor_setpoint_spin)
        inline.addSpacing(8)
        inline.addWidget(QtWidgets.QLabel("Rate"))
        inline.addWidget(self.monitor_rate_spin)
        inline.addSpacing(8)
        inline.addWidget(self.btn_apply)
        inline.addStretch(1)
        layout.addLayout(inline)

        controls = QtWidgets.QHBoxLayout()
        controls.setSpacing(8)
        self.output_enabled_checkbox = QtWidgets.QCheckBox("Enable output")
        self.output_enabled_checkbox.setChecked(False)
        self.output_enabled_checkbox.toggled.connect(self._on_output_enabled_toggled)
        self.btn_hold = QtWidgets.QPushButton("Hold")
        self.btn_hold.clicked.connect(self.hold_loop)
        self.btn_resume = QtWidgets.QPushButton("Resume")
        self.btn_resume.clicked.connect(self.resume_loop)
        self.btn_end = QtWidgets.QPushButton("End Session")
        self.btn_end.setProperty("class", "danger")
        self.btn_end.clicked.connect(self.end_session)
        controls.addWidget(self.output_enabled_checkbox)
        controls.addSpacing(8)
        controls.addWidget(self.btn_hold)
        controls.addWidget(self.btn_resume)
        controls.addStretch(1)
        controls.addWidget(self.btn_end)
        layout.addLayout(controls)

        self.main_plot = pg.PlotWidget()
        style_plot_widget(self.main_plot, title="PSU Tracking", x_label="Time [s]", y_label="Current [A]", min_height=280)
        self.main_plot.setMouseEnabled(x=True, y=False)
        self.main_plot.hideButtons()
        self.main_plot.getPlotItem().setMenuEnabled(False)
        self.main_plot.addLegend(offset=(8, 8))
        self.curve_target = self.main_plot.plot(
            pen=pg.mkPen(LIVE_CURVE_PALETTE[2], width=2, style=QtCore.Qt.DashLine), name="Setpoint"
        )
        self.curve_command = self.main_plot.plot(pen=pg.mkPen(LIVE_CURVE_PALETTE[0], width=2), name="Command")
        self.curve_feedback = self.main_plot.plot(pen=pg.mkPen(LIVE_CURVE_PALETTE[1], width=2), name="Feedback")
        self.curve_device = self.main_plot.plot(pen=pg.mkPen(LIVE_CURVE_PALETTE[3], width=2), name="Device")
        self.curve_max = self.main_plot.plot(
            pen=pg.mkPen(COLORS["text_secondary"], width=1, style=QtCore.Qt.DotLine), name="+Limit"
        )
        self.curve_min = self.main_plot.plot(
            pen=pg.mkPen(COLORS["text_secondary"], width=1, style=QtCore.Qt.DotLine), name="-Limit"
        )
        layout.addWidget(self.main_plot, 1)

        self.details_group = QtWidgets.QGroupBox("Device Details")
        self.details_group.setCheckable(True)
        self.details_group.setChecked(False)
        self.details_form = QtWidgets.QFormLayout(self.details_group)
        self.details_form.setLabelAlignment(QtCore.Qt.AlignRight)
        self.details_mode = QtWidgets.QLabel("-")
        self.details_metrics = QtWidgets.QLabel("-")
        self.details_identity = QtWidgets.QLabel("-")
        for label in (self.details_mode, self.details_metrics, self.details_identity):
            label.setStyleSheet(DETAIL_STYLE)
            label.setWordWrap(True)
            label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.details_form.addRow("Mode", self.details_mode)
        self.details_form.addRow("Metrics", self.details_metrics)
        self.details_form.addRow("Identity", self.details_identity)
        self.details_group.toggled.connect(self._toggle_details_visibility)
        layout.addWidget(self.details_group)

        self.pages.addWidget(page)
        self._toggle_details_visibility(False)

    def _setup_comm_log(self, root: QtWidgets.QVBoxLayout) -> None:
        self.comm_log_group = QtWidgets.QGroupBox("SCPI Communication Log")
        self.comm_log_group.setCheckable(True)
        self.comm_log_group.setChecked(False)
        comm_log_layout = QtWidgets.QVBoxLayout(self.comm_log_group)
        comm_log_layout.setContentsMargins(6, 6, 6, 6)
        comm_log_layout.setSpacing(4)
        self.comm_log_text = QtWidgets.QTextEdit()
        self.comm_log_text.setReadOnly(True)
        self.comm_log_text.document().setMaximumBlockCount(500)
        self.comm_log_text.setFixedHeight(160)
        self.comm_log_text.setStyleSheet(
            "font-family: monospace; font-size: 9pt; "
            f"background: #0D1117; color: {COLORS['text_primary']}; border: none;"
        )
        btn_clear_log = QtWidgets.QPushButton("Clear")
        btn_clear_log.setFixedWidth(64)
        btn_clear_log.clicked.connect(self._clear_comm_log)
        comm_log_header = QtWidgets.QHBoxLayout()
        comm_log_header.setContentsMargins(0, 0, 0, 0)
        comm_log_header.addStretch(1)
        comm_log_header.addWidget(btn_clear_log)
        comm_log_layout.addLayout(comm_log_header)
        comm_log_layout.addWidget(self.comm_log_text)
        self.comm_log_group.toggled.connect(self.comm_log_text.setVisible)
        root.addWidget(self.comm_log_group)
        self.comm_log_text.setVisible(False)

    def _clear_comm_log(self) -> None:
        self.comm_log_text.clear()
        self._comm_log_seen_len = 0

    def _show_probe_comm_log(self, response: Any) -> None:
        """Extract and display the SCPI comm log from a probe/connection response.
        Resets the seen-length cursor so the probe log is shown from the beginning."""
        if not isinstance(response, dict):
            return
        device_status = response.get("device_status")
        if isinstance(device_status, dict):
            devices = device_status.get("devices")
            if isinstance(devices, list) and devices:
                status = devices[0].get("status") if isinstance(devices[0], dict) else {}
            else:
                status = device_status
        else:
            status = {}
        if not isinstance(status, dict):
            return
        self._comm_log_seen_len = 0
        self._update_comm_log(status)
        if not self.comm_log_group.isChecked():
            self.comm_log_group.setChecked(True)

    def _toggle_details_visibility(self, expanded: bool) -> None:
        for index in range(self.details_form.rowCount()):
            field = self.details_form.itemAt(index, QtWidgets.QFormLayout.FieldRole)
            label = self.details_form.itemAt(index, QtWidgets.QFormLayout.LabelRole)
            if field is not None and field.widget() is not None:
                field.widget().setVisible(bool(expanded))
            if label is not None and label.widget() is not None:
                label.widget().setVisible(bool(expanded))

    def _create_value_card(self, title: str) -> tuple[QtWidgets.QFrame, QtWidgets.QLabel]:
        frame = QtWidgets.QFrame()
        frame.setFrameShape(QtWidgets.QFrame.StyledPanel)
        layout = QtWidgets.QVBoxLayout(frame)
        layout.setContentsMargins(10, 8, 10, 8)
        title_label = QtWidgets.QLabel(title)
        title_label.setStyleSheet(CARD_TITLE_STYLE)
        value_label = QtWidgets.QLabel("-")
        value_label.setStyleSheet(LARGE_VALUE_STYLE)
        value_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(title_label)
        layout.addWidget(value_label)
        return frame, value_label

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

    def _create_status_badge(self, text: str, *, minimum_width: int = 110) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(str(text))
        label.setMinimumWidth(minimum_width)
        label.setAlignment(QtCore.Qt.AlignCenter)
        label.setStyleSheet(self._BADGE_STYLES["idle"])
        return label

    def _set_status_badge(self, label: QtWidgets.QLabel, text: str, tone: str) -> None:
        label.setText(str(text))
        label.setStyleSheet(self._BADGE_STYLES.get(str(tone or "idle").lower(), self._BADGE_STYLES["idle"]))

    def _sync_device_field_visibility(self) -> None:
        is_sm15 = str(self.device_type_combo.currentData() or "").strip().lower() == "sm15"
        for widget in (
            self.device_address_edit,
            self.device_port_spin,
            self.device_voltage_spin,
            self.device_watchdog_spin,
            self.device_timeout_spin,
        ):
            widget.setEnabled(is_sm15)
        self.device_hint_label.setText(
            "SM15 uses address, port, compliance, watchdog and timeout settings."
            if is_sm15
            else "Simulated SM15 uses the configured current limit only."
        )

    def _supervisor_timeout_budget_s(self) -> float:
        device_type = str(self.device_type_combo.currentData() or "").strip().lower()
        if device_type != "sm15":
            return 6.0
        device_timeout_s = max(0.1, float(self.device_timeout_spin.value()))
        # SM15 connection preflight performs multiple sequential commands.
        return max(6.0, min(90.0, 2.0 + (8.0 * device_timeout_s)))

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
        if normalized in {"fault", "error", "failed", "safe_level"}:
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
                if isinstance(config, dict):
                    for item in config.get("signals", []):
                        if isinstance(item, dict) and item.get("id"):
                            signal_ids.add(str(item["id"]))
                    for plugin in config.get("plugins", {}).get("global_plugins", []):
                        if isinstance(plugin, dict):
                            for output in plugin.get("outputs", []):
                                if isinstance(output, dict) and output.get("id"):
                                    signal_ids.add(str(output["id"]))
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
                for plugin_cfg in getattr(getattr(cfg, "plugins", None), "global_plugins", []) or []:
                    for output in getattr(plugin_cfg, "outputs", []) or []:
                        if getattr(output, "id", None):
                            signal_ids.add(str(output.id))
            except Exception:
                logger.debug("Failed loading run snapshot signal ids from %s", config_path, exc_info=True)
        return sorted(signal_ids)

    def _build_devices_payload(self) -> dict[str, Any]:
        device_type = str(self.device_type_combo.currentData() or "sm15").strip().lower()
        max_output_current_a = float(self.device_current_limit_spin.value())
        if max_output_current_a <= 0.0:
            raise ValueError("Device current limit must be positive.")

        options: dict[str, Any] = {}
        if device_type == "sm15":
            address = str(self.device_address_edit.text() or "").strip()
            if not address:
                raise ValueError("SM15 address cannot be empty.")
            voltage_compliance_v = float(self.device_voltage_spin.value())
            if voltage_compliance_v <= 0.0:
                raise ValueError("Compliance voltage must be positive.")
            options = {
                "host": address,
                "port": int(self.device_port_spin.value()),
                "voltage_compliance_v": voltage_compliance_v,
                "timeout_s": float(self.device_timeout_spin.value()),
                "verify_remote": False,
                "poll_errors_after_write": False,
                "allow_negative_current": False,
            }
            watchdog = int(self.device_watchdog_spin.value())
            if watchdog > 0:
                options["watchdog_ms"] = watchdog
        return {
            "devices": [
                {
                    "device_id": "psu-1",
                    "device_type": device_type,
                    "max_output_current_a": max_output_current_a,
                    "share_weight": 1.0,
                    "device_options": options,
                }
            ],
            "max_output_current_a": max_output_current_a,
        }

    def _build_session_payload(self) -> dict[str, Any]:
        signal_id = str(self.input_signal_combo.currentData() or PSU_SIMULATED_SIGNAL_ID)
        device_payload = self._build_devices_payload()
        return {
            **device_payload,
            "input_signal_id": signal_id,
            "target_current_a": float(self.target_spin.value()),
            "ramp_rate_a_per_s": float(self.ramp_spin.value()),
            "tick_rate_hz": float(self.tick_rate_spin.value()),
            "output_enabled": bool(self.output_enabled_checkbox.isChecked()),
            "safe_current_a": 0.0,
        }

    def run_or_apply(self) -> None:
        active = self._active_psu_payload()
        if active is None or str(active.get("state") or "").lower() in {"disabled", "stopped", "failed"}:
            self._start_session()
            return
        self.apply_live_update()

    def _is_session_active(self) -> bool:
        payload = self._active_psu_payload()
        if payload is None:
            return False
        return str(payload.get("state") or "").strip().lower() not in {"disabled", "stopped", "failed"}

    def apply_live_update(self) -> None:
        if not self._is_session_active():
            self._push_notice("No active PSU session. Start a session first.", duration_s=4.0)
            self._refresh_connection_feedback()
            return
        target = float(self.monitor_setpoint_spin.value())
        rate = float(self.monitor_rate_spin.value())
        # Sync setup-page spinboxes without triggering setup-change invalidation
        self.target_spin.blockSignals(True)
        self.target_spin.setValue(target)
        self.target_spin.blockSignals(False)
        self.ramp_spin.blockSignals(True)
        self.ramp_spin.setValue(rate)
        self.ramp_spin.blockSignals(False)
        # Allow the next poll (or this command's response) to sync spinboxes with
        # server-confirmed values.
        self._spinbox_pending_apply = False
        self._send_control(
            {
                "action": "update",
                "payload": {
                    "target_current_a": target,
                    "ramp_rate_a_per_s": rate,
                    "output_enabled": bool(self.output_enabled_checkbox.isChecked()),
                },
            }
        )

    def hold_loop(self) -> None:
        if not self._is_session_active():
            self._push_notice("No active PSU session to hold.", duration_s=4.0)
            self._refresh_connection_feedback()
            return
        self._send_control({"action": "hold"})

    def resume_loop(self) -> None:
        if not self._is_session_active():
            self._push_notice("No active PSU session to resume.", duration_s=4.0)
            self._refresh_connection_feedback()
            return
        self._send_control({"action": "resume"})

    def end_session(self) -> None:
        if not self._is_session_active():
            self._push_notice("No active PSU session to end.", duration_s=4.0)
            self._refresh_connection_feedback()
            return
        self._push_notice("Stopping PSU session...", duration_s=2.0)
        try:
            response = send_supervisor_command(
                COMMAND_STOP_PSU,
                payload={"reason": "operator_stop"},
                timeout_s=2.0,
            )
        except SupervisorClientError as exc:
            detail = f"Supervisor request failed: {exc}"
            self._last_connection_error = detail
            self._push_notice(detail, duration_s=6.0)
            self._refresh_connection_feedback()
            return
        if not response.get("ok"):
            self._push_notice(self._describe_error(response.get("error")), duration_s=6.0)
        else:
            self._push_notice("Session ended.", duration_s=3.0)
            self._reset_history()
        self._last_status = response.get("status") if isinstance(response, dict) else None
        self._apply_status(self._last_status or {})

    def _on_output_enabled_toggled(self, enabled: bool) -> None:
        if self._syncing_output_checkbox:
            return
        if not self._is_session_active():
            return
        self._send_control({"action": "set_output", "payload": {"output_enabled": bool(enabled)}})

    def _on_monitor_spinbox_user_changed(self, _: float = 0.0) -> None:
        """Mark monitor spinboxes as having unsaved user edits so polls don't overwrite them."""
        self._spinbox_pending_apply = True

    def _set_monitor_spinbox_value(self, spin: QtWidgets.QDoubleSpinBox, value: float) -> None:
        """Set a monitor spinbox value without triggering the user-modified flag."""
        spin.blockSignals(True)
        spin.setValue(value)
        spin.blockSignals(False)

    def _wire_setup_change_invalidation(self) -> None:
        self.device_type_combo.currentIndexChanged.connect(self._on_setup_changed)
        self.device_address_edit.textChanged.connect(self._on_setup_changed)
        self.device_port_spin.valueChanged.connect(self._on_setup_changed)
        self.device_voltage_spin.valueChanged.connect(self._on_setup_changed)
        self.device_current_limit_spin.valueChanged.connect(self._on_setup_changed)
        self.device_watchdog_spin.valueChanged.connect(self._on_setup_changed)
        self.device_timeout_spin.valueChanged.connect(self._on_setup_changed)
        self.input_signal_combo.currentIndexChanged.connect(self._on_setup_changed)
        self.target_spin.valueChanged.connect(self._on_setup_changed)
        self.ramp_spin.valueChanged.connect(self._on_setup_changed)
        self.tick_rate_spin.valueChanged.connect(self._on_setup_changed)

    def _send_control(self, payload: dict[str, Any]) -> None:
        try:
            response = send_supervisor_command(COMMAND_PSU_CONTROL, payload=payload, timeout_s=1.0)
        except SupervisorClientError as exc:
            detail = f"Supervisor request failed: {exc}"
            self._last_connection_error = detail
            self._push_notice(detail, duration_s=6.0)
            self._refresh_connection_feedback()
            return
        if not response.get("ok"):
            self._push_notice(self._describe_error(response.get("error")), duration_s=6.0)
        else:
            self._push_notice("Command sent.", duration_s=2.5)
        self._last_status = response.get("status") if isinstance(response, dict) else None
        self._apply_status(self._last_status or {})

    def refresh_status(self) -> None:
        try:
            response = send_supervisor_command(COMMAND_STATUS, timeout_s=0.4)
        except SupervisorClientError as exc:
            self._last_connection_error = f"Supervisor unavailable: {exc}"
            self._refresh_connection_feedback()
            return
        self._last_status = response.get("status") if isinstance(response, dict) else None
        self._apply_status(self._last_status or {})

    def _active_psu_payload(self, status: dict[str, Any] | None = None) -> dict[str, Any] | None:
        snapshot = status if isinstance(status, dict) else (self._last_status or {})
        grouped = service_payloads_by_kind(snapshot)
        payloads = grouped.get("psu", [])
        return payloads[0] if payloads else None

    def _start_session(self) -> None:
        if not self._device_connected:
            self._push_notice("Device not connected. Click Connect first.", duration_s=5.0)
            self._refresh_connection_feedback()
            return
        try:
            payload = self._build_session_payload()
        except ValueError as exc:
            detail = str(exc)
            self._push_notice(detail, duration_s=6.0)
            self._last_connection_error = detail
            self._device_connected = False
            self._refresh_connection_feedback()
            return
        self._reset_history()
        self._push_notice("Starting PSU session...", duration_s=2.5)
        QtWidgets.QApplication.processEvents()
        try:
            response = send_supervisor_command(
                COMMAND_START_PSU,
                payload=payload,
                timeout_s=self._supervisor_timeout_budget_s(),
            )
        except SupervisorClientError as exc:
            detail = f"Supervisor request failed: {exc}"
            self._supervisor_error = str(exc)
            self._last_connection_error = detail
            self._push_notice(detail, duration_s=6.0)
            self._refresh_connection_feedback()
            return
        self._supervisor_error = None
        if not response.get("ok"):
            detail = self._extract_connection_error_detail(response)
            self._last_connection_error = detail
            self._device_connected = False
            self._push_notice(detail, duration_s=6.0)
            self._show_probe_comm_log(response)
        else:
            self._last_connection_error = None
            self._device_connected = True
            self._push_notice("Session started.", duration_s=3.0)
        self._last_status = response.get("status") if isinstance(response, dict) else None
        self._apply_status(self._last_status or {})

    def connect_device(self) -> None:
        try:
            payload = self._build_devices_payload()
        except ValueError as exc:
            detail = str(exc)
            self._last_connection_error = detail
            self._device_connected = False
            self._push_notice(detail, duration_s=6.0)
            self._refresh_connection_feedback()
            return
        self._set_connection_action_busy(True)
        self._refresh_connection_feedback()
        try:
            response = send_supervisor_command(
                COMMAND_TEST_PSU_CONNECTION,
                payload=payload,
                timeout_s=self._supervisor_timeout_budget_s(),
            )
        except SupervisorClientError as exc:
            detail = f"Request failed: {exc}"
            self._supervisor_error = str(exc)
            self._last_connection_error = detail
            self._device_connected = False
            self._push_notice(detail, duration_s=6.0)
            self._refresh_connection_feedback()
            return
        finally:
            self._set_connection_action_busy(False)
        self._supervisor_error = None
        if not response.get("ok"):
            detail = self._extract_connection_error_detail(response)
            self._last_connection_error = detail
            self._device_connected = False
            self._push_notice(detail, duration_s=6.0)
            self._show_probe_comm_log(response)
            self._refresh_connection_feedback()
            return
        self._last_connection_error = None
        self._device_connected = True
        self._show_probe_comm_log(response)
        self._push_notice("Connected. Ready to start.", duration_s=4.0)
        self._refresh_connection_feedback()

    def test_connection(self) -> None:
        # Backward-compatible alias for older signal wiring.
        self.connect_device()

    def _apply_status(self, status: dict[str, Any]) -> None:
        payload = self._active_psu_payload(status)
        if payload is None:
            self._set_session_locked(False)
            self.pages.setCurrentIndex(0)
            self._set_status_badge(self.service_state_value, "DISABLED", "idle")
            self._set_status_badge(self.control_state_value, "IDLE", "idle")
            self._set_status_badge(self.output_state_value, "OFF", "idle")
            self._syncing_output_checkbox = True
            self.output_enabled_checkbox.setChecked(False)
            self._syncing_output_checkbox = False
            self.output_enabled_checkbox.setEnabled(False)
            self.btn_hold.setEnabled(False)
            self.btn_resume.setEnabled(False)
            self.btn_end.setEnabled(False)
            self.btn_apply.setEnabled(False)
            self._update_cards(target=None, measured=None)
            self.details_mode.setText("-")
            self.details_metrics.setText("-")
            self.details_identity.setText("-")
            self._update_error_banner({}, None)
            self._update_plots()
            self._refresh_connection_feedback()
            return

        service_state = str(payload.get("state") or "unknown").upper()
        service_status = payload.get("status") if isinstance(payload.get("status"), dict) else {}
        service_metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
        control_state = str(service_status.get("control_state") or "IDLE").upper()
        active = service_state not in {"DISABLED", "STOPPED", "FAILED"}
        if active:
            self._device_connected = True
        # Reset pending flag on session start/end transitions so spinboxes sync fresh.
        # Also reset the comm log cursor on session start so the running device's
        # log is shown from the beginning (it is a new transport instance).
        if active != self._session_was_active:
            self._spinbox_pending_apply = False
            if active:
                self._comm_log_seen_len = 0
        self._session_was_active = active

        self._set_session_locked(active)
        self.pages.setCurrentIndex(1 if active else 0)
        self._set_status_badge(self.service_state_value, service_state, self._service_tone(service_state))
        self._set_status_badge(self.control_state_value, control_state, self._control_tone(control_state))
        self._set_status_badge(
            self.output_state_value,
            "ON" if service_status.get("output_enabled") else "OFF",
            self._output_tone(service_status.get("output_enabled")),
        )

        target_current = service_status.get("target_current_a")
        measured_current = service_status.get("measured_current_a")
        command_current = service_status.get("command_current_a")
        device_current = service_status.get("device_current_a", service_metrics.get("current_readback_a"))
        device_voltage = service_status.get("device_voltage_v", service_metrics.get("voltage_readback_v"))
        device_power = service_status.get("device_power_w", service_metrics.get("power_readback_w"))
        device_mode = service_status.get("device_mode", service_metrics.get("device_mode"))
        feedback_age_s = service_status.get("feedback_age_s")
        reason = service_status.get("reason") or payload.get("reason") or service_status.get("failure_reason")

        self._update_cards(target=target_current, measured=measured_current)
        if not self._spinbox_pending_apply:
            self._set_monitor_spinbox_value(
                self.monitor_setpoint_spin,
                self._coerce_float(target_current, fallback=self.monitor_setpoint_spin.value()),
            )
            self._set_monitor_spinbox_value(
                self.monitor_rate_spin,
                self._coerce_float(service_status.get("ramp_rate_a_per_s"), fallback=self.monitor_rate_spin.value()),
            )
        self._syncing_output_checkbox = True
        self.output_enabled_checkbox.setChecked(bool(service_status.get("output_enabled")))
        self._syncing_output_checkbox = False

        device_status_raw = service_status.get("device_status")
        primary_device_status = self._extract_primary_device_status(device_status_raw)
        self._update_error_banner(primary_device_status, reason)

        self.details_mode.setText(str(device_mode or "-"))
        self.details_metrics.setText(
            f"I={self._format_number(device_current, suffix=' A')} | "
            f"V={self._format_number(device_voltage, suffix=' V')} | "
            f"P={self._format_number(device_power, suffix=' W')} | "
            f"Feedback age={self._format_number(feedback_age_s, suffix=' s')}"
        )
        idn = primary_device_status.get("idn") if isinstance(primary_device_status, dict) else None
        host = primary_device_status.get("host") if isinstance(primary_device_status, dict) else None
        max_i = primary_device_status.get("device_max_current_a") if isinstance(primary_device_status, dict) else None
        max_v = primary_device_status.get("device_max_voltage_v") if isinstance(primary_device_status, dict) else None
        self.details_identity.setText(
            f"Host={host or '-'} | IDN={idn or '-'} | Max={self._format_number(max_i, suffix=' A')} / {self._format_number(max_v, suffix=' V')}"
        )

        self.btn_hold.setEnabled(active and control_state.lower() != "hold")
        self.btn_resume.setEnabled(active and control_state.lower() == "hold")
        self.btn_end.setEnabled(active)
        self.btn_apply.setEnabled(active)
        self.output_enabled_checkbox.setEnabled(active)

        self._update_comm_log(primary_device_status)
        self._append_history(
            payload=payload,
            target_current=target_current,
            max_output_current=service_status.get("max_output_current_a"),
            command_current=command_current,
            device_current=device_current,
            feedback_current=measured_current,
        )
        self._update_plots()
        if self._should_surface_reason(reason, control_state):
            self._push_notice(str(reason), duration_s=6.0)
        self._refresh_connection_feedback()

    def _update_comm_log(self, device_status: dict[str, Any]) -> None:
        entries = device_status.get("comm_log")
        if not isinstance(entries, list) or not entries:
            return
        new_entries = entries[self._comm_log_seen_len :]
        if not new_entries:
            return
        self._comm_log_seen_len = len(entries)
        scrollbar = self.comm_log_text.verticalScrollBar()
        at_bottom = scrollbar.value() >= scrollbar.maximum() - 4
        for entry in new_entries:
            text = str(entry)
            if "TX" in text:
                formatted = f'<span style="color:#8FD3FF;">{text}</span>'
            elif "RX" in text:
                formatted = f'<span style="color:#7AE8B6;">{text}</span>'
            elif "ERR" in text:
                formatted = f'<span style="color:#FF9AAE;font-weight:700;">{text}</span>'
            else:
                formatted = text
            self.comm_log_text.append(formatted)
        if at_bottom:
            scrollbar.setValue(scrollbar.maximum())

    def _extract_primary_device_status(self, device_status: Any) -> dict[str, Any]:
        if isinstance(device_status, dict):
            devices = device_status.get("devices")
            if isinstance(devices, list) and devices:
                first = devices[0]
                if isinstance(first, dict):
                    nested = first.get("status")
                    if isinstance(nested, dict):
                        return nested
                    return first
            return device_status
        return {}

    def _update_error_banner(self, status: dict[str, Any], reason: Any) -> None:
        warnings = list(status.get("warnings") or []) if isinstance(status, dict) else []
        warnings = [str(item).strip() for item in warnings if str(item).strip()]
        error_code = status.get("last_error_code") if isinstance(status, dict) else None
        error_message = str(status.get("last_error_message") or "").strip() if isinstance(status, dict) else ""

        has_error = False
        parts: list[str] = []
        if isinstance(error_code, (int, float)) and int(error_code) != 0:
            has_error = True
            if error_message:
                parts.append(f"SCPI {int(error_code)}: {error_message}")
            else:
                parts.append(f"SCPI {int(error_code)}")
        if warnings:
            parts.extend(warnings)
        if not parts and isinstance(reason, str) and reason:
            if "fault" in reason.lower() or "error" in reason.lower():
                has_error = True
                parts.append(reason)

        if not parts:
            self.error_banner.setVisible(False)
            return

        self.error_banner.setVisible(True)
        if has_error:
            self.error_banner.setStyleSheet("background:#5A1F2B; border:1px solid #A33B52; border-radius:6px;")
            self.error_banner_label.setStyleSheet("color:#FFD4DE; font-weight:700;")
        else:
            self.error_banner.setStyleSheet("background:#4B3A21; border:1px solid #8B6A2A; border-radius:6px;")
            self.error_banner_label.setStyleSheet("color:#FFE5A2; font-weight:700;")
        self.error_banner_label.setText(" | ".join(parts))

    def _set_session_locked(self, locked: bool) -> None:
        self._session_locked = bool(locked)
        editable_setup = not self._session_locked and not self._connection_busy
        for widget in (
            self.device_type_combo,
            self.device_address_edit,
            self.device_port_spin,
            self.device_voltage_spin,
            self.device_current_limit_spin,
            self.device_watchdog_spin,
            self.device_timeout_spin,
            self.input_signal_combo,
            self.btn_refresh_signals,
            self.target_spin,
            self.ramp_spin,
            self.tick_rate_spin,
            self.btn_connect,
        ):
            widget.setEnabled(editable_setup)
        self._update_start_button_enabled()

    def _update_start_button_enabled(self) -> None:
        can_start = not self._session_locked and not self._connection_busy and self._device_connected
        self.btn_start.setEnabled(bool(can_start))

    def _set_connection_action_busy(self, busy: bool) -> None:
        self._connection_busy = bool(busy)
        self.btn_connect.setText("Connecting..." if busy else "Connect")
        if busy:
            QtWidgets.QApplication.processEvents()
        self._set_session_locked(self._session_locked)

    def _on_setup_changed(self, *_: Any) -> None:
        self._mark_disconnected(reason="Setup changed. Click Connect again.")

    def _mark_disconnected(self, *, reason: str | None = None) -> None:
        self._device_connected = False
        self._last_connection_error = None
        if reason:
            self._push_notice(reason, duration_s=4.0)
        self._refresh_connection_feedback()

    def _push_notice(self, text: str, *, duration_s: float = 4.0) -> None:
        self._notice_text = str(text)
        self._notice_expires_at_s = time.monotonic() + max(0.5, float(duration_s))

    def _current_notice(self) -> str | None:
        if not self._notice_text:
            return None
        if time.monotonic() > float(self._notice_expires_at_s):
            self._notice_text = None
            return None
        return self._notice_text

    def _refresh_connection_feedback(self) -> None:
        presentation = derive_connection_presentation(
            is_connected=self._device_connected,
            last_error=self._last_connection_error,
            connect_in_progress=self._connection_busy,
        )
        self._set_connection_state(presentation.badge, presentation.detail, presentation.tone)
        self._update_start_button_enabled()
        self.message_label.setText(self._current_notice() or presentation.status_line)

    def _set_connection_state(self, badge_text: str, detail_text: str, tone: str) -> None:
        self._set_status_badge(self.connection_badge, badge_text, tone)
        self.connection_state_value.setText(detail_text)

    def _update_cards(self, *, target: Any, measured: Any) -> None:
        target_value = self._coerce_float(target, fallback=0.0)
        measured_value = self._coerce_float(measured, fallback=0.0)
        error_value = target_value - measured_value
        self.card_setpoint[1].setText(self._format_number(target, suffix=" A"))
        self.card_measured[1].setText(self._format_number(measured, suffix=" A"))
        self.card_error[1].setText(self._format_number(error_value, suffix=" A"))

    def _format_number(self, value: Any, *, suffix: str = "") -> str:
        if value is None:
            return "-"
        try:
            return f"{float(value):.3f}{suffix}"
        except (TypeError, ValueError):
            return str(value)

    def _coerce_float(self, value: Any, *, fallback: float = 0.0) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(fallback)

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
        max_value = abs(self._coerce_float(max_output_current, fallback=float(self.device_current_limit_spin.value())))
        self._history_max_a.append(max_value)
        self._history_command_a.append(self._coerce_float(command_current))
        self._history_device_a.append(self._coerce_float(device_current))
        self._history_feedback_a.append(self._coerce_float(feedback_current))

    def _update_plots(self) -> None:
        x = list(self._history_t_s)
        y_max = list(self._history_max_a)
        y_min = [-value for value in y_max]
        self.curve_target.setData(x, list(self._history_target_a))
        self.curve_command.setData(x, list(self._history_command_a))
        self.curve_feedback.setData(x, list(self._history_feedback_a))
        self.curve_device.setData(x, list(self._history_device_a))
        self.curve_max.setData(x, y_max)
        self.curve_min.setData(x, y_min)

    def _reset_history(self) -> None:
        self._history_started_s = None
        self._history_t_s.clear()
        self._history_target_a.clear()
        self._history_max_a.clear()
        self._history_command_a.clear()
        self._history_device_a.clear()
        self._history_feedback_a.clear()

    def _extract_connection_error_detail(self, response: Any) -> str:
        if not isinstance(response, dict):
            return "PSU connection failed."
        detail = self._describe_error(response.get("error"))
        device_status = response.get("device_status")
        if isinstance(device_status, dict):
            message = str(device_status.get("message") or "").strip()
            if message and message not in detail:
                detail = message
            devices = device_status.get("devices")
            if isinstance(devices, list):
                failures: list[str] = []
                for item in devices:
                    if not isinstance(item, dict) or bool(item.get("ok")):
                        continue
                    device_id = str(item.get("device_id") or "device")
                    item_message = str(item.get("message") or "").strip()
                    if item_message:
                        failures.append(f"{device_id}: {item_message}")
                if failures:
                    detail = "; ".join(failures)
        log_tail = self._extract_probe_comm_log_tail(response)
        if log_tail:
            return f"{detail} Last SCPI: {log_tail}"
        return detail

    def _extract_probe_comm_log_tail(self, response: Any, *, max_entries: int = 4) -> str:
        if not isinstance(response, dict):
            return ""
        device_status = response.get("device_status")
        if not isinstance(device_status, dict):
            return ""
        devices = device_status.get("devices")
        if not isinstance(devices, list):
            return ""
        for item in devices:
            if not isinstance(item, dict):
                continue
            status = item.get("status")
            if not isinstance(status, dict):
                continue
            entries = status.get("comm_log")
            if not isinstance(entries, list) or not entries:
                continue
            tail = [str(entry).strip() for entry in entries[-max(1, int(max_entries)) :] if str(entry).strip()]
            if tail:
                return " | ".join(tail)
        return ""

    def _live_summary_text(self, *, service_state: str, control_state: str) -> str:
        state = str(service_state or "").upper()
        control = str(control_state or "").upper()
        if state == "STARTING":
            return "Starting PSU session..."
        if state == "DEGRADED":
            return "Session active with warnings. Check banner and details."
        if control == "HOLD":
            return "Session on hold. Use Resume to continue ramping."
        return "Session active. Use Hold/Resume/End controls on Monitor page."

    def _should_surface_reason(self, reason: Any, control_state: str) -> bool:
        if not isinstance(reason, str):
            return False
        text = reason.strip().lower()
        if not text:
            return False
        if str(control_state or "").strip().lower() in {"fault", "failed", "safe_level"}:
            return True
        return any(token in text for token in ("fault", "error", "fail", "timeout", "stale", "interlock", "protection"))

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
