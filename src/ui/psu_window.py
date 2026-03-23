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
from src.core.services.psu.contracts import PSU_SIMULATED_SIGNAL_ID
from src.ui.common_controls import FormattedDoubleSpinBox, create_help_label

logger = logging.getLogger(__name__)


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
        self.setWindowTitle("PSU Ramping")
        self.setModal(False)
        self.setWindowFlag(QtCore.Qt.WindowMaximizeButtonHint, True)
        self.setWindowFlag(QtCore.Qt.WindowMinimizeButtonHint, True)
        self.resize(1120, 820)
        self._last_status: dict[str, Any] | None = None
        self._last_connection_status: dict[str, Any] | None = None
        self._last_connection_error: str | None = None
        self._history_started_s: float | None = None
        self._history_t_s: deque[float] = deque(maxlen=600)
        self._history_target_a: deque[float] = deque(maxlen=600)
        self._history_max_a: deque[float] = deque(maxlen=600)
        self._history_command_a: deque[float] = deque(maxlen=600)
        self._history_device_a: deque[float] = deque(maxlen=600)
        self._history_feedback_a: deque[float] = deque(maxlen=600)
        self._setup_ui()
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

        overview_group = QtWidgets.QGroupBox("Session Overview")
        overview_layout = QtWidgets.QVBoxLayout(overview_group)
        overview_layout.setSpacing(10)
        self.service_state_value = self._create_status_badge("DISABLED")
        self.control_state_value = self._create_status_badge("IDLE")
        self.output_state_value = self._create_status_badge("OFF", minimum_width=84)
        self.connection_badge = self._create_status_badge("NOT TESTED", minimum_width=124)
        for label_text, value_label in (
            ("Service", self.service_state_value),
            ("Control", self.control_state_value),
            ("Output", self.output_state_value),
            ("Connection", self.connection_badge),
        ):
            row_widget = QtWidgets.QWidget()
            row_layout = QtWidgets.QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            name_label = QtWidgets.QLabel(label_text)
            name_label.setStyleSheet("font-weight: 600; color: #C9D4E5;")
            row_layout.addWidget(name_label)
            row_layout.addWidget(value_label, 0, QtCore.Qt.AlignLeft)
            row_layout.addStretch(1)
            overview_layout.addWidget(row_widget)
        self.connection_state_value = QtWidgets.QLabel("Connection has not been tested in this session.")
        self.connection_state_value.setWordWrap(True)
        self.connection_state_value.setProperty("class", "secondary")
        self.connection_state_value.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        overview_layout.addWidget(self.connection_state_value)
        layout.addWidget(overview_group)

        content_splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        content_splitter.setChildrenCollapsible(False)
        layout.addWidget(content_splitter, 1)

        controls_panel = QtWidgets.QWidget()
        controls_layout = QtWidgets.QVBoxLayout(controls_panel)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(12)

        setup_group = QtWidgets.QGroupBox("Loop Setup")
        setup_layout = QtWidgets.QFormLayout(setup_group)
        setup_layout.setLabelAlignment(QtCore.Qt.AlignRight)
        setup_layout.setHorizontalSpacing(12)
        setup_layout.setVerticalSpacing(10)

        self.device_type_combo = QtWidgets.QComboBox()
        self.device_type_combo.addItem("Simulated SM15", "simulated_sm15")
        setup_layout.addRow("Device", self.device_type_combo)

        setup_help = create_help_label(
            "Use the simulated device for dry runs. A real signal source requires an active acquisition run."
        )
        setup_layout.addRow(setup_help)

        connection_row = QtWidgets.QHBoxLayout()
        connection_row.setSpacing(8)
        self.btn_test_connection = QtWidgets.QPushButton("Test Connection")
        self.btn_test_connection.setMinimumHeight(36)
        self.btn_test_connection.clicked.connect(self.test_connection)
        connection_row.addWidget(self.btn_test_connection)
        connection_row.addStretch(1)
        connection_widget = QtWidgets.QWidget()
        connection_widget.setLayout(connection_row)
        setup_layout.addRow("Connection", connection_widget)

        signal_row = QtWidgets.QHBoxLayout()
        signal_row.setSpacing(8)
        self.input_signal_combo = QtWidgets.QComboBox()
        self.input_signal_combo.setMinimumWidth(260)
        self.btn_refresh_signals = QtWidgets.QPushButton("Refresh")
        self.btn_refresh_signals.setMinimumHeight(36)
        self.btn_refresh_signals.clicked.connect(self.refresh_signal_choices)
        signal_row.addWidget(self.input_signal_combo, 1)
        signal_row.addWidget(self.btn_refresh_signals)
        signal_widget = QtWidgets.QWidget()
        signal_widget.setLayout(signal_row)
        setup_layout.addRow("Input Signal", signal_widget)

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
        setup_layout.addRow("Setpoint", self.target_spin)
        setup_layout.addRow("Ramp Rate", self.ramp_spin)
        setup_layout.addRow("Max Output", self.max_output_spin)
        setup_layout.addRow("Tick Rate", self.tick_rate_spin)
        controls_layout.addWidget(setup_group)

        controls_group = QtWidgets.QGroupBox("Control Actions")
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
            "Start a session to begin ramping. While active, the same action applies updated setpoint and limits."
        )
        self.action_hint_value.setWordWrap(True)
        self.action_hint_value.setProperty("class", "secondary")
        actions_layout.addWidget(self.action_hint_value, 2, 0, 1, 2)
        controls_layout.addWidget(controls_group)
        controls_layout.addStretch(1)

        monitor_panel = QtWidgets.QWidget()
        monitor_layout = QtWidgets.QVBoxLayout(monitor_panel)
        monitor_layout.setContentsMargins(0, 0, 0, 0)
        monitor_layout.setSpacing(12)

        status_group = QtWidgets.QGroupBox("Live Telemetry")
        status_layout = QtWidgets.QVBoxLayout(status_group)
        status_layout.setSpacing(10)
        metrics_grid = QtWidgets.QGridLayout()
        metrics_grid.setHorizontalSpacing(10)
        metrics_grid.setVerticalSpacing(10)
        self.measured_value = self._create_metric_card("Measured Current", metrics_grid, 0, 0)
        self.commanded_value = self._create_metric_card("Commanded Current", metrics_grid, 0, 1)
        self.device_output_value = self._create_metric_card("Device Output", metrics_grid, 0, 2)
        self.device_voltage_value = self._create_metric_card("Device Voltage", metrics_grid, 1, 0)
        self.device_power_value = self._create_metric_card("Device Power", metrics_grid, 1, 1)
        self.feedback_value = self._create_metric_card("Feedback Age", metrics_grid, 1, 2)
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
        self.reason_value.setWordWrap(True)
        detail_layout.addRow("Device Mode", self.device_mode_value)
        detail_layout.addRow("Device Status", self.device_status_value)
        detail_layout.addRow("Reason", self.reason_value)
        status_layout.addLayout(detail_layout)
        monitor_layout.addWidget(status_group)

        plots_group = QtWidgets.QGroupBox("Live Plots")
        plots_layout = QtWidgets.QVBoxLayout(plots_group)
        plots_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        plots_splitter.setChildrenCollapsible(False)
        self.loop_plot = pg.PlotWidget()
        self._style_plot(self.loop_plot, title="Loop Command / Output", left_label="Current [A]")
        self.loop_plot.addLegend(offset=(8, 8))
        self.loop_target_curve = self.loop_plot.plot(pen=pg.mkPen("#F5B971", width=2, style=QtCore.Qt.DashLine), name="Setpoint")
        self.loop_max_curve = self.loop_plot.plot(pen=pg.mkPen("#F44747", width=1, style=QtCore.Qt.DotLine), name="+Max Output")
        self.loop_min_curve = self.loop_plot.plot(pen=pg.mkPen("#F44747", width=1, style=QtCore.Qt.DotLine), name="-Max Output")
        self.loop_command_curve = self.loop_plot.plot(pen=pg.mkPen("#4DD2FF", width=2), name="Ramp / Command")
        self.loop_device_curve = self.loop_plot.plot(pen=pg.mkPen("#7AE582", width=2), name="Device Output")
        self.signal_plot = pg.PlotWidget()
        self._style_plot(self.signal_plot, title="Incoming Feedback Signal", left_label="Current [A]")
        self.signal_plot.addLegend(offset=(8, 8))
        self.signal_curve = self.signal_plot.plot(pen=pg.mkPen("#C792EA", width=2), name="Feedback")
        plots_splitter.addWidget(self.loop_plot)
        plots_splitter.addWidget(self.signal_plot)
        plots_splitter.setSizes([330, 230])
        plots_layout.addWidget(plots_splitter)
        monitor_layout.addWidget(plots_group, 1)

        content_splitter.addWidget(controls_panel)
        content_splitter.addWidget(monitor_panel)
        content_splitter.setStretchFactor(0, 0)
        content_splitter.setStretchFactor(1, 1)
        content_splitter.setSizes([360, 720])

        self.message_label = QtWidgets.QLabel("Ready.")
        self.message_label.setProperty("class", "secondary")
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label)
        self._refresh_action_labels(active=False, control_state="idle")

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

    def _create_metric_card(
        self,
        title: str,
        grid: QtWidgets.QGridLayout,
        row: int,
        column: int,
    ) -> QtWidgets.QLabel:
        frame = QtWidgets.QFrame()
        frame.setStyleSheet("QFrame { background-color: #1C2433; border: 1px solid #2E3A51; border-radius: 8px; }")
        card_layout = QtWidgets.QVBoxLayout(frame)
        card_layout.setContentsMargins(10, 8, 10, 8)
        card_layout.setSpacing(4)
        title_label = QtWidgets.QLabel(title)
        title_label.setStyleSheet("color: #AAB6C8; font-size: 8.5pt; font-weight: 500;")
        value_label = QtWidgets.QLabel("-")
        value_label.setStyleSheet("color: #D4DBE5; font-size: 12.5pt; font-weight: 600;")
        value_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        card_layout.addWidget(title_label)
        card_layout.addWidget(value_label)
        grid.addWidget(frame, row, column)
        return value_label

    def _style_plot(self, plot: pg.PlotWidget, *, title: str, left_label: str) -> None:
        plot.setBackground("#111823")
        plot.setTitle(f"<span style='color:#C9D4E5; font-weight:600'>{title}</span>")
        plot.setLabel("left", left_label, color="#9AA6B8")
        plot.setLabel("bottom", "Time [s]", color="#9AA6B8")
        plot.showGrid(x=True, y=True, alpha=0.18)
        plot.setMouseEnabled(x=True, y=False)
        plot.hideButtons()
        plot_item = plot.getPlotItem()
        plot_item.setMenuEnabled(False)
        for axis_name in ("left", "bottom"):
            axis = plot_item.getAxis(axis_name)
            axis.setTextPen(pg.mkPen("#9AA6B8"))
            axis.setPen(pg.mkPen("#2E3A51"))

    def _refresh_action_labels(self, *, active: bool, control_state: str) -> None:
        control_state_normalized = str(control_state or "idle").strip().lower()
        self.btn_run.setText("Apply Update" if active else "Start Session")
        self.btn_hold.setEnabled(active and control_state_normalized != "hold")
        self.btn_resume.setEnabled(active and control_state_normalized == "hold")
        self.btn_end.setEnabled(active)
        self.action_hint_value.setText(
            "Update target, ramp, or limits live while the session is active."
            if active
            else "Start a session to begin ramping. The selected parameters will be sent to the PSU service."
        )

    def _set_connection_state(self, badge_text: str, detail_text: str, tone: str) -> None:
        self._set_status_badge(self.connection_badge, badge_text, tone)
        self.connection_state_value.setText(detail_text)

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
        payload = self._build_session_payload()
        active = self._active_psu_payload()
        try:
            if active is None or str(active.get("state") or "").lower() in {"disabled", "stopped", "failed"}:
                self._reset_history()
                response = send_supervisor_command(COMMAND_START_PSU, payload=payload, timeout_s=2.0)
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
                            "resume": True,
                        },
                    },
                    timeout_s=1.5,
                )
        except SupervisorClientError as exc:
            self.message_label.setText(f"Supervisor request failed: {exc}")
            return
        if not response.get("ok"):
            self.message_label.setText(self._describe_error(response.get("error")))
        else:
            self.message_label.setText("PSU loop updated.")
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

    def test_connection(self) -> None:
        try:
            response = send_supervisor_command(
                COMMAND_TEST_PSU_CONNECTION,
                payload={
                    "device_type": str(self.device_type_combo.currentData() or "simulated_sm15"),
                    "max_output_current_a": float(self.max_output_spin.value()),
                },
                timeout_s=1.0,
            )
        except SupervisorClientError as exc:
            detail = f"Request failed: {exc}"
            self._last_connection_status = None
            self._last_connection_error = detail
            self._set_connection_state("ERROR", detail, "error")
            return
        if not response.get("ok"):
            detail = self._describe_error(response.get("error"))
            self._last_connection_status = None
            self._last_connection_error = detail
            self._set_connection_state("ERROR", detail, "error")
            return
        device_status = response.get("device_status", {}) if isinstance(response, dict) else {}
        self._last_connection_status = device_status if isinstance(device_status, dict) else None
        self._last_connection_error = None
        self._set_connection_state(
            "READY",
            f"Connected | mode={device_status.get('mode', '-')} | output={'ON' if device_status.get('output_enabled') else 'OFF'}",
            "active",
        )
        self._apply_device_snapshot(device_status)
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
        max_output_current_a = max(float(self.max_output_spin.value()), abs(target_current_a), 0.001)
        return {
            "device_type": str(self.device_type_combo.currentData() or "simulated_sm15"),
            "input_signal_id": signal_id,
            "target_current_a": target_current_a,
            "ramp_rate_a_per_s": float(self.ramp_spin.value()),
            "max_output_current_a": max_output_current_a,
            "tick_rate_hz": float(self.tick_rate_spin.value()),
            "output_enabled": True,
            "safe_current_a": 0.0,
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
            self._set_status_badge(self.service_state_value, "DISABLED", "idle")
            self._set_status_badge(self.control_state_value, "IDLE", "idle")
            self._set_status_badge(self.output_state_value, "OFF", "idle")
            self.measured_value.setText("-")
            self.commanded_value.setText("-")
            if self._last_connection_status:
                self._apply_device_snapshot(self._last_connection_status)
                self._set_connection_state(
                    "READY",
                    f"Last test | mode={self._last_connection_status.get('mode', '-')} | "
                    f"output={'ON' if self._last_connection_status.get('output_enabled') else 'OFF'}",
                    "active",
                )
            else:
                self._apply_device_snapshot(None)
            if self._last_connection_error and not self._last_connection_status:
                self._set_connection_state("ERROR", self._last_connection_error, "error")
            elif not self._last_connection_status:
                self._set_connection_state("NOT TESTED", "Connection has not been tested in this session.", "idle")
            self.feedback_value.setText("-")
            self.reason_value.setText("-")
            self._refresh_action_labels(active=False, control_state="idle")
            self._update_plots()
            return
        service_state = str(payload.get("state") or "unknown").upper()
        service_status = payload.get("status") if isinstance(payload.get("status"), dict) else {}
        service_metrics = payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {}
        control_state = str(service_status.get("control_state") or "IDLE").upper()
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
        self.measured_value.setText(self._format_number(measured_current, suffix=" A"))
        self.commanded_value.setText(self._format_number(command_current, suffix=" A"))
        self._apply_device_snapshot(
            {
                "current_readback_a": device_current,
                "voltage_readback_v": device_voltage,
                "power_readback_w": device_power,
                "mode": device_mode,
                "status": device_status,
            }
        )
        self._set_connection_state(
            "LIVE",
            f"Service active | mode={device_mode or '-'} | output={'ON' if service_status.get('output_enabled') else 'OFF'}",
            "active",
        )
        self.feedback_value.setText(self._format_number(feedback_age, suffix=" s"))
        self.reason_value.setText(str(reason or "-"))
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
        self._update_plots()
        if isinstance(reason, str) and reason:
            self.message_label.setText(reason)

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
        y_target = list(self._history_target_a)
        y_max = list(self._history_max_a)
        y_min = [-value for value in y_max]
        self.loop_target_curve.setData(x, y_target)
        self.loop_max_curve.setData(x, y_max)
        self.loop_min_curve.setData(x, y_min)
        self.loop_command_curve.setData(x, list(self._history_command_a))
        self.loop_device_curve.setData(x, list(self._history_device_a))
        self.signal_curve.setData(x, list(self._history_feedback_a))

    def _coerce_float(self, value: Any) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    def _apply_device_snapshot(self, snapshot: dict[str, Any] | None) -> None:
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        self.device_output_value.setText(self._format_number(snapshot.get("current_readback_a"), suffix=" A"))
        self.device_voltage_value.setText(self._format_number(snapshot.get("voltage_readback_v"), suffix=" V"))
        self.device_power_value.setText(self._format_number(snapshot.get("power_readback_w"), suffix=" W"))
        self.device_mode_value.setText(str(snapshot.get("mode") or "-"))
        self.device_status_value.setText(str(snapshot.get("status") or "-"))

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
        return text
