from __future__ import annotations

import logging
import queue
import time
from collections import deque
from typing import Any

import numpy as np

try:
    import pyqtgraph as pg
    from PyQt5 import QtCore, QtGui, QtWidgets
except ImportError as exc:  # pragma: no cover - optional dependency
    raise RuntimeError(
        "PyQtGraph UI sink requires the 'ui' extra (pip install labdaq[ui])."
    ) from exc

try:
    import psutil
except Exception:  # pragma: no cover - optional dependency
    psutil = None  # type: ignore[assignment]

from src.core.services.live_plot.plot_autocenter import PlotAutoCenterController
from src.core.services.live_plot.plot_style import (
    DEBUG_SERIES_COLORS,
    PLOT_THEME,
    configure_pyqtgraph_defaults,
    style_plot_widget,
)

logger = logging.getLogger(__name__)


def _truncate_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)] + "..."


class DebugMonitorWindow(QtWidgets.QMainWindow):
    """Secondary window showing runtime health/diagnostics for long runs."""

    def __init__(
        self,
        stop_event: Any | None = None,
        refresh_ms: int = 500,
        title: str = "LabDAQ Debug Monitor",
        thresholds: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle(title)
        self.resize(1120, 900)
        configure_pyqtgraph_defaults()
        self.setStyleSheet(
            f"QMainWindow {{ background-color: {PLOT_THEME['window_bg']}; color: {PLOT_THEME['text']}; }}"
            f"QToolBar {{ background-color: {PLOT_THEME['surface_bg']}; border: 1px solid {PLOT_THEME['border']}; padding: 4px; spacing: 8px; }}"
            f"QToolButton {{ padding: 6px 10px; color: {PLOT_THEME['toolbar_text']}; }}"
            f"QToolButton:hover {{ background-color: {PLOT_THEME['plot_bg']}; }}"
            f"QGroupBox {{ border: 1px solid {PLOT_THEME['border']}; margin-top: 14px; padding-top: 12px; background-color: {PLOT_THEME['surface_bg']}; }}"
            f"QGroupBox::title {{ left: 10px; padding: 0 6px; color: {PLOT_THEME['text']}; }}"
            f"QTableWidget {{ color: {PLOT_THEME['text']}; background-color: {PLOT_THEME['plot_bg']}; alternate-background-color: {PLOT_THEME['surface_bg']}; border: 1px solid {PLOT_THEME['border']}; gridline-color: {PLOT_THEME['border']}; }}"
            f"QTableWidget::item {{ color: {PLOT_THEME['text']}; }}"
            f"QHeaderView::section {{ background-color: {PLOT_THEME['surface_bg']}; color: {PLOT_THEME['text']}; padding: 6px; border: 0; border-bottom: 1px solid {PLOT_THEME['border']}; }}"
            f"QTableCornerButton::section {{ background-color: {PLOT_THEME['surface_bg']}; border: 1px solid {PLOT_THEME['border']}; }}"
        )
        self._stop_event = stop_event
        self._refresh_ms = max(100, int(refresh_ms))
        self._metrics_queue: Any = None
        self._latest_metrics: dict[str, Any] = {}
        self._status_value = QtWidgets.QLabel("WAITING")
        self._status_value.setStyleSheet(f"font-weight: 700; color: {PLOT_THEME['warn']};")
        self._status_reason = QtWidgets.QLabel("Waiting for metrics...")
        self._status_reason.setStyleSheet(f"font-size: 10px; color: {PLOT_THEME['text']};")
        self._metric_labels: dict[str, QtWidgets.QLabel] = {}
        self._device_summary_label = QtWidgets.QLabel("Devices: --")
        self._device_summary_label.setStyleSheet(
            f"font-family: Consolas, monospace; color: {PLOT_THEME['text']};"
        )
        self._device_summary_label.setTextFormat(QtCore.Qt.RichText)
        self._plot_auto_center_controls: dict[str, PlotAutoCenterController] = {}
        self._device_table: QtWidgets.QTableWidget | None = None
        self._service_summary_label = QtWidgets.QLabel("Services: --")
        self._service_summary_label.setStyleSheet(
            f"font-family: Consolas, monospace; color: {PLOT_THEME['text']};"
        )
        self._service_summary_label.setTextFormat(QtCore.Qt.RichText)
        self._service_table: QtWidgets.QTableWidget | None = None
        self._stream_summary_label = QtWidgets.QLabel("Traffic: --")
        self._stream_summary_label.setStyleSheet(
            f"font-family: Consolas, monospace; color: {PLOT_THEME['text']};"
        )
        self._stream_summary_label.setTextFormat(QtCore.Qt.RichText)
        self._stream_topic_table: QtWidgets.QTableWidget | None = None
        self._recent_message_table: QtWidgets.QTableWidget | None = None
        self._service_event_table: QtWidgets.QTableWidget | None = None
        self._bus_detail_table: QtWidgets.QTableWidget | None = None
        self._history_len = 600
        self._history_t: deque[float] = deque(maxlen=self._history_len)
        self._history_lag: deque[float] = deque(maxlen=self._history_len)
        self._history_sample_age: deque[float] = deque(maxlen=self._history_len)
        self._history_transport_idle: deque[float] = deque(maxlen=self._history_len)
        self._history_queue: deque[float] = deque(maxlen=self._history_len)
        self._history_drop_rate: deque[float] = deque(maxlen=self._history_len)
        self._history_backend_cpu: deque[float] = deque(maxlen=self._history_len)
        self._history_ui_cpu: deque[float] = deque(maxlen=self._history_len)
        self._history_backend_mem: deque[float] = deque(maxlen=self._history_len)
        self._history_ui_mem: deque[float] = deque(maxlen=self._history_len)
        self._prev_updates_dropped = 0
        self._prev_ts = 0.0
        self._prev_tick_monotonic = 0.0
        self._ui_tick_delay_ms = 0.0
        self._last_plot_refresh_monotonic = 0.0
        self._last_detail_refresh_monotonic = 0.0
        thresholds = thresholds or {}
        self._thresholds = {
            "lag_warn_s": float(thresholds.get("lag_warn_s", 1.0)),
            "lag_critical_s": float(thresholds.get("lag_critical_s", 3.0)),
            "queue_warn_percent": float(thresholds.get("queue_warn_percent", 80.0)),
            "dropped_warn": int(thresholds.get("dropped_warn", 1)),
            "stale_warn_s": float(thresholds.get("stale_warn_s", 3.0)),
        }
        if self._thresholds["lag_critical_s"] < self._thresholds["lag_warn_s"]:
            self._thresholds["lag_critical_s"] = self._thresholds["lag_warn_s"]
        self._ui_proc = None
        if psutil is not None:
            try:
                self._ui_proc = psutil.Process()
                self._ui_proc.cpu_percent(interval=None)
            except Exception:
                self._ui_proc = None
        self._setup_ui()
        self._timer = QtCore.QTimer()
        self._timer.setInterval(self._refresh_ms)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    _GOOD_STATES = {
        "healthy",
        "ready",
        "ok",
        "online",
        "running",
        "connected",
    }
    _WARN_STATES = {
        "degraded",
        "restarting",
        "warning",
        "warn",
        "starting",
        "initializing",
        "recovering",
        "stalled",
    }
    _BAD_STATES = {
        "unavailable",
        "error",
        "failed",
        "offline",
        "stopped",
        "dead",
        "disconnected",
        "timeout",
    }

    def bind_metrics_queue(self, metrics_queue: Any) -> None:
        self._metrics_queue = metrics_queue

    def _state_kind(self, state: str) -> str:
        lowered = str(state or "").strip().lower()
        if lowered in self._GOOD_STATES:
            return "good"
        if lowered in self._WARN_STATES:
            return "warn"
        if lowered in self._BAD_STATES:
            return "bad"
        if "error" in lowered or "fail" in lowered or "offline" in lowered:
            return "bad"
        if "start" in lowered or "restart" in lowered or "recover" in lowered:
            return "warn"
        return "neutral"

    def _state_text_color(self, state: str) -> QtGui.QColor:
        kind = self._state_kind(state)
        if kind == "good":
            return QtGui.QColor(PLOT_THEME["ok"])
        if kind == "warn":
            return QtGui.QColor(PLOT_THEME["warn"])
        if kind == "bad":
            return QtGui.QColor(PLOT_THEME["critical"])
        return QtGui.QColor(PLOT_THEME["text"])

    def _state_background_color(self, state: str) -> QtGui.QColor:
        kind = self._state_kind(state)
        if kind == "good":
            bg = QtGui.QColor(PLOT_THEME["ok"])
        elif kind == "warn":
            bg = QtGui.QColor(PLOT_THEME["warn"])
        elif kind == "bad":
            bg = QtGui.QColor(PLOT_THEME["critical"])
        else:
            bg = QtGui.QColor(PLOT_THEME["surface_bg"])
        bg.setAlpha(34 if kind != "neutral" else 18)
        return bg

    def _setup_ui(self) -> None:
        central = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        layout.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)

        header = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("System Health")
        title.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {PLOT_THEME['text']};")
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(QtWidgets.QLabel("Status:"))
        header.addWidget(self._status_value)
        layout.addLayout(header)
        layout.addWidget(self._status_reason)

        top_row = QtWidgets.QHBoxLayout()
        top_row.setSpacing(10)

        metrics_group = QtWidgets.QGroupBox("System Metrics")
        metrics_layout = QtWidgets.QVBoxLayout(metrics_group)
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(7)
        grid.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)
        grid.setColumnMinimumWidth(0, 190)
        grid.setColumnMinimumWidth(1, 160)
        rows = [
            ("Uptime", "uptime"),
            ("Source Age (s)", "source_age_s"),
            ("Input Idle (s)", "input_idle_s"),
            ("Transport Idle (s)", "transport_idle_s"),
            ("Queue", "queue"),
            ("Pending", "pending"),
            ("Dropped", "dropped"),
            ("Update Rate (Hz)", "update_rate"),
            ("Inc/Full", "ratio"),
            ("IPC (KB/s)", "ipc_kb_s"),
            ("UI Tick Delay (ms)", "ui_tick_delay_ms"),
            ("Backend CPU (%)", "backend_cpu"),
            ("Backend Mem (MB)", "backend_mem"),
            ("UI CPU (%)", "ui_cpu"),
            ("UI Mem (MB)", "ui_mem"),
        ]
        for idx, (label, key) in enumerate(rows):
            lbl = QtWidgets.QLabel(f"{label}:")
            lbl.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
            lbl.setStyleSheet(f"color: {PLOT_THEME['text']};")
            val = QtWidgets.QLabel("--")
            val.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
            val.setMinimumWidth(130)
            val.setStyleSheet(
                f"font-family: Consolas, monospace; min-width: 130px; color: {PLOT_THEME['text']};"
            )
            self._metric_labels[key] = val
            grid.addWidget(lbl, idx, 0)
            grid.addWidget(val, idx, 1)
        metrics_layout.addLayout(grid)
        top_row.addWidget(metrics_group, 1)

        devices_group = QtWidgets.QGroupBox("Device Heartbeats")
        devices_layout = QtWidgets.QVBoxLayout(devices_group)
        devices_layout.addWidget(self._device_summary_label)
        self._device_table = self._create_data_table(6, minimum_height=180)
        self._device_table.setHorizontalHeaderLabels(
            ["Device", "State", "Last OK (s)", "Errors", "Restart #", "Last Error"]
        )
        header = self._device_table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QtWidgets.QHeaderView.Stretch)
        devices_layout.addWidget(self._device_table)
        top_row.addWidget(devices_group, 2)
        layout.addLayout(top_row)

        plots_group = QtWidgets.QGroupBox("Live Metrics")
        plots_layout = QtWidgets.QVBoxLayout(plots_group)
        plots_layout.setContentsMargins(8, 8, 8, 8)
        plots_layout.setSpacing(8)
        plots_grid = QtWidgets.QGridLayout()
        plots_grid.setHorizontalSpacing(10)
        plots_grid.setVerticalSpacing(10)

        self._plot_lag = self._create_metric_plot("Source Age", "Seconds")
        self._curve_lag = self._plot_lag.plot(
            pen=pg.mkPen(DEBUG_SERIES_COLORS["lag"], width=2.0), name="Source Age"
        )
        self._lag_warn_line = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen(PLOT_THEME["warn"], width=1, style=QtCore.Qt.DashLine),
        )
        self._lag_critical_line = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen(PLOT_THEME["critical"], width=1, style=QtCore.Qt.DashLine),
        )
        self._plot_lag.addItem(self._lag_warn_line)
        self._plot_lag.addItem(self._lag_critical_line)

        self._plot_sample_age = self._create_metric_plot("Input Idle", "Seconds")
        self._curve_sample_age = self._plot_sample_age.plot(
            pen=pg.mkPen(DEBUG_SERIES_COLORS["sample_age"], width=2.0), name="Input Idle"
        )
        self._sample_age_warn_line = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen(PLOT_THEME["warn"], width=1, style=QtCore.Qt.DashLine),
        )
        self._sample_age_critical_line = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen(PLOT_THEME["critical"], width=1, style=QtCore.Qt.DashLine),
        )
        self._plot_sample_age.addItem(self._sample_age_warn_line)
        self._plot_sample_age.addItem(self._sample_age_critical_line)

        self._plot_transport_idle = self._create_metric_plot("Transport Idle", "Seconds")
        self._curve_transport_idle = self._plot_transport_idle.plot(
            pen=pg.mkPen(DEBUG_SERIES_COLORS["transport_idle"], width=2.0), name="Transport Idle"
        )
        self._transport_warn_line = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen(PLOT_THEME["warn"], width=1, style=QtCore.Qt.DashLine),
        )
        self._transport_critical_line = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen(PLOT_THEME["critical"], width=1, style=QtCore.Qt.DashLine),
        )
        self._plot_transport_idle.addItem(self._transport_warn_line)
        self._plot_transport_idle.addItem(self._transport_critical_line)

        self._plot_queue = self._create_metric_plot("Queue Utilization", "Percent")
        self._curve_queue = self._plot_queue.plot(
            pen=pg.mkPen(DEBUG_SERIES_COLORS["queue"], width=2.0), name="Queue (%)"
        )
        self._queue_warn_line = pg.InfiniteLine(
            angle=0,
            movable=False,
            pen=pg.mkPen(PLOT_THEME["warn"], width=1, style=QtCore.Qt.DashLine),
        )
        self._plot_queue.addItem(self._queue_warn_line)
        self._plot_queue.getPlotItem().getViewBox().setLimits(yMin=0.0)
        self._plot_queue.setYRange(0.0, 100.0, padding=0.03)

        self._plot_drop_rate = self._create_metric_plot("Dropped Updates Rate", "Events / s")
        self._curve_drop_rate = self._plot_drop_rate.plot(
            pen=pg.mkPen(DEBUG_SERIES_COLORS["drop_rate"], width=2.0), name="Drop Rate (/s)"
        )
        self._plot_drop_rate.getPlotItem().getViewBox().setLimits(yMin=0.0)

        self._plot_cpu = self._create_metric_plot("CPU Utilization", "Percent")
        cpu_legend = self._plot_cpu.addLegend(offset=(8, 8))
        cpu_legend.setBrush(pg.mkBrush(30, 30, 30, 220))
        cpu_legend.setPen(pg.mkPen(PLOT_THEME["axis"], width=1))
        self._curve_backend_cpu = self._plot_cpu.plot(
            pen=pg.mkPen(DEBUG_SERIES_COLORS["backend_cpu"], width=2.0), name="Backend CPU"
        )
        self._curve_ui_cpu = self._plot_cpu.plot(
            pen=pg.mkPen(DEBUG_SERIES_COLORS["ui_cpu"], width=2.0), name="UI CPU"
        )
        self._plot_cpu.setYRange(0.0, 100.0, padding=0.03)

        self._plot_memory = self._create_metric_plot("Memory Consumption", "MB")
        memory_legend = self._plot_memory.addLegend(offset=(8, 8))
        memory_legend.setBrush(pg.mkBrush(30, 30, 30, 220))
        memory_legend.setPen(pg.mkPen(PLOT_THEME["axis"], width=1))
        self._curve_backend_mem = self._plot_memory.plot(
            pen=pg.mkPen(DEBUG_SERIES_COLORS["backend_mem"], width=2.0), name="Backend Memory"
        )
        self._curve_ui_mem = self._plot_memory.plot(
            pen=pg.mkPen(DEBUG_SERIES_COLORS["ui_mem"], width=2.0), name="UI Memory"
        )

        plots_grid.addWidget(self._plot_lag, 0, 0)
        plots_grid.addWidget(self._plot_sample_age, 0, 1)
        plots_grid.addWidget(self._plot_transport_idle, 1, 0)
        plots_grid.addWidget(self._plot_queue, 1, 1)
        plots_grid.addWidget(self._plot_drop_rate, 2, 0)
        plots_grid.addWidget(self._plot_cpu, 2, 1)
        plots_grid.addWidget(self._plot_memory, 3, 0, 1, 2)
        self._register_plot_autocenter("lag", self._plot_lag)
        self._register_plot_autocenter("sample_age", self._plot_sample_age)
        self._register_plot_autocenter("transport_idle", self._plot_transport_idle)
        self._register_plot_autocenter("queue", self._plot_queue)
        self._register_plot_autocenter("drop_rate", self._plot_drop_rate)
        self._register_plot_autocenter("cpu", self._plot_cpu)
        self._register_plot_autocenter("memory", self._plot_memory)
        plots_layout.addLayout(plots_grid)
        tabs = QtWidgets.QTabWidget()
        tabs.setDocumentMode(True)
        metrics_tab = QtWidgets.QWidget()
        metrics_tab_layout = QtWidgets.QVBoxLayout(metrics_tab)
        metrics_tab_layout.setContentsMargins(0, 0, 0, 0)
        metrics_tab_layout.addWidget(plots_group)

        observability_tab = QtWidgets.QWidget()
        observability_layout = QtWidgets.QVBoxLayout(observability_tab)
        observability_layout.setContentsMargins(0, 0, 0, 0)
        observability_layout.setSpacing(10)

        services_group = QtWidgets.QGroupBox("Services")
        services_layout = QtWidgets.QVBoxLayout(services_group)
        services_layout.addWidget(self._service_summary_label)
        self._service_table = self._create_data_table(6, minimum_height=150)
        self._service_table.setHorizontalHeaderLabels(
            ["Service", "State", "Ready", "Age (s)", "PID", "Reason"]
        )
        header = self._service_table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QtWidgets.QHeaderView.Stretch)
        services_layout.addWidget(self._service_table)
        observability_layout.addWidget(services_group)

        traffic_group = QtWidgets.QGroupBox("Stream Traffic")
        traffic_layout = QtWidgets.QVBoxLayout(traffic_group)
        traffic_layout.addWidget(self._stream_summary_label)
        self._stream_topic_table = self._create_data_table(9, minimum_height=180)
        self._stream_topic_table.setHorizontalHeaderLabels(
            ["Topic", "Signal", "Source", "Msgs", "Samples", "KB", "Last Seq", "Gaps", "Age (s)"]
        )
        header = self._stream_topic_table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(6, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(7, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(8, QtWidgets.QHeaderView.ResizeToContents)
        traffic_layout.addWidget(self._stream_topic_table)
        self._recent_message_table = self._create_data_table(6, minimum_height=170)
        self._recent_message_table.setHorizontalHeaderLabels(
            ["Seen", "Topic", "Seq", "Samples", "Source", "Preview"]
        )
        header = self._recent_message_table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QtWidgets.QHeaderView.Stretch)
        traffic_layout.addWidget(self._recent_message_table)
        observability_layout.addWidget(traffic_group)

        bus_group = QtWidgets.QGroupBox("Acquisition Bus")
        bus_layout = QtWidgets.QVBoxLayout(bus_group)
        self._bus_detail_table = self._create_data_table(7, minimum_height=150)
        self._bus_detail_table.setHorizontalHeaderLabels(
            ["Subscriber", "Mode", "Queue", "Fill %", "Matched", "Dropped", "Blocked"]
        )
        header = self._bus_detail_table.horizontalHeader()
        for idx in range(6):
            header.setSectionResizeMode(idx, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(6, QtWidgets.QHeaderView.Stretch)
        bus_layout.addWidget(self._bus_detail_table)
        observability_layout.addWidget(bus_group)

        events_group = QtWidgets.QGroupBox("Recent Service Events")
        events_layout = QtWidgets.QVBoxLayout(events_group)
        self._service_event_table = self._create_data_table(5, minimum_height=170)
        self._service_event_table.setHorizontalHeaderLabels(
            ["Time", "Service", "Severity", "Event", "Payload"]
        )
        header = self._service_event_table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QtWidgets.QHeaderView.Stretch)
        events_layout.addWidget(self._service_event_table)
        observability_layout.addWidget(events_group)

        tabs.addTab(metrics_tab, "Metrics")
        tabs.addTab(observability_tab, "Observability")
        layout.addWidget(tabs)

        central.setLayout(layout)
        self.setCentralWidget(central)

    def _create_data_table(self, column_count: int, *, minimum_height: int) -> QtWidgets.QTableWidget:
        table = QtWidgets.QTableWidget(0, int(column_count))
        header = table.horizontalHeader()
        header.setStretchLastSection(True)
        header.setHighlightSections(False)
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(False)
        table.setShowGrid(False)
        table.setWordWrap(False)
        table.setFocusPolicy(QtCore.Qt.NoFocus)
        table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        table.setMinimumHeight(int(minimum_height))
        palette = table.palette()
        palette.setColor(QtGui.QPalette.Base, QtGui.QColor(PLOT_THEME["plot_bg"]))
        palette.setColor(QtGui.QPalette.AlternateBase, QtGui.QColor(PLOT_THEME["surface_bg"]))
        palette.setColor(QtGui.QPalette.Text, QtGui.QColor(PLOT_THEME["text"]))
        palette.setColor(QtGui.QPalette.WindowText, QtGui.QColor(PLOT_THEME["text"]))
        table.setPalette(palette)
        return table

    def _register_plot_autocenter(self, plot_key: str, widget: pg.PlotWidget) -> None:
        self._plot_auto_center_controls[plot_key] = PlotAutoCenterController(
            widget=widget,
            auto_center_callback=widget.enableAutoRange,
            theme=PLOT_THEME,
            parent=self,
            hook_scene_right_click=True,
        )

    def _create_metric_plot(self, title: str, y_label: str) -> pg.PlotWidget:
        widget = pg.PlotWidget()
        style_plot_widget(
            widget,
            title=title,
            x_label="Time (s)",
            y_label=y_label,
            min_height=190,
        )
        left_axis = widget.getPlotItem().getAxis("left")
        bottom_axis = widget.getPlotItem().getAxis("bottom")
        left_axis.setPen(pg.mkPen(PLOT_THEME["text"], width=1))
        bottom_axis.setPen(pg.mkPen(PLOT_THEME["text"], width=1))
        left_axis.setTextPen(pg.mkPen(PLOT_THEME["text"]))
        bottom_axis.setTextPen(pg.mkPen(PLOT_THEME["text"]))
        widget.setMenuEnabled(False)
        return widget

    def _on_tick(self) -> None:
        if self._stop_event and self._stop_event.is_set():
            QtWidgets.QApplication.instance().quit()
            return

        now_mono = time.monotonic()
        if self._prev_tick_monotonic > 0:
            expected_s = self._refresh_ms / 1000.0
            actual_s = now_mono - self._prev_tick_monotonic
            self._ui_tick_delay_ms = max(0.0, (actual_s - expected_s) * 1000.0)
        else:
            self._ui_tick_delay_ms = 0.0
        self._prev_tick_monotonic = now_mono

        try:
            payload = self._drain_metrics_queue()
            if payload is not None:
                self._latest_metrics = payload
            if not self._latest_metrics:
                return
            self._update_labels(self._latest_metrics)
        except Exception as exc:
            logger.exception("Debug monitor tick failed: %s", exc)

    def _drain_metrics_queue(self) -> dict[str, Any] | None:
        if not self._metrics_queue:
            return None
        latest = None
        while True:
            try:
                latest = self._metrics_queue.get_nowait()
            except queue.Empty:
                break
            except Exception:
                break
        return latest

    def _set_metric_severity(self, key: str, severity: str) -> None:
        label = self._metric_labels.get(key)
        if not label:
            return
        if severity == "critical":
            label.setStyleSheet(
                f"font-family: Consolas, monospace; color: {PLOT_THEME['critical']}; font-weight: 700;"
            )
        elif severity == "warn":
            label.setStyleSheet(
                f"font-family: Consolas, monospace; color: {PLOT_THEME['warn']}; font-weight: 700;"
            )
        else:
            label.setStyleSheet(f"font-family: Consolas, monospace; color: {PLOT_THEME['text']};")

    def _update_labels(self, metrics: dict[str, Any]) -> None:
        now = time.time()
        now_mono = time.monotonic()
        last_ts = float(metrics.get("timestamp", now))
        age = max(0.0, now - last_ts)

        sent = int(metrics.get("updates_sent", 0))
        dropped = int(metrics.get("updates_dropped", 0))
        pending_dropped = int(metrics.get("pending_dropped_updates", 0))
        transport_dropped = int(metrics.get("transport_dropped_updates", 0))
        inc = int(metrics.get("incremental_updates", 0))
        full = int(metrics.get("full_updates", 0))
        source_age = float(
            metrics.get("source_age_s", metrics.get("sample_age_s", metrics.get("lag_s", 0.0)))
        )
        input_idle = float(metrics.get("input_idle_s", source_age))
        transport_idle = float(metrics.get("transport_idle_s", 0.0))
        queue_size = int(metrics.get("queue_size", 0))
        queue_max = max(1, int(metrics.get("queue_max", 1)))
        queue_percent = float(
            metrics.get(
                "queue_fill_pct", (queue_size / queue_max) * 100.0 if queue_max > 0 else 0.0
            )
        )
        pending_batches = int(metrics.get("pending_batches", 0))
        pending_limit = max(1, int(metrics.get("pending_batch_limit", 1) or 1))
        pending_fill_percent = (
            (pending_batches / pending_limit) * 100.0 if pending_limit > 0 else 0.0
        )
        bytes_sent = int(metrics.get("bytes_sent", 0))
        uptime = float(metrics.get("uptime_s", 0.0))

        update_rate = sent / max(1.0, uptime)
        ipc_kb_s = (bytes_sent / 1024.0) / max(1.0, uptime)
        ratio = f"{inc}:{full}" if full > 0 else f"{inc}:0"

        backend_cpu = metrics.get("backend_cpu_percent")
        backend_mem = metrics.get("backend_memory_mb")
        ui_cpu = None
        ui_mem = None
        if self._ui_proc is not None:
            try:
                ui_cpu = float(self._ui_proc.cpu_percent(interval=None))
                ui_mem = float(self._ui_proc.memory_info().rss / (1024 * 1024))
            except Exception:
                ui_cpu = None
                ui_mem = None

        delta_t = max(1e-6, now - self._prev_ts) if self._prev_ts > 0 else 1.0
        dropped_delta = max(0, dropped - self._prev_updates_dropped)
        drop_rate = dropped_delta / delta_t
        self._prev_updates_dropped = dropped
        self._prev_ts = now

        self._metric_labels["uptime"].setText(f"{uptime:.1f}")
        self._metric_labels["source_age_s"].setText(f"{source_age:.3f}")
        self._metric_labels["input_idle_s"].setText(f"{input_idle:.3f}")
        self._metric_labels["transport_idle_s"].setText(f"{transport_idle:.3f}")
        self._metric_labels["queue"].setText(f"{queue_size}/{queue_max} ({queue_percent:.0f}%)")
        self._metric_labels["pending"].setText(f"{pending_batches}/{pending_limit}")
        self._metric_labels["dropped"].setText(f"{dropped} ({pending_dropped}/{transport_dropped})")
        self._metric_labels["update_rate"].setText(f"{update_rate:.2f}")
        self._metric_labels["ratio"].setText(ratio)
        self._metric_labels["ipc_kb_s"].setText(f"{ipc_kb_s:.2f}")
        self._metric_labels["ui_tick_delay_ms"].setText(f"{self._ui_tick_delay_ms:.1f}")
        self._metric_labels["backend_cpu"].setText(
            "--" if backend_cpu is None else f"{float(backend_cpu):.1f}"
        )
        self._metric_labels["backend_mem"].setText(
            "--" if backend_mem is None else f"{float(backend_mem):.1f}"
        )
        self._metric_labels["ui_cpu"].setText("--" if ui_cpu is None else f"{ui_cpu:.1f}")
        self._metric_labels["ui_mem"].setText("--" if ui_mem is None else f"{ui_mem:.1f}")

        t_rel = uptime
        self._history_t.append(t_rel)
        self._history_lag.append(source_age)
        self._history_sample_age.append(input_idle)
        self._history_transport_idle.append(transport_idle)
        self._history_queue.append(queue_percent)
        self._history_drop_rate.append(drop_rate)
        self._history_backend_cpu.append(float(backend_cpu) if backend_cpu is not None else 0.0)
        self._history_ui_cpu.append(float(ui_cpu) if ui_cpu is not None else 0.0)
        self._history_backend_mem.append(float(backend_mem) if backend_mem is not None else 0.0)
        self._history_ui_mem.append(float(ui_mem) if ui_mem is not None else 0.0)

        should_refresh_plots = (
            self.isVisible() and (now_mono - self._last_plot_refresh_monotonic) >= 1.0
        )
        should_refresh_details = (
            self.isVisible() and (now_mono - self._last_detail_refresh_monotonic) >= 2.0
        )
        if should_refresh_plots:
            self._update_plots()
            self._last_plot_refresh_monotonic = now_mono
        if should_refresh_details:
            self._update_device_panel(metrics)
            self._update_service_panel(metrics)
            self._update_stream_panel(metrics)
            self._update_bus_panel(metrics)
            self._update_event_panel(metrics)
            self._last_detail_refresh_monotonic = now_mono

        warn_reasons: list[str] = []
        crit_reasons: list[str] = []

        stale_warn_s = self._thresholds["stale_warn_s"]
        lag_warn_s = self._thresholds["lag_warn_s"]
        lag_critical_s = self._thresholds["lag_critical_s"]
        queue_warn_percent = self._thresholds["queue_warn_percent"]
        dropped_warn = self._thresholds["dropped_warn"]
        tick_delay_warn_ms = max(float(self._refresh_ms) * 2.0, 150.0)
        tick_delay_critical_ms = max(float(self._refresh_ms) * 5.0, 500.0)

        if age >= stale_warn_s:
            crit_reasons.append(f"metrics stale ({age:.1f}s)")
        if self._ui_tick_delay_ms >= tick_delay_critical_ms:
            crit_reasons.append(f"ui loop delayed {self._ui_tick_delay_ms:.0f} ms")
        elif self._ui_tick_delay_ms >= tick_delay_warn_ms:
            warn_reasons.append(f"ui loop delayed {self._ui_tick_delay_ms:.0f} ms")
        if input_idle >= lag_critical_s:
            crit_reasons.append(f"input idle {input_idle:.2f}s")
        elif input_idle >= lag_warn_s:
            warn_reasons.append(f"input idle {input_idle:.2f}s")
        if source_age >= lag_critical_s and input_idle >= lag_warn_s:
            crit_reasons.append(f"source age {source_age:.2f}s")
        elif source_age >= lag_warn_s and input_idle >= lag_warn_s:
            warn_reasons.append(f"source age {source_age:.2f}s")
        if transport_idle >= lag_critical_s:
            crit_reasons.append(f"transport idle {transport_idle:.2f}s")
        elif transport_idle >= lag_warn_s:
            warn_reasons.append(f"transport idle {transport_idle:.2f}s")
        if queue_percent >= 100.0:
            crit_reasons.append(f"queue full ({queue_size}/{queue_max})")
        elif queue_percent >= queue_warn_percent:
            warn_reasons.append(f"queue {queue_percent:.0f}%")
        if pending_fill_percent >= 100.0:
            crit_reasons.append(f"pending full ({pending_batches}/{pending_limit})")
        elif pending_fill_percent >= 80.0:
            warn_reasons.append(f"pending {pending_fill_percent:.0f}%")
        if dropped >= max(0, dropped_warn):
            # dropped_warn=0 means any run starts in warn immediately; keep it useful by requiring >0 in that case.
            if dropped_warn == 0 and dropped > 0:
                warn_reasons.append(f"dropped {dropped}")
            elif dropped_warn > 0 and dropped >= dropped_warn:
                warn_reasons.append(f"dropped {dropped}")

        source_severity = (
            "critical"
            if source_age >= lag_critical_s and input_idle >= lag_warn_s
            else ("warn" if source_age >= lag_warn_s and input_idle >= lag_warn_s else "ok")
        )
        input_severity = (
            "critical"
            if input_idle >= lag_critical_s
            else ("warn" if input_idle >= lag_warn_s else "ok")
        )
        idle_severity = (
            "critical"
            if transport_idle >= lag_critical_s
            else ("warn" if transport_idle >= lag_warn_s else "ok")
        )
        self._set_metric_severity("source_age_s", source_severity)
        self._set_metric_severity("input_idle_s", input_severity)
        self._set_metric_severity("transport_idle_s", idle_severity)
        self._set_metric_severity(
            "queue",
            "critical"
            if queue_percent >= 100.0
            else ("warn" if queue_percent >= queue_warn_percent else "ok"),
        )
        self._set_metric_severity(
            "pending",
            "critical"
            if pending_fill_percent >= 100.0
            else ("warn" if pending_fill_percent >= 80.0 else "ok"),
        )
        if dropped_warn == 0:
            dropped_sev = "warn" if dropped > 0 else "ok"
        else:
            dropped_sev = "warn" if dropped >= dropped_warn else "ok"
        self._set_metric_severity("dropped", dropped_sev)
        self._set_metric_severity(
            "ui_tick_delay_ms",
            "critical"
            if self._ui_tick_delay_ms >= tick_delay_critical_ms
            else ("warn" if self._ui_tick_delay_ms >= tick_delay_warn_ms else "ok"),
        )

        self._lag_warn_line.setPos(lag_warn_s)
        self._lag_critical_line.setPos(lag_critical_s)
        self._sample_age_warn_line.setPos(lag_warn_s)
        self._sample_age_critical_line.setPos(lag_critical_s)
        self._transport_warn_line.setPos(lag_warn_s)
        self._transport_critical_line.setPos(lag_critical_s)
        self._queue_warn_line.setPos(queue_warn_percent)

        if crit_reasons:
            self._status_value.setText("CRITICAL")
            self._status_value.setStyleSheet(f"font-weight: 700; color: {PLOT_THEME['critical']};")
            self._status_reason.setText("; ".join(crit_reasons[:3]))
            self._status_reason.setStyleSheet(f"font-size: 10px; color: {PLOT_THEME['critical']};")
        elif warn_reasons:
            self._status_value.setText("WARN")
            self._status_value.setStyleSheet(f"font-weight: 700; color: {PLOT_THEME['warn']};")
            self._status_reason.setText("; ".join(warn_reasons[:3]))
            self._status_reason.setStyleSheet(f"font-size: 10px; color: {PLOT_THEME['warn']};")
        else:
            self._status_value.setText("OK")
            self._status_value.setStyleSheet(f"font-weight: 700; color: {PLOT_THEME['ok']};")
            self._status_reason.setText("Within configured thresholds")
            self._status_reason.setStyleSheet(f"font-size: 10px; color: {PLOT_THEME['text']};")

    def _update_device_panel(self, metrics: dict[str, Any]) -> None:
        if self._device_table is None:
            return
        summary = metrics.get("device_health_summary")
        if not isinstance(summary, dict):
            summary = {}
        total = int(summary.get("devices_total", metrics.get("devices_total", 0)) or 0)
        healthy = int(summary.get("devices_healthy", metrics.get("devices_healthy", 0)) or 0)
        degraded = int(summary.get("devices_degraded", metrics.get("devices_degraded", 0)) or 0)
        restarting = int(
            summary.get("devices_restarting", metrics.get("devices_restarting", 0)) or 0
        )
        unavailable = int(
            summary.get("devices_unavailable", metrics.get("devices_unavailable", 0)) or 0
        )
        self._device_summary_label.setText(
            "Devices H/D/R/U: "
            f"<span style='color:{PLOT_THEME['ok']}; font-weight:700;'>{healthy}</span>/"
            f"<span style='color:{PLOT_THEME['warn']}; font-weight:700;'>{degraded}</span>/"
            f"<span style='color:{PLOT_THEME['warn']}; font-weight:700;'>{restarting}</span>/"
            f"<span style='color:{PLOT_THEME['critical']}; font-weight:700;'>{unavailable}</span> "
            f"(total=<span style='color:{PLOT_THEME['text']};'>{total}</span>)"
        )

        rows_raw = metrics.get("device_health_rows")
        if isinstance(rows_raw, list):
            rows = [row for row in rows_raw if isinstance(row, dict)]
        else:
            rows = []
        self._device_table.setRowCount(len(rows))

        for idx, row in enumerate(rows):
            device_id = str(row.get("device_id", "-"))
            state = str(row.get("state", "unknown"))
            last_ok = row.get("last_success_age_s")
            errors = row.get("consecutive_errors")
            restart_attempt = row.get("restart_attempt")
            error_kind = str(row.get("last_error_kind") or "")
            error_msg = str(row.get("last_error_message") or "")
            last_error = error_kind if not error_msg else f"{error_kind}: {error_msg}"

            values = [
                device_id,
                state,
                "--" if last_ok is None else f"{float(last_ok):.1f}",
                str(errors if errors is not None else 0),
                str(restart_attempt if restart_attempt is not None else 0),
                _truncate_text(last_error, 160),
            ]
            for col, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(value)
                item.setForeground(QtGui.QColor(PLOT_THEME["text"]))
                if col == 1:
                    state_color = self._state_text_color(state)
                    state_bg = self._state_background_color(state)
                    item.setText(str(state).replace("_", " ").upper())
                    item.setForeground(state_color)
                    item.setBackground(state_bg)
                    item.setTextAlignment(QtCore.Qt.AlignCenter)
                    state_font = item.font()
                    state_font.setBold(True)
                    item.setFont(state_font)
                self._device_table.setItem(idx, col, item)

    def _update_service_panel(self, metrics: dict[str, Any]) -> None:
        if self._service_table is None:
            return
        rows_raw = metrics.get("service_rows")
        rows = [row for row in rows_raw if isinstance(row, dict)] if isinstance(rows_raw, list) else []
        healthy = sum(1 for row in rows if bool(row.get("ready")))
        degraded = sum(1 for row in rows if str(row.get("state") or "").lower() in {"degraded", "failed"})
        self._service_summary_label.setText(
            "Services ready/degraded/total: "
            f"<span style='color:{PLOT_THEME['ok']}; font-weight:700;'>{healthy}</span>/"
            f"<span style='color:{PLOT_THEME['warn']}; font-weight:700;'>{degraded}</span>/"
            f"<span style='color:{PLOT_THEME['text']};'>{len(rows)}</span>"
        )
        self._service_table.setRowCount(len(rows))
        for idx, row in enumerate(rows):
            name = str(row.get("display_name") or row.get("service_key") or "-")
            group_id = str(row.get("group_id") or "").strip()
            label = f"{name} [{group_id}]" if group_id else name
            state = str(row.get("state") or "unknown")
            values = [
                label,
                state,
                "yes" if bool(row.get("ready")) else "no",
                "--" if row.get("age_s") is None else f"{float(row.get('age_s')):.1f}",
                "--" if row.get("pid") is None else str(row.get("pid")),
                _truncate_text(str(row.get("reason") or "-"), 160),
            ]
            self._set_table_row(self._service_table, idx, values, state_column=1, state_value=state)

    def _update_stream_panel(self, metrics: dict[str, Any]) -> None:
        if self._stream_topic_table is None or self._recent_message_table is None:
            return
        topic_rows_raw = metrics.get("stream_topic_rows")
        topic_rows = (
            [row for row in topic_rows_raw if isinstance(row, dict)] if isinstance(topic_rows_raw, list) else []
        )
        recent_rows_raw = metrics.get("stream_recent_messages")
        recent_rows = (
            [row for row in recent_rows_raw if isinstance(row, dict)] if isinstance(recent_rows_raw, list) else []
        )
        self._stream_summary_label.setText(
            "Messages/samples/errors/events: "
            f"<span style='color:{PLOT_THEME['text']};'>{int(metrics.get('stream_messages_received', 0) or 0)}</span>/"
            f"<span style='color:{PLOT_THEME['text']};'>{int(metrics.get('stream_samples_received', 0) or 0)}</span>/"
            f"<span style='color:{PLOT_THEME['warn']};'>{int(metrics.get('stream_decode_errors', 0) or 0) + int(metrics.get('stream_receive_errors', 0) or 0)}</span>/"
            f"<span style='color:{PLOT_THEME['text']};'>{int(metrics.get('service_events_seen', 0) or 0)}</span>"
        )
        self._stream_topic_table.setRowCount(len(topic_rows))
        for idx, row in enumerate(topic_rows):
            source_kind = str(row.get("source_kind") or "-")
            source_component = str(row.get("source_component_id") or "").strip()
            source_label = source_kind if not source_component else f"{source_kind}:{source_component}"
            values = [
                str(row.get("topic") or "-"),
                str(row.get("signal_id") or "-"),
                source_label,
                str(int(row.get("message_count", 0) or 0)),
                str(int(row.get("sample_count", 0) or 0)),
                f"{(int(row.get('bytes_received', 0) or 0) / 1024.0):.1f}",
                "--" if row.get("last_seq") is None else str(row.get("last_seq")),
                str(int(row.get("seq_gap_count", 0) or 0)),
                "--" if row.get("last_seen_age_s") is None else f"{float(row.get('last_seen_age_s')):.2f}",
            ]
            self._set_table_row(self._stream_topic_table, idx, values)
        recent_rows = recent_rows[-30:]
        self._recent_message_table.setRowCount(len(recent_rows))
        for idx, row in enumerate(reversed(recent_rows)):
            source_kind = str(row.get("source_kind") or "-")
            source_component = str(row.get("source_component_id") or "").strip()
            source_label = source_kind if not source_component else f"{source_kind}:{source_component}"
            values = [
                time.strftime("%H:%M:%S", time.localtime(float(row.get("timestamp_s") or 0.0))),
                str(row.get("topic") or "-"),
                "--" if row.get("seq") is None else str(row.get("seq")),
                str(int(row.get("samples", 0) or 0)),
                source_label,
                _truncate_text(str(row.get("preview") or "-"), 80),
            ]
            self._set_table_row(self._recent_message_table, idx, values)

    def _update_bus_panel(self, metrics: dict[str, Any]) -> None:
        if self._bus_detail_table is None:
            return
        rows_raw = metrics.get("acq_bus_subscribers_detail")
        rows = [row for row in rows_raw if isinstance(row, dict)] if isinstance(rows_raw, list) else []
        self._bus_detail_table.setRowCount(len(rows))
        for idx, row in enumerate(rows):
            values = [
                str(row.get("name") or "-"),
                "best_effort" if bool(row.get("drop_if_full", True)) else "reliable",
                f"{int(row.get('queue_size', 0) or 0)}/{int(row.get('queue_capacity', 0) or 0)}",
                f"{float(row.get('queue_fill_pct', 0.0) or 0.0):.1f}",
                str(int(row.get("matched", 0) or 0)),
                str(int(row.get("dropped", 0) or 0)),
                str(int(row.get("blocked_puts", 0) or 0)),
            ]
            self._set_table_row(self._bus_detail_table, idx, values)

    def _update_event_panel(self, metrics: dict[str, Any]) -> None:
        if self._service_event_table is None:
            return
        rows_raw = metrics.get("service_event_rows")
        rows = [row for row in rows_raw if isinstance(row, dict)] if isinstance(rows_raw, list) else []
        rows = rows[-30:]
        self._service_event_table.setRowCount(len(rows))
        for idx, row in enumerate(reversed(rows)):
            values = [
                time.strftime("%H:%M:%S", time.localtime(float(row.get("timestamp_s") or 0.0))),
                str(row.get("service_name") or row.get("service_key") or "-"),
                str(row.get("severity") or "info").upper(),
                str(row.get("event") or "-"),
                _truncate_text(str(row.get("payload_summary") or "-"), 180),
            ]
            self._set_table_row(self._service_event_table, idx, values)

    def _set_table_row(
        self,
        table: QtWidgets.QTableWidget,
        row_index: int,
        values: list[str],
        *,
        state_column: int | None = None,
        state_value: str | None = None,
    ) -> None:
        for col, value in enumerate(values):
            item = QtWidgets.QTableWidgetItem(value)
            item.setForeground(QtGui.QColor(PLOT_THEME["text"]))
            if state_column is not None and col == state_column and state_value is not None:
                item.setText(str(state_value).replace("_", " ").upper())
                item.setForeground(self._state_text_color(state_value))
                item.setBackground(self._state_background_color(state_value))
                item.setTextAlignment(QtCore.Qt.AlignCenter)
                state_font = item.font()
                state_font.setBold(True)
                item.setFont(state_font)
            table.setItem(row_index, col, item)

    def _update_plots(self) -> None:
        if not self._history_t:
            return
        x = np.asarray(self._history_t, dtype=float)
        self._curve_lag.setData(x, np.asarray(self._history_lag, dtype=float))
        self._curve_sample_age.setData(x, np.asarray(self._history_sample_age, dtype=float))
        self._curve_transport_idle.setData(x, np.asarray(self._history_transport_idle, dtype=float))
        self._curve_queue.setData(x, np.asarray(self._history_queue, dtype=float))
        self._curve_drop_rate.setData(x, np.asarray(self._history_drop_rate, dtype=float))
        self._curve_backend_cpu.setData(x, np.asarray(self._history_backend_cpu, dtype=float))
        self._curve_ui_cpu.setData(x, np.asarray(self._history_ui_cpu, dtype=float))
        self._curve_backend_mem.setData(x, np.asarray(self._history_backend_mem, dtype=float))
        self._curve_ui_mem.setData(x, np.asarray(self._history_ui_mem, dtype=float))
