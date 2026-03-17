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
from src.core.acquisition.scanner import DeviceScanner
from src.core.logging_config import clear_runtime_log_context, set_runtime_log_context
from src.core.output_paths import extract_csv_output_directory, resolve_run_configs_dir
from src.core.services.protocol import (
    SupervisorClientError,
    build_labdaq_command,
    ensure_supervisor_running,
    send_supervisor_command,
)
from src.core.utilities.csv_verticalize import (
    CsvVerticalizationProgress,
    build_verticalized_csv_path,
)
from src.ui.config_editor import ConfigEditorWidget
from src.ui.main_window_helpers import (
    CsvVerticalizeThread,
    DeviceScanThread,
    LogHandler,
    StartErrorPresentation,
    format_eta_seconds,
    map_start_error,
    map_start_error_response,
)
from src.ui.theme import apply_modern_theme

logger = logging.getLogger(__name__)

VERSION = "v0.9.5-beta"
RELEASE_DATE = "23 January 2026"
AUTHOR = "Matej Konopik"
EMAILS = "matej.konopik@cern.ch, matejkonopik@gmail.com"
DESCRIPTION = "Data acquisition system for EP Magnet R&D team at CERN"
MAX_UI_LOG_LINES = 5000
MAX_UI_LOG_MESSAGE_CHARS = 1200
UI_SUPERVISOR_CALL_TIMEOUT_S = 0.15
UI_SUPERVISOR_BACKOFF_BASE_S = 2.0
UI_SUPERVISOR_BACKOFF_MAX_S = 15.0
UI_START_RUN_TIMEOUT_S = 45.0
UI_START_RECONCILE_TIMEOUT_S = 75.0
UI_START_RECONCILE_POLL_S = 0.3
ACTIVE_ACQ_STATES = {"starting", "running", "restarting", "stopping"}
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
        self._status_probe_backoff_s = 0.0
        self._next_status_probe_s = 0.0
        self._status_poll_degraded = False
        self._last_status_failure_log_s = 0.0
        self._last_status_signature: Optional[tuple] = None
        self._ui_log_handler: Optional[LogHandler] = None
        self._csv_verticalize_thread: Optional[CsvVerticalizeThread] = None
        self._csv_verticalize_progress: Optional[QtWidgets.QProgressDialog] = None

        self._lease_timer = QtCore.QTimer(self)
        self._lease_timer.setInterval(1000)
        self._lease_timer.timeout.connect(self._send_ui_lease)

        self._status_timer = QtCore.QTimer(self)
        self._status_timer.setInterval(1500)
        self._status_timer.timeout.connect(self._poll_supervisor_status)
        self._status_timer.start()

        self._setup_ui()
        self._setup_logging()
        self._sync_runtime_controls(active=False, state="idle")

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

        # Utilities Panel
        utilities_group = QtWidgets.QGroupBox("Utilities")
        utilities_layout = QtWidgets.QGridLayout()
        utilities_layout.setSpacing(8)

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

        utilities_layout.addWidget(btn_data_folder, 0, 0)
        utilities_layout.addWidget(btn_verticalize_csv, 0, 1)
        utilities_group.setLayout(utilities_layout)
        layout.addWidget(utilities_group)

        tools_group = QtWidgets.QGroupBox("Tools")
        tools_layout = QtWidgets.QHBoxLayout(tools_group)
        tools_layout.setSpacing(8)

        btn_psu = QtWidgets.QPushButton("PSU Ramping")
        btn_psu.clicked.connect(lambda: self.spawn_tool("PSU Ramping"))
        btn_psu.setMinimumHeight(36)

        tools_layout.addWidget(btn_psu)
        tools_layout.addStretch(1)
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
        self.config_editor.scan_requested.connect(self.scan_devices)
        self.config_editor.config_changed.connect(self.on_config_changed)
        layout.addWidget(self.config_editor)

    def _setup_logging(self):
        if self._ui_log_handler is not None:
            return

        handler = LogHandler(self.log_signal)
        handler.setLevel(logging.INFO)
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )
        handler.setFormatter(formatter)

        def _ui_log_filter(record: logging.LogRecord) -> bool:
            logger_name = str(record.name or "")
            if logger_name.startswith("src."):
                return record.levelno >= logging.INFO
            return record.levelno >= logging.WARNING

        handler.addFilter(_ui_log_filter)

        root_logger = logging.getLogger()
        root_logger.setLevel(logging.INFO)
        logging.getLogger("pyvisa").setLevel(logging.INFO)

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
            style = "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #2F3A4F; color: #8FD3FF;"
        elif self._acquisition_active:
            detail = "Acquisition running. Configuration controls are locked."
            style = "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #1E4A37; color: #7AE8B6;"
        else:
            detail = "Acquisition not active."
            style = "font-weight: 700; border-radius: 10px; padding: 4px 10px; background: #2D3648; color: #C9D4E5;"
        self.run_state_value.setText(state)
        self.run_state_value.setStyleSheet(style)
        self.run_state_detail.setText(detail)

    def _set_start_phase(self, phase: str) -> None:
        self._start_phase = str(phase or "idle").strip().lower() or "idle"
        self._update_runtime_badge()

    @staticmethod
    def _status_state(status: dict | None) -> str:
        if not isinstance(status, dict):
            return "unknown"
        return str(status.get("acq_state", "unknown")).strip().lower() or "unknown"

    def _status_indicates_active(self, status: dict | None) -> bool:
        state = self._status_state(status)
        alive = bool(status.get("acq_alive")) if isinstance(status, dict) else False
        if state in ACTIVE_ACQ_STATES:
            return True
        if alive and state not in {"idle", "stopped", "failed"}:
            return True
        return False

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
                "status",
                timeout_s=max(0.5, UI_SUPERVISOR_CALL_TIMEOUT_S),
                ensure_running=False,
                quiet=True,
            )
            if response and response.get("ok"):
                status = response.get("status", {})
                if self._status_indicates_active(status):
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
            "status",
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
            "ui_lease",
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
        run_id = status.get("run_id")
        session_id = status.get("session_id")
        restart_attempt_raw = status.get("restart_attempt")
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

    def _poll_supervisor_status(self) -> None:
        now_s = time.time()
        if (not self._acquisition_active) and now_s < self._next_status_probe_s:
            return

        response = self._supervisor_command(
            "status",
            timeout_s=UI_SUPERVISOR_CALL_TIMEOUT_S,
            ensure_running=False,
            quiet=True,
        )
        if not response or not response.get("ok"):
            if self._acquisition_active:
                if not self._status_poll_degraded:
                    logger.warning(
                        "Supervisor status polling unavailable during active acquisition; using last known state"
                    )
                    self._status_poll_degraded = True
                    self._last_status_failure_log_s = now_s
                elif now_s - self._last_status_failure_log_s >= 10.0:
                    logger.warning("Supervisor status polling still unavailable")
                    self._last_status_failure_log_s = now_s
            if not self._acquisition_active:
                if self._status_probe_backoff_s <= 0.0:
                    self._status_probe_backoff_s = UI_SUPERVISOR_BACKOFF_BASE_S
                else:
                    self._status_probe_backoff_s = min(
                        UI_SUPERVISOR_BACKOFF_MAX_S,
                        self._status_probe_backoff_s * 2.0,
                    )
                self._next_status_probe_s = now_s + self._status_probe_backoff_s
            return

        if self._status_poll_degraded:
            logger.info("Supervisor status polling recovered")
            self._status_poll_degraded = False
        self._status_probe_backoff_s = 0.0
        self._next_status_probe_s = 0.0
        status = response.get("status", {})
        acq_state = self._status_state(status)
        acq_running = self._status_indicates_active(status)
        status_signature = (
            acq_state,
            bool(status.get("acq_alive")),
            str(status.get("ui_state") or "-"),
            str(status.get("restart_attempt") or "0"),
            str(status.get("acq_devices_healthy") or "0"),
            str(status.get("acq_devices_degraded") or "0"),
            str(status.get("acq_devices_restarting") or "0"),
            str(status.get("acq_devices_unavailable") or "0"),
        )
        if status_signature != self._last_status_signature:
            logger.info(
                "Supervisor status: acq_state=%s alive=%s ui_state=%s restart=%s devices(H/D/R/U)=%s/%s/%s/%s",
                status_signature[0],
                status_signature[1],
                status_signature[2],
                status_signature[3],
                status_signature[4],
                status_signature[5],
                status_signature[6],
                status_signature[7],
            )
            self._last_status_signature = status_signature
        self._sync_runtime_controls(active=acq_running, state=acq_state)

        if acq_running:
            if self._active_run_context is None:
                self._apply_runtime_context_from_status(status)
            if not self._lease_timer.isActive():
                self._lease_timer.start()
        else:
            if self._lease_timer.isActive():
                self._lease_timer.stop()
            if self._active_run_context is not None:
                clear_runtime_log_context()
                self._active_run_context = None

    def _write_run_snapshot(self, config_dict: dict) -> Path:
        run_dir = resolve_run_configs_dir(extract_csv_output_directory(config_dict))
        run_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = run_dir / f"run_snapshot_{stamp}.yaml"
        with open(path, "w", encoding="utf-8") as fh:
            yaml.dump(config_dict, fh, sort_keys=False)
        return path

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
        if self._csv_verticalize_thread and self._csv_verticalize_thread.isRunning():
            reply = QtWidgets.QMessageBox.question(
                self,
                "CSV Conversion Running",
                "CSV conversion is still running. Cancel it and exit?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No,
            )
            if reply != QtWidgets.QMessageBox.Yes:
                event.ignore()
                return
            self._csv_verticalize_thread.cancel()
            self._csv_verticalize_thread.wait(5000)
            if self._csv_verticalize_thread.isRunning():
                QtWidgets.QMessageBox.warning(
                    self,
                    "CSV Conversion Still Running",
                    "CSV conversion did not stop yet. Try again in a moment.",
                )
                event.ignore()
                return
            self._teardown_csv_verticalize_job()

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
                with open(path, "r") as f:
                    config = yaml.safe_load(f)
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
            bool(smtp.get("use_starttls", True)),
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

                if "ui" not in config_dict:
                    config_dict["ui"] = {}
                config_dict["ui"]["enabled"] = True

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

            if not self._ensure_supervisor():
                logger.warning("Acquisition start aborted: supervisor unavailable")
                self._sync_runtime_controls(active=False, state="idle")
                return

            self._set_start_phase("awaiting_ack")
            self.status_bar.showMessage(
                "Preflight passed. Sending start request (slow GPIB devices may take up to ~1 minute)..."
            )
            logger.info("Preflight passed; sending start request to supervisor")
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)
            response = self._supervisor_command(
                "start_run",
                payload={
                    "config_path": str(snapshot_path),
                    "ui_pid": os.getpid(),
                    "ui_command": build_labdaq_command("gui"),
                    "notification_secrets": notification_runtime_secrets,
                },
                timeout_s=UI_START_RUN_TIMEOUT_S,
                ensure_running=False,
            )
            if response is None:
                logger.warning(
                    "start_run did not return within %.1fs; attempting status reconciliation for up to %.1fs",
                    UI_START_RUN_TIMEOUT_S,
                    UI_START_RECONCILE_TIMEOUT_S,
                )
                self._set_start_phase("awaiting_ack")
                status = self._wait_for_running_status(
                    UI_START_RECONCILE_TIMEOUT_S,
                    status_prefix="Waiting for acquisition startup confirmation",
                )
                if self._status_indicates_active(status):
                    logger.warning(
                        "start_run acknowledgement missing, but acquisition is running; reconciling UI state"
                    )
                    self._apply_runtime_context_from_status(status)
                    self._sync_runtime_controls(active=True, state=self._status_state(status))
                    self.status_bar.showMessage(
                        "Acquisition running (startup acknowledgement was delayed)."
                    )
                    if not self._lease_timer.isActive():
                        self._lease_timer.start()
                    return

                self._show_start_error_modal(map_start_error("start_ack_timeout"))
                clear_runtime_log_context()
                self._active_run_context = None
                self._sync_runtime_controls(active=False, state="idle")
                self.status_bar.showMessage("Acquisition start timed out")
                return

            if not response.get("ok"):
                self._show_start_error_modal(map_start_error_response(response))
                clear_runtime_log_context()
                self._active_run_context = None
                self._sync_runtime_controls(active=False, state="idle")
                self.status_bar.showMessage("Failed to start acquisition")
                return

            logger.info("Supervisor acknowledged acquisition start")
            status = response.get("status", {})
            if isinstance(status, dict):
                self._apply_runtime_context_from_status(status)
            resolved_state = self._status_state(status)
            self._sync_runtime_controls(
                active=True,
                state=resolved_state if resolved_state != "unknown" else "running",
            )
            self.status_bar.showMessage("Acquisition running...")
            if not self._lease_timer.isActive():
                self._lease_timer.start()
        finally:
            self._start_request_in_flight = False
            self._set_start_phase("idle")
            self._sync_runtime_controls(
                active=self._acquisition_active, state=self._acquisition_state
            )

    def stop_acquisition(self, *, reason: str = "ui_stop") -> None:
        response = self._supervisor_command(
            "stop_run",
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
        QtWidgets.QMessageBox.information(
            self, "Tool", f"Spawning {tool_name}...\n(Not implemented yet)"
        )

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
        dialog.setLabelText(
            f"{progress.message}\n"
            f"Progress: {percent:.1f}%   ETA: {eta_text}"
        )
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
