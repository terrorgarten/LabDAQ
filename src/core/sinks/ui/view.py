from __future__ import annotations

import logging
import queue
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Mapping

import numpy as np

try:
    import pyqtgraph as pg
    from PyQt5 import QtCore, QtWidgets
except ImportError as exc:  # pragma: no cover - optional dependency
    raise RuntimeError("PyQtGraph UI sink requires the 'ui' extra (pip install labdaq[ui]).") from exc

logger = logging.getLogger(__name__)

SnapshotPayload = Mapping[str, tuple[Any, Any]]


@dataclass
class PlotDescriptor:
    signal_id: str
    label: str
    color: str | None = None
    y_min: float | None = None
    y_max: float | None = None
    x_axis_label: str | None = None
    y_axis_label: str | None = None


class TimeAxisItem(pg.AxisItem):
    """Custom axis that formats tick labels as wall-clock time (HH:MM:SS)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._t0 = None  # Will store the start timestamp

    def set_start_time(self, t0):
        """Set the reference start time (Unix timestamp)."""
        self._t0 = t0

    def tickStrings(self, values, scale, spacing):
        """Override to format seconds as wall-clock time strings."""
        import time
        strings = []
        for v in values:
            if self._t0 is None:
                # Fallback: show relative time
                total_seconds = int(v)
                if total_seconds < 0:
                    total_seconds = 0
                hours = total_seconds // 3600
                minutes = (total_seconds % 3600) // 60
                seconds = total_seconds % 60
                if hours > 0:
                    strings.append(f"{hours:02d}:{minutes:02d}:{seconds:02d}")
                else:
                    strings.append(f"{minutes:02d}:{seconds:02d}")
            else:
                # Wall-clock time
                timestamp = self._t0 + v
                time_struct = time.localtime(timestamp)
                strings.append(time.strftime("%H:%M:%S", time_struct))
        return strings


class LivePlotWindow(QtWidgets.QMainWindow):
    def __init__(self, plots: Iterable[PlotDescriptor], refresh_ms: int, stop_event: Any | None = None) -> None:
        super().__init__()
        self.setWindowTitle("LabDAQ Live Plots")
        self._plots_config = list(plots)
        self._refresh_ms = refresh_ms
        self._curves: Dict[str, pg.PlotDataItem] = {}
        self._widgets: Dict[str, pg.PlotWidget] = {}
        self._value_labels: Dict[str, pg.TextItem] = {}
        self._time_axes: Dict[str, TimeAxisItem] = {}  # Store time axis refs
        self._data_queue: Any = None
        self._stop_event = stop_event
        self._t0: float | None = None  # Reference time for relative timestamps
        self._palette = [
            "#00d1b2",
            "#209cee",
            "#ffdd57",
            "#ff3860",
            "#b86bff",
            "#48c774",
            "#ff9f1c",
            "#7f5af0",
        ]
        pg.setConfigOptions(
            antialias=False,  # CRITICAL: Disable anti-aliasing for 4K performance
            useOpenGL=False,  # OpenGL can be slower on integrated GPUs
            background="#10121a",
            foreground="#f5f7fa",
            enableExperimental=False
        )
        self.setStyleSheet("background-color: #0b0d16; color: #f5f7fa;")
        self._setup_ui()
        self._timer = QtCore.QTimer()
        self._timer.setInterval(self._refresh_ms)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()
        self._latest_payload: SnapshotPayload | None = None

    def bind_snapshot_queue(self, data_queue: Any) -> None:
        self._data_queue = data_queue

    def _setup_ui(self) -> None:
        central = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(16, 16, 16, 16)
        grid.setSpacing(12)
        cols = max(1, int(len(self._plots_config) ** 0.5) or 1)
        row = col = 0
        for idx, plot in enumerate(self._plots_config):
            # Create plot with time axis by default
            time_axis = TimeAxisItem(orientation='bottom')
            widget = pg.PlotWidget(title=plot.label or plot.signal_id, axisItems={'bottom': time_axis})
            widget.setMenuEnabled(False)
            widget.showGrid(x=True, y=True, alpha=0.2)
            
            # PERFORMANCE CRITICAL: Disable auto-ranging (from old DAQ)
            widget.enableAutoRange(False, False)
            widget.setMouseEnabled(x=True, y=True)  # Allow manual zoom/pan only
            
            if plot.y_min is not None or plot.y_max is not None:
                widget.setYRange(
                    plot.y_min if plot.y_min is not None else -1,
                    plot.y_max if plot.y_max is not None else 1,
                )
            axes_pen = pg.mkPen("#6c7a89")
            widget.getAxis("left").setPen(axes_pen)
            widget.getAxis("bottom").setPen(axes_pen)
            widget.getPlotItem().setLabels(left=plot.label or plot.signal_id, bottom="Time")
            color = plot.color or self._palette[idx % len(self._palette)]
            
            # PERFORMANCE CRITICAL: Optimize curve rendering (from old DAQ)
            curve = widget.plot(
                pen=pg.mkPen(pg.mkColor(color), width=1.5),  # Thinner lines = faster
                # Key optimizations:
                skipFiniteCheck=True,  # Skip NaN checks (we know data is clean)
                # Note: downsample/clipToView will be set during setData() calls
            )
            # Enable clipping to visible region only
            curve.setClipToView(True)

            # Add value label using LabelItem which has fixed positioning
            value_label = pg.LabelItem(
                text="",
                color="#f5f7fa",
                size="10pt",
                parent=widget.getPlotItem()
            )
            # Position in top-right corner (justifyContent and anchors handled by LabelItem)
            value_label.anchor(itemPos=(1, 0), parentPos=(1, 0), offset=(-10, 10))
            self._value_labels[plot.signal_id] = value_label
            self._time_axes[plot.signal_id] = time_axis

            grid.addWidget(widget, row, col)
            col += 1
            if col >= cols:
                col = 0
                row += 1
            self._curves[plot.signal_id] = curve
            self._widgets[plot.signal_id] = widget
        central.setLayout(grid)
        self.setCentralWidget(central)

    def _on_tick(self) -> None:
        import time as time_module

        if self._stop_event and self._stop_event.is_set():
            QtWidgets.QApplication.instance().quit()
            return
        payload = self._drain_queue()
        if payload is None:
            payload = self._latest_payload
        if payload is None:
            return
        self._latest_payload = payload

        for signal_id, curve in self._curves.items():
            data = payload.get(signal_id)
            if not data:
                continue
            timestamps, values = data
            ts_array = np.asarray(timestamps, dtype=float)
            val_array = np.asarray(values, dtype=float)
            if ts_array.size == 0:
                continue

            widget = self._widgets.get(signal_id)
            plot_cfg = next((p for p in self._plots_config if p.signal_id == signal_id), None)
            value_label = self._value_labels.get(signal_id)

            # Handle scatter vs time-series
            is_scatter = val_array.ndim == 2 and val_array.shape[1] >= 3

            if is_scatter:
                # Scatter plot: columns are [timestamp, x_value, y_value]
                x_data = val_array[:, 1]
                y_data = val_array[:, 2]
                
                # PERFORMANCE: Downsample scatter data if too many points
                max_scatter_points = 500
                if len(x_data) > max_scatter_points:
                    step = len(x_data) // max_scatter_points
                    x_data = x_data[::step]
                    y_data = y_data[::step]
                
                curve.setData(x_data, y_data)

                # Update value label for scatter (show last point)
                if value_label and len(x_data) > 0:
                    last_x = x_data[-1]
                    last_y = y_data[-1]
                    value_label.setText(f"<span style='color: #f5f7fa; background-color: rgba(0,0,0,180); padding: 4px;'>X: {last_x:.4f}<br/>Y: {last_y:.4f}</span>")

                # Update axis labels for scatter plot (no time axis)
                if widget and plot_cfg:
                    x_label = plot_cfg.x_axis_label or "X"
                    y_label = plot_cfg.y_axis_label or "Y"
                    widget.getPlotItem().setLabels(bottom=x_label, left=y_label)
                    # Disable time formatting for scatter
                    time_axis = self._time_axes.get(signal_id)
                    if time_axis:
                        time_axis._t0 = None
            else:
                # Time series: timestamps vs values
                # Initialize start time on first data
                if self._t0 is None and ts_array.size > 0:
                    self._t0 = ts_array[0]
                    # Set t0 in all time axes
                    for ta in self._time_axes.values():
                        ta.set_start_time(self._t0)

                # Convert to relative time (seconds since start)
                if self._t0 is not None:
                    relative_time = ts_array - self._t0
                else:
                    relative_time = ts_array

                # PERFORMANCE CRITICAL: Auto-downsample for rendering (from old DAQ)
                # PyQtGraph will downsample automatically, but we can help it
                max_render_points = 1000  # Enough for smooth curves on 4K
                if len(relative_time) > max_render_points:
                    # Use PyQtGraph's built-in peak downsampling
                    curve.setData(
                        relative_time,
                        val_array,
                        downsample=max_render_points,
                        downsampleMethod='peak'  # Preserve min/max envelope
                    )
                else:
                    curve.setData(relative_time, val_array)

                # Update value label for time series (show latest value with wall-clock time)
                if value_label and val_array.size > 0 and self._t0 is not None:
                    latest_value = val_array[-1]
                    latest_timestamp = ts_array[-1]

                    # Format as wall-clock time
                    time_struct = time_module.localtime(latest_timestamp)
                    time_str = time_module.strftime("%H:%M:%S", time_struct)

                    value_label.setText(f"<span style='color: #f5f7fa; background-color: rgba(0,0,0,180); padding: 4px;'>{latest_value:.4f}<br/>@ {time_str}</span>")

                # Update axis labels for time series
                if widget and plot_cfg:
                    x_label = plot_cfg.x_axis_label or "Time"
                    y_label = plot_cfg.y_axis_label or plot_cfg.label or signal_id
                    widget.getPlotItem().setLabels(bottom=x_label, left=y_label)

    def _drain_queue(self) -> SnapshotPayload | None:
        if not self._data_queue:
            return None
        latest: SnapshotPayload | None = None
        while True:
            try:
                latest = self._data_queue.get_nowait()
            except queue.Empty:
                break
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Snapshot queue error: %s", exc)
                break
        return latest


class UiApp(QtWidgets.QApplication):
    def __init__(self, argv: Iterable[str] | None = None) -> None:
        super().__init__(list(argv or []))
        self.setApplicationName("LabDAQ")
        self.setQuitOnLastWindowClosed(True)
