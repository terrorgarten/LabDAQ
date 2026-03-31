from __future__ import annotations

import html
import logging
import multiprocessing
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml
from PyQt5 import QtCore, QtGui, QtWidgets
from src.core.config.loader import load_system_config
from src.core.config.models import DEFAULT_NOTIFICATION_SMTP_USE_STARTTLS
from src.core.logging_config import clear_runtime_log_context, set_runtime_log_context
from src.core.output_paths import extract_csv_output_directory, resolve_run_configs_dir
from src.core.utilities.csv_verticalize import (
    CsvVerticalizationProgress,
    build_verticalized_csv_path,
)
from src.core.services.acquisition.runtime import DeviceScanner
from src.core.services.common.contracts import ServiceEvent, ServiceHeartbeat
from src.core.services.common.protocol import (
    COMMAND_SHUTDOWN_SUPERVISOR,
    COMMAND_START_RUN,
    COMMAND_STATUS,
    COMMAND_STOP_RUN,
    COMMAND_UI_LEASE,
    SupervisorClientError,
    build_labdaq_command,
    ensure_supervisor_running,
    send_supervisor_command,
    supervisor_is_running,
)
from src.core.services.common.status_snapshot import run_context, service_ready, service_state
from src.core.services.common.status_subscriber import ServiceStatusSubscriber
from src.ui.configuration import ConfigEditorWidget
from src.ui.main_window_helpers import (
    AcquisitionStartResult,
    AcquisitionStartThread,
    CsvVerticalizeThread,
    DeviceScanThread,
    LogHandler,
    SupervisorBootstrapThread,
    StartErrorPresentation,
    format_eta_seconds,
    map_start_error,
    map_start_error_response,
)
from src.ui.psu_window import PsuControlWindow
from src.ui.theme import apply_modern_theme

logger = logging.getLogger(__name__)

VERSION = "v0.13.13-beta"
RELEASE_DATE = "23 January 2026"
AUTHOR = "Matej Konopik"
EMAILS = "matej.konopik@cern.ch, matejkonopik@gmail.com"
DESCRIPTION = "Data acquisition system for EP Magnet R&D team at CERN"
MAX_UI_LOG_LINES = 5000
MAX_UI_LOG_MESSAGE_CHARS = 1200
UI_SUPERVISOR_CALL_TIMEOUT_S = 0.15
UI_START_RUN_TIMEOUT_S = 45.0
UI_START_RECONCILE_TIMEOUT_S = 75.0
UI_START_RECONCILE_POLL_S = 0.3
ACTIVE_ACQ_STATES = {"starting", "running", "restarting", "stopping"}
SERVICE_STREAM_STALE_S = 5.0
SERVICE_STATUS_FALLBACK_POLL_S = 2.0
ANSI_ESCAPE_RE = re.compile(r"\x1B\[[0-?]*[ -/]*[@-~]")


class MainWindow(QtWidgets.QMainWindow):
    log_signal = QtCore.pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"LabDAQ Control Center {VERSION}")
        self.resize(1200, 800)

        self.scanner = DeviceScanner()
        self.scan_thread: Optional[DeviceScanThread] = None
        self.current_config: dict = {"devices": [], "signals": []}

        self.config_dirty = False
        self.current_config_path: Optional[Path] = None
        self._active_run_context: Optional[dict] = None
        self._acquisition_active = False
        self._acquisition_state = "idle"
        self._start_request_in_flight = False
        self._start_phase = "idle"
        self._last_lease_warning_s = 0.0
        self._lease_degraded = False
        self._service_status_subscriber: Optional[ServiceStatusSubscriber] = None
        self._supervisor_bootstrap_thread: Optional[SupervisorBootstrapThread] = None
        self._start_thread: Optional[AcquisitionStartThread] = None
        self._service_registry: dict[str, ServiceHeartbeat] = {}
        self._last_service_signature: Optional[tuple] = None
        self._last_service_message_s = 0.0
        self._last_fallback_status_poll_s = 0.0
        self._service_stream_degraded = False
        self._ui_log_handler: Optional[LogHandler] = None
        self._psu_window: Optional[PsuControlWindow] = None
        self._csv_verticalize_thread: Optional[CsvVerticalizeThread] = None
        self._csv_verticalize_progress: Optional[QtWidgets.QProgressDialog] = None
        self._lease_timer = QtCore.QTimer(self)
        self._lease_timer.setInterval(1000)
        self._lease_timer.timeout.connect(self._send_ui_lease)

        self._status_timer = QtCore.QTimer(self)
        self._status_timer.setInterval(250)
        self._status_timer.timeout.connect(self._process_service_status_messages)
        self._status_timer.start()

        self._setup_ui()
        self._setup_logging()
        self._sync_runtime_controls(active=False, state="idle")
        self._update_service_status_panel()
        self._start_service_status_stream()
        QtCore.QTimer.singleShot(0, self._bootstrap_supervisor)

    def _setup_ui(self):
        central_widget = QtWidgets.QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QtWidgets.QVBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Tabs
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setDocumentMode(True)  # Better integration with window
        self.tabs.setTabPosition(QtWidgets.QTabWidget.North)

        # About Button
        self.btn_about = QtWidgets.QToolButton()
        self.btn_about.setText("?")
        self.btn_about.setToolTip("About LabDAQ")
        self.btn_about.clicked.connect(self.show_about)
        self.tabs.setCornerWidget(self.btn_about, QtCore.Qt.TopRightCorner)

        main_layout.addWidget(self.tabs)

        # Home Tab
        self.home_tab = QtWidgets.QWidget()
        self._setup_home_tab()
        self.tabs.addTab(self.home_tab, "Home")

        # Configuration Tab
        self.config_tab = QtWidgets.QWidget()
        self._setup_config_tab()
        self.tabs.addTab(self.config_tab, "Configurator")

        # Status Bar
        self.status_bar = QtWidgets.QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("Ready")

    def _setup_home_tab(self):
        layout = QtWidgets.QVBoxLayout(self.home_tab)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        status_group = QtWidgets.QGroupBox("Run Status")
        status_layout = QtWidgets.QHBoxLayout(status_group)
        status_layout.setSpacing(10)
        self.run_state_value = QtWidgets.QLabel("IDLE")
        self.run_state_value.setMinimumWidth(90)
        self.run_state_value.setAlignment(QtCore.Qt.AlignCenter)
        self.run_state_value.setStyleSheet(
            "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #2D3648; color: #C9D4E5;"
        )
        self.run_state_detail = QtWidgets.QLabel("Acquisition not active.")
        self.run_state_detail.setStyleSheet("color: #9AA6B8;")
        status_layout.addWidget(self.run_state_value)
        status_layout.addWidget(self.run_state_detail, 1)
        layout.addWidget(status_group)

        services_group = QtWidgets.QGroupBox("Services")
        services_layout = QtWidgets.QVBoxLayout(services_group)
        services_layout.setSpacing(6)
        services_grid = QtWidgets.QGridLayout()
        services_grid.setHorizontalSpacing(10)
        services_grid.setVerticalSpacing(8)
        services_grid.setColumnStretch(0, 0)
        services_grid.setColumnStretch(1, 1)
        self.service_supervisor_value = self._create_status_badge("WAITING")
        self.service_acquisition_value = self._create_status_badge("WAITING")
        self.service_recorder_value = self._create_status_badge("WAITING")
        self.service_live_plots_value = self._create_status_badge("WAITING")
        self.service_psu_value = self._create_status_badge("WAITING")
        service_rows = [
            ("Supervisor", self.service_supervisor_value),
            ("Acquisition", self.service_acquisition_value),
            ("Recorder", self.service_recorder_value),
            ("Live Plots", self.service_live_plots_value),
            ("PSU", self.service_psu_value),
        ]
        for row, (label_text, value_label) in enumerate(service_rows):
            name_label = QtWidgets.QLabel(label_text)
            name_label.setStyleSheet("font-weight: 600; color: #C9D4E5;")
            services_grid.addWidget(name_label, row, 0)
            services_grid.addWidget(value_label, row, 1, alignment=QtCore.Qt.AlignLeft)
        self.service_status_hint = QtWidgets.QLabel("Waiting for service status stream.")
        self.service_status_hint.setWordWrap(True)
        self.service_status_hint.setStyleSheet("color: #9AA6B8;")
        services_layout.addLayout(services_grid)
        services_layout.addWidget(self.service_status_hint)
        layout.addWidget(services_group)

        # Control Panel
        control_group = QtWidgets.QGroupBox("Acquisition Control")
        control_layout = QtWidgets.QHBoxLayout()
        control_layout.setSpacing(12)

        self.btn_start = QtWidgets.QPushButton("Start Acquisition")
        self.btn_start.clicked.connect(self.start_acquisition)
        self.btn_start.setProperty("class", "success")
        self.btn_start.setMinimumHeight(40)
        self.btn_start.setStyle(self.btn_start.style())  # Force style update

        self.btn_stop = QtWidgets.QPushButton("Stop Acquisition")
        self.btn_stop.clicked.connect(self.stop_acquisition)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setProperty("class", "danger")
        self.btn_stop.setMinimumHeight(40)
        self.btn_stop.setCursor(QtCore.Qt.PointingHandCursor)  # Hand cursor on hover
        self.btn_stop.setStyle(self.btn_stop.style())  # Force style update

        control_layout.addWidget(self.btn_start)
        control_layout.addWidget(self.btn_stop)
        control_group.setLayout(control_layout)
        layout.addWidget(control_group)

        # Tools Panel
        tools_group = QtWidgets.QGroupBox("Tools")
        tools_layout = QtWidgets.QGridLayout()
        tools_layout.setSpacing(8)

        btn_psu = QtWidgets.QPushButton("PSU Ramping")
        btn_psu.clicked.connect(lambda: self.spawn_tool("PSU Ramping"))
        btn_psu.setMinimumHeight(36)

        btn_data_folder = QtWidgets.QPushButton("Open Data Folder")
        btn_data_folder.clicked.connect(self.open_data_folder)
        btn_data_folder.setMinimumHeight(36)
        btn_data_folder.setToolTip("Open the data output directory in file explorer")

        btn_verticalize_csv = QtWidgets.QPushButton("Verticalize CSV")
        btn_verticalize_csv.clicked.connect(self.open_csv_verticalize_dialog)
        btn_verticalize_csv.setMinimumHeight(36)
        btn_verticalize_csv.setToolTip(
            "Convert a LabDAQ CSV into grouped per-signal timestamp/value columns."
        )
        self.btn_verticalize_csv = btn_verticalize_csv

        tools_layout.addWidget(btn_psu, 0, 0)
        tools_layout.addWidget(btn_data_folder, 0, 1)
        tools_layout.addWidget(btn_verticalize_csv, 1, 0, 1, 2)
        tools_group.setLayout(tools_layout)
        layout.addWidget(tools_group)

        # Log View
        log_group = QtWidgets.QGroupBox("System Logs")
        log_layout = QtWidgets.QVBoxLayout()
        log_layout.setContentsMargins(8, 8, 8, 8)
        log_toolbar = QtWidgets.QHBoxLayout()
        self.log_auto_scroll = QtWidgets.QCheckBox("Auto-scroll")
        self.log_auto_scroll.setChecked(True)
        self.log_auto_scroll.setToolTip("Scroll to newest log lines automatically")
        self.log_retention_label = QtWidgets.QLabel(f"Showing last {MAX_UI_LOG_LINES} lines")
        self.log_retention_label.setStyleSheet("color: #8ea2bc;")
        self.btn_clear_logs = QtWidgets.QPushButton("Clear Logs")
        log_toolbar.addWidget(self.log_auto_scroll)
        log_toolbar.addWidget(self.log_retention_label)
        log_toolbar.addStretch(1)
        log_toolbar.addWidget(self.btn_clear_logs)
        log_layout.addLayout(log_toolbar)
        self.log_columns = QtWidgets.QLabel(
            "TIME                 LEVEL    LOGGER                      MESSAGE"
        )
        self.log_columns.setStyleSheet(
            "color: #6f88a7; font-family: Consolas, 'Courier New', monospace; "
            "font-weight: 600; padding: 2px 0px 4px 0px;"
        )
        log_layout.addWidget(self.log_columns)
        self.log_view = QtWidgets.QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setUndoRedoEnabled(False)
        self.log_view.setAcceptRichText(True)
        self.log_view.document().setMaximumBlockCount(MAX_UI_LOG_LINES)
        self.log_view.setMinimumHeight(200)
        self.log_view.setStyleSheet(
            "QTextEdit {"
            " background-color: #111823;"
            " color: #D7E3F1;"
            " border: 1px solid #2a3a4f;"
            " border-radius: 6px;"
            " padding: 6px;"
            " font-family: Consolas, 'Courier New', monospace;"
            " font-size: 12px;"
            " line-height: 1.25;"
            "}"
        )
        self.btn_clear_logs.clicked.connect(self.log_view.clear)
        log_layout.addWidget(self.log_view)
        log_group.setLayout(log_layout)
        layout.addWidget(log_group)

    def _setup_config_tab(self):
        layout = QtWidgets.QVBoxLayout(self.config_tab)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        # Toolbar with modern buttons
        toolbar = QtWidgets.QHBoxLayout()
        toolbar.setSpacing(8)

        self.btn_load = QtWidgets.QPushButton("Load Config")
        self.btn_load.clicked.connect(self.load_config)
        self.btn_load.setMinimumHeight(36)
        toolbar.addWidget(self.btn_load)

        self.btn_save = QtWidgets.QPushButton("Save Config")
        self.btn_save.clicked.connect(self.save_config)
        self.btn_save.setMinimumHeight(36)
        toolbar.addWidget(self.btn_save)

        self.btn_clear_config = QtWidgets.QPushButton("Clear Config")
        self.btn_clear_config.clicked.connect(self.clear_config)
        self.btn_clear_config.setMinimumHeight(36)
        self.btn_clear_config.setToolTip(
            "Remove all configuration entries and reset UI settings to defaults"
        )
        toolbar.addWidget(self.btn_clear_config)

        toolbar.addStretch()
        layout.addLayout(toolbar)

        # Config Editor
        self.config_editor = ConfigEditorWidget()
        self.config_editor.set_config_source_path(None)
        self.config_editor.scan_requested.connect(self.scan_devices)
        self.config_editor.config_changed.connect(self.on_config_changed)
        layout.addWidget(self.config_editor)

    def _setup_logging(self):
        if self._ui_log_handler is not None:
            return

        handler = LogHandler(self.log_signal)
        handler.setLevel(logging.DEBUG)
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )
        handler.setFormatter(formatter)

        def _ui_log_filter(record: logging.LogRecord) -> bool:
            logger_name = str(record.name or "")
            if logger_name.startswith("src."):
                return record.levelno >= logging.INFO
            if logger_name.startswith("pyvisa"):
                return record.levelno >= logging.DEBUG
            return record.levelno >= logging.WARNING

        handler.addFilter(_ui_log_filter)

        root_logger = logging.getLogger()
        root_logger.setLevel(logging.DEBUG)
        logging.getLogger("pyvisa").setLevel(logging.DEBUG)

        root_logger.addHandler(handler)
        self._ui_log_handler = handler
        self.log_signal.connect(self.append_log)
        logger.info("UI logging initialized (verbose mode enabled for LabDAQ modules)")

    def append_log(self, msg):
        if not isinstance(msg, str):
            msg = str(msg)
        msg = ANSI_ESCAPE_RE.sub("", msg)
        if len(msg) > MAX_UI_LOG_MESSAGE_CHARS:
            msg = f"{msg[:MAX_UI_LOG_MESSAGE_CHARS]} ... [truncated]"

        self.log_view.append(self._format_log_html(msg))
        if self.log_auto_scroll.isChecked():
            scrollbar = self.log_view.verticalScrollBar()
            scrollbar.setValue(scrollbar.maximum())

    @staticmethod
    def _level_color(level: str) -> str:
        normalized = str(level or "").strip().upper()
        if normalized in {"ERROR", "CRITICAL"}:
            return "#ff6b7f"
        if normalized == "WARNING":
            return "#ffd166"
        if normalized == "DEBUG":
            return "#7fb3ff"
        return "#8df0c8"

    def _format_log_html(self, line: str) -> str:
        parts = [part.strip() for part in line.split("|", 3)]
        if len(parts) == 4:
            ts, level, logger_name, message = parts
        else:
            # Fallback for unexpected log format.
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            level = "INFO"
            logger_name = "ui"
            message = line

        level_color = self._level_color(level)
        ts_html = html.escape(ts)
        level_html = html.escape(level.upper()[:8])
        logger_html = html.escape(logger_name)
        msg_html = html.escape(message)

        return (
            f"<span style='color:#8ea2bc;'>{ts_html}</span> "
            f"<span style='color:{level_color}; font-weight:700; display:inline-block; min-width:88px;'>[{level_html}]</span> "
            f"<span style='color:#9fb4ce;'>{logger_html}</span> "
            f"<span style='color:#d7e3f1;'>{msg_html}</span>"
        )

    @staticmethod
    def _badge_style(tone: str) -> str:
        normalized = str(tone or "idle").strip().lower()
        styles = {
            "idle": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #2D3648; color: #C9D4E5;",
            "progress": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #2F3A4F; color: #8FD3FF;",
            "active": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #1E4A37; color: #7AE8B6;",
            "warn": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #4B3A21; color: #FFD166;",
            "error": "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #4A2330; color: #FF9AAE;",
        }
        return styles.get(normalized, styles["idle"])

    def _create_status_badge(self, text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(str(text))
        label.setMinimumWidth(110)
        label.setAlignment(QtCore.Qt.AlignCenter)
        label.setStyleSheet(self._badge_style("idle"))
        return label

    def _set_status_badge(self, label: QtWidgets.QLabel, text: str, tone: str) -> None:
        label.setText(str(text))
        label.setStyleSheet(self._badge_style(tone))

    def _update_runtime_badge(self) -> None:
        state = (self._acquisition_state or "idle").upper()
        if self._start_request_in_flight:
            if self._start_phase == "preflight":
                state = "PREFLIGHT"
                detail = "Performing preflight checks and preparing acquisition startup."
            elif self._start_phase == "awaiting_ack":
                state = "STARTING"
                detail = "Waiting for supervisor acknowledgement (slow devices may still be initializing)."
            else:
                state = "STARTING"
                detail = "Starting acquisition..."
            tone = "progress"
        elif self._acquisition_active:
            detail = "Acquisition running. Configuration controls are locked."
            tone = "active"
        else:
            detail = "Acquisition not active."
            tone = "idle"
        self._set_status_badge(self.run_state_value, state, tone)
        self.run_state_detail.setText(detail)

    def _set_start_phase(self, phase: str) -> None:
        self._start_phase = str(phase or "idle").strip().lower() or "idle"
        self._update_runtime_badge()

    @staticmethod
    def _status_state(status: dict | None) -> str:
        return service_state(status, "acquisition", default="unknown")

    def _status_indicates_active(self, status: dict | None) -> bool:
        state = self._status_state(status)
        alive = service_ready(status, "acquisition")
        if state in ACTIVE_ACQ_STATES:
            return True
        if alive and state not in {"idle", "stopped", "failed"}:
            return True
        return False

    def _status_indicates_ready(self, status: dict | None) -> bool:
        state = self._status_state(status)
        return bool(service_ready(status, "acquisition") and state == "running")

    def _show_start_error_modal(self, presentation: StartErrorPresentation) -> None:
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Critical)
        box.setWindowTitle(presentation.title)
        box.setText(presentation.message)
        if presentation.details:
            box.setDetailedText(presentation.details)
        box.exec_()

    def _refresh_start_button_state(self) -> None:
        has_devices = bool(self.config_editor.devices)
        has_signals = bool(self.config_editor.signals)
        can_run = (
            has_devices
            and has_signals
            and not self._acquisition_active
            and not self._start_request_in_flight
        )

        self.btn_start.setEnabled(can_run)
        reasons: list[str] = []
        if not has_devices:
            reasons.append("No devices")
        if not has_signals:
            reasons.append("No signals")
        if self._start_request_in_flight:
            reasons.append("Acquisition start in progress")
        if self._acquisition_active:
            reasons.append(f"Acquisition state: {self._acquisition_state}")
        if reasons:
            self.btn_start.setToolTip(f"Cannot start: {', '.join(reasons)}")
        else:
            self.btn_start.setToolTip("Start data acquisition")

    def _sync_runtime_controls(self, *, active: bool, state: str | None = None) -> None:
        self._acquisition_active = bool(active)
        if state:
            self._acquisition_state = state
        runtime_locked = self._acquisition_active or self._start_request_in_flight
        self.btn_stop.setEnabled(self._acquisition_active and not self._start_request_in_flight)
        self.btn_load.setEnabled(not runtime_locked)
        self.btn_clear_config.setEnabled(not runtime_locked)
        self.config_editor.set_runtime_locked(runtime_locked)
        self._refresh_start_button_state()
        self._update_runtime_badge()

    def _ensure_supervisor(self) -> bool:
        try:
            ensure_supervisor_running()
            return True
        except SupervisorClientError as exc:
            QtWidgets.QMessageBox.critical(self, "Supervisor Error", str(exc))
            logger.error("Failed to ensure supervisor: %s", exc)
            return False

    def _bootstrap_supervisor(self) -> None:
        thread = self._supervisor_bootstrap_thread
        if thread is not None and thread.isRunning():
            return
        thread = SupervisorBootstrapThread(self)
        thread.finished_signal.connect(self._on_supervisor_bootstrap_finished)
        thread.finished.connect(thread.deleteLater)
        self._supervisor_bootstrap_thread = thread
        self.status_bar.showMessage("Connecting to supervisor...")
        thread.start()

    def _on_supervisor_bootstrap_finished(self, ok: bool, error_text: str) -> None:
        self._supervisor_bootstrap_thread = None
        if ok:
            self.status_bar.showMessage("Supervisor connected", 3000)
            return
        logger.warning("Supervisor bootstrap failed: %s", error_text)
        self.status_bar.showMessage("Supervisor unavailable", 5000)

    def _start_service_status_stream(self) -> None:
        if self._service_status_subscriber is not None:
            return
        try:
            subscriber = ServiceStatusSubscriber()
            subscriber.start()
        except Exception as exc:
            logger.warning("Failed to start service status stream subscriber: %s", exc)
            self.service_status_hint.setText(
                "Service status stream unavailable. Falling back to supervisor polling."
            )
            return
        self._service_status_subscriber = subscriber

    def _process_service_status_messages(self) -> None:
        subscriber = self._service_status_subscriber
        processed = False
        if subscriber is not None:
            while True:
                try:
                    message = subscriber.message_queue.get_nowait()
                except Exception:
                    break
                processed = True
                self._last_service_message_s = time.time()
                if message.kind == "heartbeat" and isinstance(message.payload, ServiceHeartbeat):
                    self._service_registry[message.payload.identity.topic_key()] = message.payload
                elif message.kind == "event" and isinstance(message.payload, ServiceEvent):
                    self._handle_service_event(message.payload)
        if processed:
            if self._service_stream_degraded:
                logger.info("Service status stream recovered")
                self._service_stream_degraded = False
            self._apply_service_registry()
            return
        pruned = self._prune_stale_service_registry()
        now_s = time.time()
        stream_stale = (
            subscriber is None
            or (
                self._last_service_message_s > 0
                and (now_s - self._last_service_message_s) > SERVICE_STREAM_STALE_S
            )
        )
        if stream_stale and not self._service_stream_degraded:
            logger.warning("Service status stream is stale")
            self._service_stream_degraded = True
            self.service_status_hint.setText(
                "Service status stream stale. Falling back to supervisor polling."
            )
        if stream_stale and self._refresh_service_registry_from_status_fallback(now_s=now_s):
            self._apply_service_registry()
            return
        if pruned:
            self._apply_service_registry()
            return

    def _handle_service_event(self, event: ServiceEvent) -> None:
        if event.severity.lower() not in {"warning", "error", "critical"}:
            return
        kind = event.identity.kind.value
        display_name = event.identity.display_name or event.identity.instance_id
        logger.warning(
            "Service event [%s/%s] %s %s",
            kind,
            display_name,
            event.event,
            event.payload,
        )

    def _apply_service_registry(self) -> None:
        acquisition = next(
            (hb for hb in self._service_registry.values() if hb.identity.kind.value == "acquisition"),
            None,
        )
        recorder = next(
            (hb for hb in self._service_registry.values() if hb.identity.kind.value == "recorder"),
            None,
        )
        supervisor = next(
            (hb for hb in self._service_registry.values() if hb.identity.kind.value == "supervisor"),
            None,
        )
        live_plots = sorted(
            [hb for hb in self._service_registry.values() if hb.identity.kind.value == "live_plot"],
            key=lambda hb: hb.identity.group_id or hb.identity.instance_id,
        )
        psu = next((hb for hb in self._service_registry.values() if hb.identity.kind.value == "psu"), None)

        acq_state = acquisition.state.value if acquisition is not None else "idle"
        acq_running = acq_state in ACTIVE_ACQ_STATES and bool(acquisition.ready if acquisition else False)
        self._sync_runtime_controls(active=acq_running, state=acq_state)

        if acquisition is not None and acq_running:
            self._apply_runtime_context_from_heartbeat(acquisition)
            if not self._lease_timer.isActive():
                self._lease_timer.start()
        else:
            if self._lease_timer.isActive():
                self._lease_timer.stop()
            if self._active_run_context is not None:
                clear_runtime_log_context()
                self._active_run_context = None

        status_signature = (
            supervisor.state.value if supervisor else "missing",
            acq_state,
            recorder.state.value if recorder else "missing",
            tuple((hb.identity.group_id or "default", hb.state.value) for hb in live_plots),
            psu.state.value if psu else "disabled",
        )
        if status_signature != self._last_service_signature:
            logger.info(
                "Service status: supervisor=%s acquisition=%s recorder=%s live_plots=%s psu=%s",
                status_signature[0],
                status_signature[1],
                status_signature[2],
                ",".join(f"{gid}:{state}" for gid, state in status_signature[3]) or "-",
                status_signature[4],
            )
            self._last_service_signature = status_signature
        self._update_service_status_panel()

    def _apply_runtime_context_from_heartbeat(self, heartbeat: ServiceHeartbeat) -> None:
        if not heartbeat.run_id or not heartbeat.session_id or heartbeat.restart_attempt is None:
            return
        set_runtime_log_context(
            run_id=str(heartbeat.run_id),
            session_id=str(heartbeat.session_id),
            restart_attempt=int(heartbeat.restart_attempt),
        )
        self._active_run_context = {
            "run_id": str(heartbeat.run_id),
            "session_id": str(heartbeat.session_id),
            "restart_attempt": int(heartbeat.restart_attempt),
        }

    def _prune_stale_service_registry(self) -> bool:
        now_s = time.time()
        removed_keys: list[str] = []
        for key, heartbeat in list(self._service_registry.items()):
            try:
                age_s = max(0.0, now_s - float(heartbeat.timestamp_s))
            except (TypeError, ValueError):
                continue
            if age_s <= SERVICE_STREAM_STALE_S:
                continue
            if heartbeat.identity.kind.value == "live_plot" or heartbeat.state.value in {
                "stopped",
                "failed",
            }:
                removed_keys.append(key)
        for key in removed_keys:
            self._service_registry.pop(key, None)
        return bool(removed_keys)

    def _refresh_service_registry_from_status_fallback(self, *, now_s: float) -> bool:
        if (now_s - self._last_fallback_status_poll_s) < SERVICE_STATUS_FALLBACK_POLL_S:
            return False
        self._last_fallback_status_poll_s = now_s
        response = self._supervisor_command(
            COMMAND_STATUS,
            timeout_s=max(0.5, UI_SUPERVISOR_CALL_TIMEOUT_S),
            ensure_running=False,
            quiet=True,
        )
        if not response or not response.get("ok"):
            return False
        status = response.get("status", {})
        services = status.get("services") if isinstance(status, dict) else None
        if not isinstance(services, list):
            return False
        registry: dict[str, ServiceHeartbeat] = {}
        for raw in services:
            if not isinstance(raw, dict):
                continue
            try:
                heartbeat = ServiceHeartbeat.from_payload(raw)
            except Exception:
                continue
            registry[heartbeat.identity.topic_key()] = heartbeat
        if not registry:
            return False
        self._service_registry = registry
        self._last_service_message_s = now_s
        return True

    def _update_service_status_panel(self) -> None:
        if not self._service_registry:
            for badge in (
                self.service_supervisor_value,
                self.service_acquisition_value,
                self.service_recorder_value,
                self.service_live_plots_value,
                self.service_psu_value,
            ):
                self._set_status_badge(badge, "WAITING", "idle")
            self.service_status_hint.setText("Supervisor-owned services will appear here when heartbeats arrive.")
            return
        supervisor = next(
            (hb for hb in self._service_registry.values() if hb.identity.kind.value == "supervisor"),
            None,
        )
        acquisition = next(
            (hb for hb in self._service_registry.values() if hb.identity.kind.value == "acquisition"),
            None,
        )
        recorder = next(
            (hb for hb in self._service_registry.values() if hb.identity.kind.value == "recorder"),
            None,
        )
        live_plots = sorted(
            [hb for hb in self._service_registry.values() if hb.identity.kind.value == "live_plot"],
            key=lambda hb: hb.identity.group_id or hb.identity.instance_id,
        )
        psu = next((hb for hb in self._service_registry.values() if hb.identity.kind.value == "psu"), None)
        running_plots = sum(1 for hb in live_plots if hb.state.value == "running")
        supervisor_state = supervisor.state.value.upper() if supervisor else "MISSING"
        acquisition_state = acquisition.state.value.upper() if acquisition else "IDLE"
        recorder_state = recorder.state.value.upper() if recorder else "DISABLED"
        live_plot_text = f"{running_plots}/{len(live_plots)} RUNNING" if live_plots else "NONE"
        psu_state = psu.state.value.upper() if psu else "DISABLED"

        supervisor_tone = "active" if supervisor and supervisor.ready else "error"
        if supervisor and supervisor.state.value in {"starting", "stopping"}:
            supervisor_tone = "progress"
        acquisition_tone = "idle"
        if acquisition is not None:
            if acquisition.state.value == "running" and acquisition.ready:
                acquisition_tone = "active"
            elif acquisition.state.value in {"starting", "restarting", "stopping"}:
                acquisition_tone = "progress"
            elif acquisition.state.value == "failed":
                acquisition_tone = "error"
        recorder_tone = "idle"
        if recorder is not None:
            if recorder.state.value == "running" and recorder.ready:
                recorder_tone = "active"
            elif recorder.state.value in {"starting", "stopping"}:
                recorder_tone = "progress"
            elif recorder.state.value == "failed":
                recorder_tone = "error"
        if not live_plots:
            live_plot_tone = "idle"
        elif running_plots == len(live_plots):
            live_plot_tone = "active"
        elif running_plots > 0:
            live_plot_tone = "progress"
        else:
            live_plot_tone = "warn"
        psu_tone = "idle"
        if psu is not None:
            if psu.state.value == "running" and psu.ready:
                psu_tone = "active"
            elif psu.state.value in {"starting", "stopping"}:
                psu_tone = "progress"
            elif psu.state.value in {"failed", "degraded"}:
                psu_tone = "error"

        self._set_status_badge(self.service_supervisor_value, supervisor_state, supervisor_tone)
        self._set_status_badge(self.service_acquisition_value, acquisition_state, acquisition_tone)
        self._set_status_badge(self.service_recorder_value, recorder_state, recorder_tone)
        self._set_status_badge(self.service_live_plots_value, live_plot_text, live_plot_tone)
        self._set_status_badge(self.service_psu_value, psu_state, psu_tone)

        hint_parts: list[str] = []
        if live_plots:
            hint_parts.append(
                "Groups: "
                + ", ".join(
                    f"{hb.identity.group_id or 'default'}={hb.state.value.upper()}" for hb in live_plots
                )
            )
        if self._service_stream_degraded:
            hint_parts.append("Status stream stale")
        self.service_status_hint.setText(" | ".join(hint_parts) if hint_parts else "Services healthy.")

    def _supervisor_command(
        self,
        command: str,
        *,
        payload: dict | None = None,
        timeout_s: float = 4.0,
        ensure_running: bool = True,
        quiet: bool = False,
    ) -> dict | None:
        if ensure_running:
            if not self._ensure_supervisor():
                return None
        effective_timeout = timeout_s
        if quiet and not ensure_running:
            effective_timeout = min(timeout_s, UI_SUPERVISOR_CALL_TIMEOUT_S)
        if not quiet:
            logger.debug(
                "Supervisor command send command=%s timeout=%.2fs ensure_running=%s",
                command,
                effective_timeout,
                ensure_running,
            )
        try:
            response = send_supervisor_command(
                command,
                payload=payload,
                timeout_s=effective_timeout,
            )
            if not quiet:
                if isinstance(response, dict) and response.get("ok"):
                    logger.debug("Supervisor command '%s' acknowledged", command)
                else:
                    logger.warning(
                        "Supervisor command '%s' returned non-ok response: %s", command, response
                    )
            return response
        except SupervisorClientError as exc:
            if not quiet:
                logger.error("Supervisor command '%s' failed: %s", command, exc)
            return None

    def _wait_for_running_status(
        self, timeout_s: float, *, status_prefix: str | None = None
    ) -> dict | None:
        timeout_value = max(0.0, float(timeout_s))
        started = time.time()
        deadline = started + timeout_value
        while time.time() < deadline:
            response = self._supervisor_command(
                COMMAND_STATUS,
                timeout_s=max(0.5, UI_SUPERVISOR_CALL_TIMEOUT_S),
                ensure_running=False,
                quiet=True,
            )
            if response and response.get("ok"):
                status = response.get("status", {})
                if self._status_indicates_ready(status):
                    return status
            if status_prefix and timeout_value > 0:
                elapsed_s = min(timeout_value, max(0.0, time.time() - started))
                self.status_bar.showMessage(
                    f"{status_prefix} ({elapsed_s:.0f}/{timeout_value:.0f}s)..."
                )
            QtWidgets.QApplication.processEvents()
            time.sleep(UI_START_RECONCILE_POLL_S)
        return None

    def _is_acquisition_running(self) -> bool:
        response = self._supervisor_command(
            COMMAND_STATUS,
            timeout_s=0.25,
            ensure_running=False,
            quiet=True,
        )
        if not response or not response.get("ok"):
            return self._acquisition_active
        status = response.get("status", {})
        state = self._status_state(status)
        self._acquisition_state = state
        return self._status_indicates_active(status)

    def _send_ui_lease(self) -> None:
        if not self._acquisition_active:
            return
        response = self._supervisor_command(
            COMMAND_UI_LEASE,
            payload={"ui_pid": os.getpid()},
            timeout_s=UI_SUPERVISOR_CALL_TIMEOUT_S,
            ensure_running=False,
            quiet=True,
        )
        if response and response.get("ok"):
            if self._lease_degraded:
                logger.info("UI lease heartbeat recovered")
                self._lease_degraded = False
            self._last_lease_warning_s = 0.0
            return
        self._lease_degraded = True
        now_s = time.time()
        if now_s - self._last_lease_warning_s >= 10.0:
            logger.warning("UI lease heartbeat not acknowledged by supervisor")
            self._last_lease_warning_s = now_s

    def _apply_runtime_context_from_status(self, status: dict) -> None:
        context = run_context(status)
        run_id = context.get("run_id")
        session_id = context.get("session_id")
        restart_attempt_raw = context.get("restart_attempt")
        try:
            restart_attempt = int(restart_attempt_raw)
        except (TypeError, ValueError):
            restart_attempt = None

        if not run_id or not session_id or restart_attempt is None:
            clear_runtime_log_context()
            self._active_run_context = None
            return

        set_runtime_log_context(
            run_id=str(run_id),
            session_id=str(session_id),
            restart_attempt=restart_attempt,
        )
        self._active_run_context = {
            "run_id": str(run_id),
            "session_id": str(session_id),
            "restart_attempt": restart_attempt,
        }

    def _write_run_snapshot(self, config_dict: dict) -> Path:
        run_dir = resolve_run_configs_dir(extract_csv_output_directory(config_dict))
        run_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = (run_dir / f"run_snapshot_{stamp}.yaml").resolve()
        with open(path, "w", encoding="utf-8") as fh:
            yaml.dump(config_dict, fh, sort_keys=False)
        return path

    def _shutdown_supervisor_on_exit(self) -> bool:
        try:
            response = send_supervisor_command(
                COMMAND_SHUTDOWN_SUPERVISOR,
                timeout_s=2.0,
            )
        except SupervisorClientError as exc:
            logger.info("Supervisor already unavailable during UI exit: %s", exc)
            return True
        if not response.get("ok"):
            logger.warning(
                "Supervisor shutdown request on UI exit failed: %s",
                response.get("error"),
            )
            return False

        deadline = time.time() + 5.0
        while time.time() < deadline:
            QtWidgets.QApplication.processEvents()
            if not supervisor_is_running(timeout_s=0.4):
                return True
            time.sleep(0.1)
        logger.warning("Supervisor still reachable after UI exit shutdown request")
        return False

    def scan_devices(self):
        if self._is_acquisition_running():
            self._sync_runtime_controls(active=True, state=self._acquisition_state)
            QtWidgets.QMessageBox.warning(
                self, "Busy", "Please stop acquisition before scanning for devices."
            )
            return

        self.status_bar.showMessage("Scanning devices...")
        self.config_editor.btn_scan.setEnabled(False)

        # Show a progress dialog
        self.progress = QtWidgets.QProgressDialog(
            "Scanning for VISA resources...", "Cancel", 0, 0, self
        )
        self.progress.setWindowModality(QtCore.Qt.WindowModal)
        self.progress.setWindowFlags(
            self.progress.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint
        )
        self.progress.canceled.connect(self.on_scan_canceled)
        self.progress.show()

        self.scan_thread = DeviceScanThread(self.scanner)
        self.scan_thread.finished_signal.connect(self.on_scan_finished)
        self.scan_thread.error_signal.connect(self.on_scan_error)
        self.scan_thread.start()

    def on_scan_canceled(self):
        if self.scan_thread and self.scan_thread.isRunning():
            self.scan_thread.terminate()
            self.scan_thread.wait()

        self.config_editor.btn_scan.setEnabled(True)
        self.status_bar.showMessage("Scan canceled")
        logger.info("Device scan canceled by user")

    def on_scan_finished(self, devices):
        self.progress.close()
        self.config_editor.btn_scan.setEnabled(True)
        self.config_editor.set_devices(devices)
        self.status_bar.showMessage(f"Found {len(devices)} devices")
        QtWidgets.QMessageBox.information(self, "Scan Complete", f"Found {len(devices)} devices.")

    def on_scan_error(self, error_msg):
        self.progress.close()
        self.config_editor.btn_scan.setEnabled(True)
        self.status_bar.showMessage(f"Scan failed: {error_msg}")
        logger.error(f"Scan failed: {error_msg}")
        QtWidgets.QMessageBox.critical(self, "Scan Failed", f"Error during scan: {error_msg}")

    def on_config_changed(self):
        self.config_dirty = True
        title = f"LabDAQ Control Center {VERSION}"
        if self.current_config_path:
            title += f" - {self.current_config_path.name}"
        title += " (unsaved configuration changes)"
        self.setWindowTitle(title)
        self._refresh_start_button_state()

    def closeEvent(self, event):
        if self.config_dirty:
            reply = QtWidgets.QMessageBox.question(
                self,
                "Unsaved Changes",
                "You have unsaved configuration changes. Do you want to save them before exiting?",
                QtWidgets.QMessageBox.Save
                | QtWidgets.QMessageBox.Discard
                | QtWidgets.QMessageBox.Cancel,
                QtWidgets.QMessageBox.Save,
            )

            if reply == QtWidgets.QMessageBox.Save:
                if not self._save_on_exit():
                    event.ignore()
                    return
            elif reply == QtWidgets.QMessageBox.Cancel:
                event.ignore()
                return

        if self._is_acquisition_running():
            reply = QtWidgets.QMessageBox.question(
                self,
                "Acquisition Running",
                "Acquisition is running. Closing Main UI will stop acquisition.\nDo you want to stop and exit?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                event.ignore()
                return

            logger.info("Stopping acquisition due to intentional UI close")
            self.stop_acquisition(reason="ui_intentional_close")

            deadline = time.time() + 8.0
            while time.time() < deadline:
                QtWidgets.QApplication.processEvents()
                if not self._is_acquisition_running():
                    break
                time.sleep(0.1)
            if self._is_acquisition_running():
                QtWidgets.QMessageBox.warning(
                    self,
                    "Stop Pending",
                    "Acquisition did not confirm stop yet. Try again in a few seconds.",
                )
                event.ignore()
                return
        logger.info("Shutting down supervisor due to intentional UI close")
        if not self._shutdown_supervisor_on_exit():
            QtWidgets.QMessageBox.warning(
                self,
                "Shutdown Pending",
                "Supervisor did not confirm shutdown yet. Try again in a few seconds.",
            )
            event.ignore()
            return
        subscriber = self._service_status_subscriber
        if subscriber is not None:
            subscriber.stop()
            self._service_status_subscriber = None
        event.accept()

    def _save_on_exit(self) -> bool:
        """
        Save logic for exit.
        Returns True if saved successfully (or user cancelled save-as), False if error.
        """
        try:
            config = self.config_editor.get_full_config()

            if self.current_config_path:
                # Auto-generate name
                timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                stem = self.current_config_path.stem
                # Avoid stacking "-edited-..."
                if "-edited-" in stem:
                    stem = stem.split("-edited-")[0]

                new_name = f"{stem}-edited-{timestamp}.yaml"
                save_path = self.current_config_path.parent / new_name

                with open(save_path, "w") as f:
                    yaml.dump(config, f, sort_keys=False)

                logger.info(f"Auto-saved config to {save_path}")
                QtWidgets.QMessageBox.information(
                    self, "Saved", f"Configuration saved to:\n{save_path.name}"
                )
                return True
            else:
                # New config, ask for location
                return self.save_config()
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Save Error", str(e))
            return False

    def load_config(self):
        if self._is_acquisition_running():
            self._sync_runtime_controls(active=True, state=self._acquisition_state)
            QtWidgets.QMessageBox.warning(
                self,
                "Busy",
                "Stop acquisition before loading a different configuration.",
            )
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load Config", "", "YAML Files (*.yaml *.yml)"
        )
        if path:
            try:
                load_system_config(Path(path))
                with open(path, "r", encoding="utf-8") as f:
                    config = yaml.safe_load(f)
                self.config_editor.set_config_source_path(path)
                self.config_editor.load_config(config)

                self.current_config_path = Path(path)
                self.config_dirty = False
                self.setWindowTitle(
                    f"LabDAQ Control Center {VERSION} - {self.current_config_path.name}"
                )
                self.status_bar.showMessage(f"Loaded {path}")
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Error", str(e))

    def save_config(self) -> bool:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Config", "", "YAML Files (*.yaml *.yml)"
        )
        if path:
            try:
                config = self.config_editor.get_full_config()
                with open(path, "w") as f:
                    yaml.dump(config, f, sort_keys=False)

                self.current_config_path = Path(path)
                self.config_editor.set_config_source_path(path)
                self.config_dirty = False
                self.setWindowTitle(
                    f"LabDAQ Control Center {VERSION} - {self.current_config_path.name}"
                )
                self.status_bar.showMessage(f"Saved {path}")
                return True
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Error", str(e))
                return False
        return False

    def clear_config(self) -> None:
        if self._is_acquisition_running():
            self._sync_runtime_controls(active=True, state=self._acquisition_state)
            QtWidgets.QMessageBox.warning(
                self,
                "Busy",
                "Stop acquisition before clearing configuration.",
            )
            return

        reply = QtWidgets.QMessageBox.question(
            self,
            "Clear Configuration",
            (
                "This will remove all devices, signals, plugins, plots, and groups,\n"
                "and reset UI/csv/notification/debug settings to defaults.\n\n"
                "Do you want to continue?"
            ),
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return

        self.config_editor.clear_configuration()
        self.current_config_path = None
        self.config_editor.set_config_source_path(None)
        self.on_config_changed()
        self.status_bar.showMessage("Configuration cleared")

    def _log_notification_configuration(
        self,
        config_dict: dict,
        *,
        runtime_notification_secrets: dict | None = None,
    ) -> None:
        notifications = config_dict.get("notifications", {})
        if not isinstance(notifications, dict) or not notifications.get("enabled", False):
            logger.info("Notifications disabled for this run")
            return

        recipients = notifications.get("recipients", [])
        if not isinstance(recipients, list):
            recipients = []
        recipients_text = (
            ",".join(str(item).strip() for item in recipients if str(item).strip()) or "-"
        )

        smtp = notifications.get("smtp", {})
        if not isinstance(smtp, dict):
            smtp = {}

        logger.info(
            "Notifications enabled recipients=%s host=%s port=%s starttls=%s from=%s",
            recipients_text,
            smtp.get("host") or "-",
            smtp.get("port") or "-",
            bool(smtp.get("use_starttls", DEFAULT_NOTIFICATION_SMTP_USE_STARTTLS)),
            smtp.get("from_addr") or "-",
        )

        username = str(smtp.get("username") or "").strip()
        runtime_notification_secrets = runtime_notification_secrets or {}
        smtp_password = str(runtime_notification_secrets.get("smtp_password") or "")
        if username and not smtp_password:
            logger.warning("Notifications SMTP auth configured but no runtime password was entered")
        elif username:
            logger.info("Notifications SMTP runtime password is present at acquisition start")

    def start_acquisition(self):
        if self._start_request_in_flight:
            self.status_bar.showMessage("Acquisition start already in progress...")
            return
        if self._is_acquisition_running():
            self._sync_runtime_controls(active=True, state=self._acquisition_state)
            QtWidgets.QMessageBox.information(
                self,
                "Acquisition Already Running",
                "An acquisition session is already active. Stop it before starting a new run.",
            )
            return

        self._start_request_in_flight = True
        self._set_start_phase("preflight")
        self._sync_runtime_controls(active=False, state="starting")
        self.status_bar.showMessage("Running preflight checks...")
        logger.info("Acquisition start requested; running preflight checks")
        QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)

        try:
            try:
                config_dict = self.config_editor.get_full_config()
                notification_runtime_secrets = self.config_editor.get_notification_runtime_secrets()
                if not config_dict.get("devices"):
                    logger.warning("Acquisition preflight failed: no devices configured")
                    QtWidgets.QMessageBox.warning(
                        self, "Config Error", "No devices configured. Please add a device."
                    )
                    self._sync_runtime_controls(active=False, state="idle")
                    return
                if not config_dict.get("signals"):
                    logger.warning("Acquisition preflight failed: no signals configured")
                    QtWidgets.QMessageBox.warning(
                        self, "Config Error", "No signals configured. Please add a signal."
                    )
                    self._sync_runtime_controls(active=False, state="idle")
                    return

                self._log_notification_configuration(
                    config_dict,
                    runtime_notification_secrets=notification_runtime_secrets,
                )
                snapshot_path = self._write_run_snapshot(config_dict)
                logger.info("Saved run config snapshot to %s", snapshot_path)
            except Exception as e:
                logger.exception("Acquisition preflight failed: invalid configuration")
                QtWidgets.QMessageBox.critical(self, "Config Error", f"Invalid configuration: {e}")
                self._sync_runtime_controls(active=False, state="idle")
                return

            self._set_start_phase("awaiting_ack")
            self.status_bar.showMessage(
                "Preflight passed. Sending start request (slow GPIB devices may take up to ~1 minute)..."
            )
            logger.info("Preflight passed; sending start request to supervisor")
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)
            thread = AcquisitionStartThread(
                payload={
                    "config_path": str(snapshot_path),
                    "ui_pid": os.getpid(),
                    "ui_command": build_labdaq_command("gui"),
                    "notification_secrets": notification_runtime_secrets,
                },
                start_timeout_s=UI_START_RUN_TIMEOUT_S,
                reconcile_timeout_s=UI_START_RECONCILE_TIMEOUT_S,
                poll_interval_s=UI_START_RECONCILE_POLL_S,
                parent=self,
            )
            thread.progress_signal.connect(self._on_start_progress)
            thread.finished_signal.connect(self._on_start_acquisition_finished)
            thread.finished.connect(thread.deleteLater)
            self._start_thread = thread
            thread.start()
            return
        finally:
            if self._start_thread is None:
                self._start_request_in_flight = False
                self._set_start_phase("idle")
                self._sync_runtime_controls(
                    active=self._acquisition_active, state=self._acquisition_state
                )

    def _on_start_progress(self, label: str, elapsed_s: float, total_s: float) -> None:
        if not self._start_request_in_flight:
            return
        self.status_bar.showMessage(f"{label} ({elapsed_s:.0f}/{total_s:.0f}s)...")

    def _on_start_acquisition_finished(self, result: AcquisitionStartResult) -> None:
        self._start_thread = None
        try:
            if result.outcome == "started":
                if result.delayed_ack:
                    logger.warning(
                        "start_run acknowledgement missing, but acquisition is running; reconciling UI state"
                    )
                else:
                    logger.info("Supervisor acknowledged acquisition start")
                status = result.status if isinstance(result.status, dict) else {}
                if status:
                    self._apply_runtime_context_from_status(status)
                resolved_state = self._status_state(status)
                self._sync_runtime_controls(
                    active=True,
                    state=resolved_state if resolved_state != "unknown" else "running",
                )
                self.status_bar.showMessage(result.status_message or "Acquisition running...")
                if not self._lease_timer.isActive():
                    self._lease_timer.start()
                return

            presentation = result.presentation or map_start_error(None)
            self._show_start_error_modal(presentation)
            clear_runtime_log_context()
            self._active_run_context = None
            self._sync_runtime_controls(active=False, state="idle")
            self.status_bar.showMessage(result.status_message or "Failed to start acquisition")
        finally:
            self._start_request_in_flight = False
            self._set_start_phase("idle")
            self._sync_runtime_controls(
                active=self._acquisition_active, state=self._acquisition_state
            )

    def stop_acquisition(self, *, reason: str = "ui_stop") -> None:
        response = self._supervisor_command(
            COMMAND_STOP_RUN,
            payload={"reason": reason},
            timeout_s=5.0,
        )
        if response and response.get("ok"):
            # Keep UI locked until supervisor status confirms full stop.
            self._sync_runtime_controls(active=True, state="stopping")
            self.status_bar.showMessage("Stopping acquisition...")
        else:
            self.status_bar.showMessage("Stop request sent; waiting for supervisor...")
        clear_runtime_log_context()
        self._active_run_context = None

    def spawn_tool(self, tool_name):
        if tool_name == "PSU Ramping":
            if self._psu_window is None:
                self._psu_window = PsuControlWindow(self)
                self._psu_window.setAttribute(QtCore.Qt.WA_DeleteOnClose, True)
                self._psu_window.destroyed.connect(self._on_psu_window_destroyed)
            self._psu_window.show()
            self._psu_window.raise_()
            self._psu_window.activateWindow()
            return
        QtWidgets.QMessageBox.information(self, "Tool", f"Spawning {tool_name}...\n(Not implemented yet)")

    def _on_psu_window_destroyed(self) -> None:
        self._psu_window = None

    def _default_csv_browser_dir(self) -> str:
        try:
            config = self.config_editor.get_full_config()
            csv_config = config.get("csv_sink", {})
            directory = Path(str(csv_config.get("directory") or "data"))
            if not directory.is_absolute():
                directory = Path.cwd() / directory
            return str(directory.resolve())
        except Exception:
            return str(Path.cwd())

    def open_csv_verticalize_dialog(self) -> None:
        if self._csv_verticalize_thread and self._csv_verticalize_thread.isRunning():
            QtWidgets.QMessageBox.information(
                self,
                "CSV Conversion Running",
                "A CSV verticalization job is already running.",
            )
            return

        input_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Select LabDAQ CSV",
            self._default_csv_browser_dir(),
            "CSV Files (*.csv)",
        )
        if not input_path:
            return

        source = Path(input_path)
        output_path = build_verticalized_csv_path(source)
        self._start_csv_verticalize_job(source, output_path)

    def _start_csv_verticalize_job(self, input_path: Path, output_path: Path) -> None:
        self.btn_verticalize_csv.setEnabled(False)
        self.status_bar.showMessage(f"Preparing CSV conversion for {input_path.name}...")

        progress = QtWidgets.QProgressDialog("Counting input rows...", "Cancel", 0, 1000, self)
        progress.setWindowTitle("Verticalize CSV")
        progress.setWindowModality(QtCore.Qt.WindowModal)
        progress.setWindowFlags(progress.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setMinimumWidth(460)
        progress.setValue(0)
        progress.show()
        self._csv_verticalize_progress = progress

        thread = CsvVerticalizeThread(str(input_path), str(output_path))
        thread.progress_signal.connect(self._on_csv_verticalize_progress)
        thread.finished_signal.connect(self._on_csv_verticalize_finished)
        thread.error_signal.connect(self._on_csv_verticalize_error)
        thread.cancelled_signal.connect(self._on_csv_verticalize_cancelled)
        progress.canceled.connect(thread.cancel)

        self._csv_verticalize_thread = thread
        thread.start()

    def _on_csv_verticalize_progress(self, progress: CsvVerticalizationProgress) -> None:
        dialog = self._csv_verticalize_progress
        if dialog is None:
            return

        percent = max(0.0, min(100.0, progress.overall_progress * 100.0))
        dialog.setValue(int(round(progress.overall_progress * 1000)))
        eta_text = format_eta_seconds(progress.eta_s)
        dialog.setLabelText(f"{progress.message}\nProgress: {percent:.1f}%   ETA: {eta_text}")
        self.status_bar.showMessage(progress.message)

    def _on_csv_verticalize_finished(self, output_path: str) -> None:
        output = Path(output_path)
        self._teardown_csv_verticalize_job()
        self.status_bar.showMessage(f"CSV verticalized to {output.name}")
        logger.info("CSV verticalization completed: %s", output)
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("CSV Conversion Complete")
        box.setIcon(QtWidgets.QMessageBox.Information)
        box.setText(f"Created:\n{output}")
        open_button = box.addButton("Open", QtWidgets.QMessageBox.ActionRole)
        box.addButton(QtWidgets.QMessageBox.Close)
        box.exec_()
        if box.clickedButton() is open_button:
            self._open_file_with_default_app(output)

    def _on_csv_verticalize_error(self, error_msg: str) -> None:
        self._teardown_csv_verticalize_job()
        self.status_bar.showMessage("CSV conversion failed")
        logger.error("CSV verticalization failed: %s", error_msg)
        QtWidgets.QMessageBox.critical(
            self,
            "CSV Conversion Failed",
            error_msg,
        )

    def _on_csv_verticalize_cancelled(self) -> None:
        self._teardown_csv_verticalize_job()
        self.status_bar.showMessage("CSV conversion cancelled")
        logger.info("CSV verticalization cancelled by user")

    def _teardown_csv_verticalize_job(self) -> None:
        if self._csv_verticalize_progress is not None:
            self._csv_verticalize_progress.close()
            self._csv_verticalize_progress.deleteLater()
            self._csv_verticalize_progress = None
        if self._csv_verticalize_thread is not None:
            self._csv_verticalize_thread.wait(100)
            self._csv_verticalize_thread.deleteLater()
            self._csv_verticalize_thread = None
        self.btn_verticalize_csv.setEnabled(True)

    def _open_file_with_default_app(self, path: Path) -> None:
        try:
            import platform
            import subprocess

            if platform.system() == "Windows":
                os.startfile(str(path))
            elif platform.system() == "Darwin":
                subprocess.run(["open", str(path)], check=False)
            else:
                subprocess.run(["xdg-open", str(path)], check=False)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(
                self,
                "Open Failed",
                f"Failed to open file:\n{path}\n\n{exc}",
            )
            logger.error("Failed to open generated CSV %s: %s", path, exc)

    def open_data_folder(self):
        """Open the data folder in file explorer."""
        try:
            # Get the data directory from config, default to "data"
            config = self.config_editor.get_full_config()
            csv_config = config.get("csv_sink", {})
            data_dir = csv_config.get("directory", "data")

            # Make it absolute if relative
            data_path = Path(data_dir)
            if not data_path.is_absolute():
                data_path = Path.cwd() / data_path

            # Create directory if it doesn't exist
            data_path.mkdir(parents=True, exist_ok=True)

            # Open in file explorer (cross-platform)
            import platform
            import subprocess

            if platform.system() == "Windows":
                subprocess.run(["explorer", str(data_path.absolute())], check=False)
            elif platform.system() == "Darwin":  # macOS
                subprocess.run(["open", str(data_path.absolute())], check=False)
            else:  # Linux
                subprocess.run(["xdg-open", str(data_path.absolute())], check=False)

            logger.info(f"Opened data folder: {data_path.absolute()}")

        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Error", f"Failed to open data folder: {e}")
            logger.error(f"Failed to open data folder: {e}")

    def show_about(self):
        msg = QtWidgets.QMessageBox(self)
        msg.setWindowTitle("About LabDAQ")
        msg.setTextFormat(QtCore.Qt.RichText)
        msg.setText(
            f"<h3>LabDAQ {VERSION}</h3>"
            f"<p>{DESCRIPTION}</p>"
            f"<p><b>Author:</b> {AUTHOR}<br>"
            f"<b>Contact:</b> <a href='mailto:{EMAILS.split(', ')[0]}'>{EMAILS.split(', ')[0]}</a><br>"
            f"{EMAILS.split(', ')[1]}</p>"
            f"<p><i>{RELEASE_DATE}</i><br>Prerelease version</p>"
        )
        msg.exec_()


def main():
    # Determine if we're running as a deployed build
    is_deployed = hasattr(sys, "_MEIPASS")

    # Setup logging with file output for deployed builds
    from src.core.logging_config import setup_colored_logging

    log_file = setup_colored_logging(
        level=logging.DEBUG,
        enable_file_logging=is_deployed,  # Always log to file in deployed builds
    )
    logger.debug("Console debug logging enabled for UI startup")

    multiprocessing.freeze_support()
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("LabDAQ")

    # Apply theme
    apply_modern_theme(app)

    # Set application icon - PyInstaller image path)
    if hasattr(sys, "_MEIPASS"):
        icon_path = Path(sys._MEIPASS) / "labdaq.ico"
    else:
        icon_path = Path("labdaq.ico")

    if icon_path.exists():
        app.setWindowIcon(QtGui.QIcon(str(icon_path.absolute())))

    window = MainWindow()

    # Show log file location for deployed builds
    if log_file:
        logger.info(f"Session log file: {log_file}")
        window.status_bar.showMessage(f"Logging to: {log_file}", 10000)

    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
