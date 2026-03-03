from __future__ import annotations

import logging
import queue
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Mapping

import numpy as np

from src.core.models import ReadMode, SampleBatch
from src.core.sinks.ui.aggregator import DataAggregator, create_decimator

try:
    import pyqtgraph as pg
    from PyQt5 import QtCore, QtGui, QtWidgets
except ImportError as exc:  # pragma: no cover - optional dependency
    raise RuntimeError("PyQtGraph UI sink requires the 'ui' extra (pip install labdaq[ui]).") from exc

logger = logging.getLogger(__name__)

SnapshotPayload = Mapping[str, Any]

try:
    import psutil
except Exception:  # pragma: no cover - optional dependency
    psutil = None  # type: ignore[assignment]


def _truncate_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)] + "..."


@dataclass
class CurveDescriptor:
    signal_id: str
    label: str | None = None
    color: str | None = None


@dataclass
class ConstantLine:
    """Descriptor for a constant horizontal line on a plot."""
    value: float
    label: str | None = None
    color: str | None = None
    style: str = "solid"  # "solid", "dash", "dot"


@dataclass
class PlotDescriptor:
    id: str
    curves: list[CurveDescriptor]
    title: str | None = None
    y_min: float | None = None
    y_max: float | None = None
    x_axis_label: str | None = None
    y_axis_label: str | None = None
    constant_lines: list[ConstantLine] | None = None  # NEW: Support constant threshold lines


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


class HoverablePlotWidget(pg.PlotWidget):
    """PlotWidget that signals when the mouse leaves the widget area."""

    def __init__(self, plot_id: str, on_leave_callback: Any, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plot_id = plot_id
        self.on_leave_callback = on_leave_callback

    def leaveEvent(self, event):
        self.on_leave_callback(self.plot_id)
        super().leaveEvent(event)


class LivePlotWindow(QtWidgets.QMainWindow):
    def __init__(
        self,
        plots: Iterable[PlotDescriptor],
        refresh_ms: int,
        stop_event: Any | None = None,
        display_points: int | None = None,
        window_seconds: float = 60.0,
        max_points: int = 10000,
        decimation: str = "minmax",
        ingest_nth: int = 1,
    ) -> None:
        super().__init__()
        self.setWindowTitle("LabDAQ Live Plots")
        self._plots_config = list(plots)
        self._refresh_ms = refresh_ms
        self._display_points = max(100, int(display_points)) if display_points else 2000
        self._curves: Dict[str, list[pg.PlotDataItem]] = {}  # signal_id -> list of curves
        self._widgets: Dict[str, pg.PlotWidget] = {}
        self._value_labels: Dict[str, pg.LabelItem] = {}
        self._time_axes: Dict[str, TimeAxisItem] = {}  # Store time axis refs
        self._crosshairs: Dict[str, Dict[str, Any]] = {}  # plot_id -> {v: line, h: {signal_id: line}}
        self._markers: Dict[str, Dict[str, pg.ScatterPlotItem]] = {}  # plot_id -> {signal_id: scatter_item}
        self._curve_visibility: Dict[str, bool] = {}  # signal_id -> is_visible (tracked via legend clicks)
        self._constant_line_items: Dict[str, list[pg.InfiniteLine]] = {}  # plot_id -> list of constant lines
        self._data_queue: Any = None
        self._stop_event = stop_event
        self._t0: float | None = None  # Reference time for relative timestamps
        self._hovering_plot_id: str | None = None
        self._signal_to_plot_id: Dict[str, str] = {}  # Map signal_id to plot_id for fast lookup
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
        self._last_versions: Dict[str, int] = {}
        signal_ids = sorted({curve.signal_id for plot in self._plots_config for curve in plot.curves})
        self._local_aggregator = DataAggregator(
            signal_ids=signal_ids,
            window_seconds=float(window_seconds),
            max_points=int(max_points),
            decimator=create_decimator(decimation),
            ingest_nth=int(max(1, ingest_nth)),
            display_points=int(self._display_points),
        )

        # UX: Add toolbar for controls
        self._setup_toolbar()

    def bind_snapshot_queue(self, data_queue: Any) -> None:
        self._data_queue = data_queue

    def _setup_toolbar(self) -> None:
        toolbar = QtWidgets.QToolBar("Controls")
        self.addToolBar(toolbar)

        # Pause Action
        self._pause_action = QtWidgets.QAction("Pause Updates", self)
        self._pause_action.setCheckable(True)
        self._pause_action.setStatusTip("Pause live plotting to inspect data")
        toolbar.addAction(self._pause_action)

        # Fit View Action
        fit_action = QtWidgets.QAction("Fit All", self)
        fit_action.setStatusTip("Auto-scale all plots to fit current data")
        fit_action.triggered.connect(self._on_fit_all)
        toolbar.addAction(fit_action)

    def _on_fit_all(self) -> None:
        """Auto-range all plots once, including constant lines."""
        for plot_id, widget in self._widgets.items():
            # Enable auto-range to fit all data points
            widget.enableAutoRange()

            # Also ensure constant lines are in view
            const_lines = self._constant_line_items.get(plot_id, [])
            if const_lines and self._latest_payload:
                # Get current Y range from auto-range
                view_box = widget.getPlotItem().getViewBox()
                [[x_min, x_max], [y_min, y_max]] = view_box.viewRange()

                # Expand range to include all constant lines
                for const_line_item in const_lines:
                    const_y = const_line_item.value()
                    y_min = min(y_min, const_y)
                    y_max = max(y_max, const_y)

                # Add 5% padding
                y_range = y_max - y_min
                if y_range > 0:
                    padding = y_range * 0.05
                    widget.setYRange(y_min - padding, y_max + padding, padding=0)

    def _on_legend_click(self, plot_id: str, evt: Any) -> None:
        """Handle legend item clicks to track curve visibility."""
        widget = self._widgets.get(plot_id)
        if not widget:
            return

        legend = widget.plotItem.legend
        if not legend:
            return

        # PyQtGraph legend toggles curve visibility automatically
        # We just need to track the state for our hover logic
        # Small delay to let PyQtGraph update first
        QtCore.QTimer.singleShot(50, lambda: self._update_visibility_tracking(plot_id))

    def _update_visibility_tracking(self, plot_id: str) -> None:
        """Update internal visibility tracking based on actual curve visibility."""
        plot_cfg = next((p for p in self._plots_config if p.id == plot_id), None)
        if not plot_cfg:
            return

        for curve_desc in plot_cfg.curves:
            curves = self._curves.get(curve_desc.signal_id, [])
            if curves:
                # Check if the curve is visible (PyQtGraph sets this when legend is clicked)
                is_visible = curves[0].isVisible()
                self._curve_visibility[curve_desc.signal_id] = is_visible

    def _format_number(self, value: float) -> str:
        """Format float with space separators and fixed decimals."""
        # Use space as thousands separator, 4 decimals fixed for stability
        # We can make precision configurable later if needed
        return f"{value:,.4f}".replace(",", " ")

    def _on_mouse_leave(self, plot_id: str) -> None:
        """Handle mouse leaving the widget area."""
        self._clear_crosshair(plot_id)

    def _on_mouse_click(self, plot_id: str, evt: tuple) -> None:
        """Handle mouse click to clear crosshair."""
        self._clear_crosshair(plot_id)

    def _clear_crosshair(self, plot_id: str) -> None:
        """Hide crosshair and reset label."""
        if self._hovering_plot_id == plot_id:
            self._hovering_plot_id = None

        lines = self._crosshairs.get(plot_id, {})
        if isinstance(lines, dict):
            if lines.get('v'): lines['v'].setVisible(False)
            # Hide all horizontal lines
            h_lines = lines.get('h', {})
            if isinstance(h_lines, dict):
                for h_line in h_lines.values():
                    h_line.setVisible(False)
            elif hasattr(h_lines, 'setVisible'):
                h_lines.setVisible(False)

        markers = self._markers.get(plot_id, {})
        for marker in markers.values():
            marker.setVisible(False)

        self._update_plot_label(plot_id, hover_x=None)

    def _on_mouse_move(self, plot_id: str, evt: tuple) -> None:
        """Handle mouse movement to update crosshair and value labels."""
        pos = evt[0]
        widget = self._widgets.get(plot_id)
        if not widget:
            return

        plot_item = widget.getPlotItem()
        vb = plot_item.vb

        # Check if mouse is within the ViewBox (data area)
        if vb.sceneBoundingRect().contains(pos):
            mouse_point = vb.mapSceneToView(pos)
            x_val = mouse_point.x()

            # Set hovering state to pause updates for this plot
            self._hovering_plot_id = plot_id

            # Find the nearest data point across all curves
            best_x = x_val
            min_dist = float('inf')

            plot_cfg = next((p for p in self._plots_config if p.id == plot_id), None)
            if plot_cfg and self._latest_payload:
                # First pass: find best X (snap to closest point) - only consider VISIBLE curves
                for curve_desc in plot_cfg.curves:
                    # Skip if curve is hidden
                    if not self._curve_visibility.get(curve_desc.signal_id, True):
                        continue

                    data = self._latest_payload.get(curve_desc.signal_id)
                    if not data: continue
                    timestamps, values = self._extract_signal_data(data)
                    ts_array = np.asarray(timestamps, dtype=float)
                    val_array = np.asarray(values, dtype=float)
                    if ts_array.size == 0: continue

                    # Skip scatter plots for snapping logic
                    if val_array.ndim == 2 and val_array.shape[1] >= 3:
                        continue

                    # Calculate relative time
                    if self._t0 is not None:
                        relative_time = ts_array - self._t0
                    else:
                        relative_time = ts_array

                    # Find nearest index
                    idx = np.searchsorted(relative_time, x_val)
                    if idx > 0 and (idx == len(relative_time) or abs(x_val - relative_time[idx-1]) < abs(x_val - relative_time[idx])):
                        idx -= 1

                    if idx < len(relative_time):
                        dist = abs(x_val - relative_time[idx])
                        if dist < min_dist:
                            min_dist = dist
                            best_x = relative_time[idx]

                # Second pass: update markers and horizontal lines - only for VISIBLE curves
                markers = self._markers.get(plot_id, {})
                h_lines = self._crosshairs.get(plot_id, {}).get('h', {})

                for curve_desc in plot_cfg.curves:
                    marker = markers.get(curve_desc.signal_id)
                    h_line = h_lines.get(curve_desc.signal_id)

                    # Skip if curve is hidden
                    if not self._curve_visibility.get(curve_desc.signal_id, True):
                        if marker:
                            marker.setVisible(False)
                        if h_line:
                            h_line.setVisible(False)
                        continue

                    if not marker: continue

                    data = self._latest_payload.get(curve_desc.signal_id)
                    if not data:
                        marker.setVisible(False)
                        if h_line: h_line.setVisible(False)
                        continue

                    timestamps, values = self._extract_signal_data(data)
                    ts_array = np.asarray(timestamps, dtype=float)
                    val_array = np.asarray(values, dtype=float)

                    # Skip scatter plots
                    if val_array.ndim == 2 and val_array.shape[1] >= 3:
                        marker.setVisible(False)
                        if h_line: h_line.setVisible(False)
                        continue

                    if self._t0 is not None:
                        relative_time = ts_array - self._t0
                    else:
                        relative_time = ts_array

                    # Find value at best_x
                    idx = np.searchsorted(relative_time, best_x)
                    if idx > 0 and (idx == len(relative_time) or abs(best_x - relative_time[idx-1]) < abs(best_x - relative_time[idx])):
                        idx -= 1

                    if idx < len(relative_time):
                        this_x = relative_time[idx]
                        this_y = val_array[idx]

                        marker.setData([this_x], [this_y])
                        marker.setVisible(True)

                        if h_line:
                            h_line.setPos(this_y)
                            h_line.setVisible(True)
                    else:
                        marker.setVisible(False)
                        if h_line: h_line.setVisible(False)

            # Show vertical crosshair
            lines = self._crosshairs.get(plot_id, {})
            if isinstance(lines, dict):
                if lines.get('v'):
                    lines['v'].setPos(best_x)
                    lines['v'].setVisible(True)

            # Update label with hovered values
            self._update_plot_label(plot_id, hover_x=best_x)
        else:
            # Hide crosshair
            self._clear_crosshair(plot_id)

    def _update_plot_label(self, plot_id: str, hover_x: float | None = None) -> None:
        """Update the value label for a specific plot, optionally for a specific X coordinate."""
        import time as time_module

        plot_cfg = next((p for p in self._plots_config if p.id == plot_id), None)
        if not plot_cfg:
            return

        value_label = self._value_labels.get(plot_id)
        if not value_label:
            return

        # If we don't have data yet, do nothing
        if self._latest_payload is None:
            return

        label_lines = []
        display_ts = 0.0

        # If hovering, we want to show the timestamp of the hovered point
        # If not hovering, we show the latest timestamp

        for curve_desc in plot_cfg.curves:
            # Skip if curve is hidden
            if not self._curve_visibility.get(curve_desc.signal_id, True):
                continue

            data = self._latest_payload.get(curve_desc.signal_id)
            if not data:
                continue
            timestamps, values = self._extract_signal_data(data)
            ts_array = np.asarray(timestamps, dtype=float)
            val_array = np.asarray(values, dtype=float)

            if val_array.size == 0:
                continue

            is_scatter = val_array.ndim == 2 and val_array.shape[1] >= 3
            name = curve_desc.label or curve_desc.signal_id

            if is_scatter:
                # Scatter plots: X is value, not time. Hover logic is different (nearest neighbor in 2D)
                # For now, just show latest for scatter to keep it simple, or implement 2D search later
                last_x = val_array[-1, 1]
                last_y = val_array[-1, 2]
                x_str = self._format_number(last_x)
                y_str = self._format_number(last_y)
                label_lines.append(f"{name}: X={x_str}, Y={y_str}")
                display_ts = max(display_ts, ts_array[-1])
            else:
                # Time series
                # Calculate relative time for X axis
                if self._t0 is not None:
                    relative_time = ts_array - self._t0
                else:
                    relative_time = ts_array

                if hover_x is not None:
                    # Find nearest point to hover_x
                    # Use searchsorted for O(log N) lookup
                    idx = np.searchsorted(relative_time, hover_x)

                    # Check if prev or next is closer
                    if idx > 0 and (idx == len(relative_time) or abs(hover_x - relative_time[idx-1]) < abs(hover_x - relative_time[idx])):
                        idx -= 1

                    if idx < len(val_array):
                        val = val_array[idx]
                        val_str = self._format_number(val)
                        label_lines.append(f"{name}: {val_str}")
                        # Use the timestamp of the found point
                        display_ts = ts_array[idx]
                else:
                    # Show latest
                    last_val = val_array[-1]
                    val_str = self._format_number(last_val)
                    label_lines.append(f"{name}: {val_str}")
                    display_ts = max(display_ts, ts_array[-1])

        if label_lines:
            # Add timestamp at the bottom
            if display_ts > 0:
                time_struct = time_module.localtime(display_ts)
                time_str = time_module.strftime("%H:%M:%S", time_struct)

                # Add indicator if hovering
                prefix = "Cursor @" if hover_x is not None else "Latest @"
                label_lines.append(f"<span style='font-size: 8pt; color: #888;'>{prefix} {time_str}</span>")

            full_text = "<br/>".join(label_lines)
            # Use monospace font for stable width
            value_label.setText(f"<span style='color: #f5f7fa; background-color: rgba(0,0,0,180); padding: 4px; font-family: Consolas, monospace;'>{full_text}</span>")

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

            # Use custom HoverablePlotWidget to detect mouse leave events
            widget = HoverablePlotWidget(
                plot_id=plot.id,
                on_leave_callback=self._on_mouse_leave,
                title=plot.title or f"Plot {idx+1}",
                axisItems={'bottom': time_axis}
            )
            widget.setMenuEnabled(False)
            widget.showGrid(x=True, y=True, alpha=0.2)

            # PERFORMANCE CRITICAL: Disable auto-ranging (from old DAQ)
            # widget.enableAutoRange(False, False)
            # User requested auto-range by default
            widget.enableAutoRange(True, True)
            widget.setMouseEnabled(x=True, y=True)  # Allow manual zoom/pan only

            if plot.y_min is not None or plot.y_max is not None:
                widget.setYRange(
                    plot.y_min if plot.y_min is not None else -1,
                    plot.y_max if plot.y_max is not None else 1,
                )
            axes_pen = pg.mkPen("#6c7a89")
            widget.getAxis("left").setPen(axes_pen)
            widget.getAxis("bottom").setPen(axes_pen)
            widget.getPlotItem().setLabels(
                left=plot.y_axis_label or "Value",
                bottom=plot.x_axis_label or "Time"
            )

            # Add Legend if multiple curves
            legend = None
            if len(plot.curves) > 1:
                legend = widget.addLegend(offset=(10, 10))

            # Add constant lines BEFORE curves so they appear behind data
            self._constant_line_items[plot.id] = []
            if plot.constant_lines:
                logger.info(f"Adding {len(plot.constant_lines)} constant line(s) to plot {plot.id}")
                for const_line in plot.constant_lines:
                    logger.info(f"  Constant line: value={const_line.value}, label={const_line.label}, color={const_line.color}, style={const_line.style}")

                    # Determine line style
                    if const_line.style == "dash":
                        line_style = QtCore.Qt.DashLine
                    elif const_line.style == "dot":
                        line_style = QtCore.Qt.DotLine
                    else:
                        line_style = QtCore.Qt.SolidLine

                    # Use provided color or default to gray
                    line_color = const_line.color or "#888888"
                    pen = pg.mkPen(line_color, width=2, style=line_style)

                    # Create horizontal infinite line
                    const_line_item = pg.InfiniteLine(
                        pos=const_line.value,
                        angle=0,  # Horizontal
                        movable=False,
                        pen=pen,
                        label=const_line.label or f"Threshold: {const_line.value}",
                        labelOpts={'position': 0.95, 'color': line_color}
                    )
                    widget.addItem(const_line_item)
                    self._constant_line_items[plot.id].append(const_line_item)
                    logger.info(f"  Added constant line at Y={const_line.value}")

                    # Add to legend if label provided and legend exists
                    if legend and const_line.label:
                        # Create a dummy curve item for legend
                        dummy_curve = widget.plot([0], [0], pen=pen, name=const_line.label)
                        dummy_curve.hide()  # Hide the actual curve
            else:
                logger.info(f"No constant lines for plot {plot.id}")

            # Add value label using LabelItem which has fixed positioning
            value_label = pg.LabelItem(
                text="",
                color="#f5f7fa",
                size="10pt",
                parent=widget.getPlotItem()
            )
            # Position in top-right corner (justifyContent and anchors handled by LabelItem)
            value_label.anchor(itemPos=(1, 0), parentPos=(1, 0), offset=(-10, 10))
            self._value_labels[plot.id] = value_label
            self._time_axes[plot.id] = time_axis
            self._widgets[plot.id] = widget

            # Add Crosshairs (InfiniteLine)
            v_line = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen('#f5f7fa', width=1, style=QtCore.Qt.DashLine))
            v_line.setVisible(False)
            widget.addItem(v_line)

            # Initialize crosshair structure
            self._crosshairs[plot.id] = {'v': v_line, 'h': {}}

            # Connect mouse move event for crosshair
            # Use a closure to capture plot_id
            def make_mouse_move_handler(pid):
                def handler(evt):
                    self._on_mouse_move(pid, evt)
                return handler

            # We need to keep a reference to the proxy to prevent garbage collection
            if not hasattr(self, '_proxies'):
                self._proxies = []
            proxy_move = pg.SignalProxy(widget.scene().sigMouseMoved, rateLimit=60, slot=make_mouse_move_handler(plot.id))
            self._proxies.append(proxy_move)

            # Connect mouse click event to clear crosshair
            def make_click_handler(pid):
                def handler(evt):
                    self._on_mouse_click(pid, evt)
                return handler

            proxy_click = pg.SignalProxy(widget.scene().sigMouseClicked, slot=make_click_handler(plot.id))
            self._proxies.append(proxy_click)

            self._markers[plot.id] = {}
            for curve_idx, curve_desc in enumerate(plot.curves):
                # Map signal to plot for fast lookup
                self._signal_to_plot_id[curve_desc.signal_id] = plot.id

                # Initialize visibility tracking (all curves start visible)
                self._curve_visibility[curve_desc.signal_id] = True

                color = curve_desc.color or self._palette[(idx + curve_idx) % len(self._palette)]

                # PERFORMANCE CRITICAL: Optimize curve rendering (from old DAQ)
                curve = widget.plot(
                    pen=pg.mkPen(pg.mkColor(color), width=1.5),  # Thinner lines = faster
                    name=curve_desc.label or curve_desc.signal_id,
                    # Key optimizations:
                    skipFiniteCheck=True,  # Skip NaN checks (we know data is clean)
                    # Note: downsample/clipToView will be set during setData() calls
                )
                # Enable clipping to visible region only
                curve.setClipToView(True)

                if curve_desc.signal_id not in self._curves:
                    self._curves[curve_desc.signal_id] = []
                self._curves[curve_desc.signal_id].append(curve)

                # Add marker for this curve (hidden by default)
                marker = pg.ScatterPlotItem(
                    size=10,
                    pen=pg.mkPen('#f5f7fa', width=1),
                    brush=pg.mkBrush(color),
                    symbol='o',
                    pxMode=True
                )
                marker.setVisible(False)
                widget.addItem(marker)
                self._markers[plot.id][curve_desc.signal_id] = marker

                # Add horizontal line for this curve (hidden by default)
                # Use same color but dashed and slightly transparent
                h_pen = pg.mkPen(pg.mkColor(color), width=1, style=QtCore.Qt.DashLine)
                h_line = pg.InfiniteLine(angle=0, movable=False, pen=h_pen)
                h_line.setVisible(False)
                widget.addItem(h_line)
                self._crosshairs[plot.id]['h'][curve_desc.signal_id] = h_line

            # Connect legend item clicks to track visibility
            if legend:
                legend.scene().sigMouseClicked.connect(
                    lambda evt, pid=plot.id: self._on_legend_click(pid, evt)
                )

            grid.addWidget(widget, row, col)
            col += 1
            if col >= cols:
                col = 0
                row += 1
        central.setLayout(grid)
        self.setCentralWidget(central)

    def _on_tick(self) -> None:

        if self._stop_event and self._stop_event.is_set():
            QtWidgets.QApplication.instance().quit()
            return
        queue_items = self._drain_queue_items()
        payload = None
        ingested = False
        for item in queue_items:
            if isinstance(item, dict) and item.get("_kind") == "sample_batch":
                self._ingest_batch_payload(item)
                ingested = True
            else:
                payload = item

        # If paused, we still drain the queue to prevent overflow, but we don't update the plots
        if self._pause_action.isChecked():
            return

        if ingested:
            snapshot = self._local_aggregator.snapshot()
            if snapshot:
                self._latest_payload = {
                    sid: {
                        "timestamps": snap.timestamps,
                        "values": snap.values,
                        "version": snap.version,
                    }
                    for sid, snap in snapshot.items()
                }

        if payload is None:
            payload = self._latest_payload
        if payload is None:
            return

        # Normalize payload and merge incremental updates
        if isinstance(payload, dict):
            update_type = payload.get("_update_type", "full")
            if update_type == "incremental":
                self._merge_incremental_payload(payload)
            else:
                self._latest_payload = self._normalize_payload(payload)
        else:
            # Legacy tuple payloads
            self._latest_payload = payload

        if not isinstance(self._latest_payload, dict):
            return

        # 1. Update all curves with new data
        for signal_id, curves in self._curves.items():
            data = self._latest_payload.get(signal_id)
            if not data:
                continue

            if isinstance(data, dict):
                version = int(data.get("version", -1))
                if self._last_versions.get(signal_id) == version:
                    continue
                self._last_versions[signal_id] = version

            timestamps, values = self._extract_signal_data(data)
            ts_array = np.asarray(timestamps, dtype=float)
            val_array = np.asarray(values, dtype=float)
            if ts_array.size == 0:
                continue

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

                for curve in curves:
                    curve.setData(x_data, y_data)

                    # Disable time formatting for scatter plots
                    for plot_id, widget in self._widgets.items():
                        if curve in widget.getPlotItem().listDataItems():
                            time_axis = self._time_axes.get(plot_id)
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

                # PERFORMANCE CRITICAL: Limit rendered points
                # PyQtGraph can handle more, but for 24h@1Hz we need aggressive decimation
                max_render_points = self._display_points

                if len(relative_time) > max_render_points:
                    # Use PyQtGraph's built-in downsampling
                    step = max(1, int(len(relative_time) / max_render_points))
                    downsample_args = {
                        'downsample': step,
                        'downsampleMethod': 'peak'  # Preserves envelope
                    }
                else:
                    downsample_args = {}

                for curve in curves:
                    curve.setData(relative_time, val_array, **downsample_args)

        # 2. Update value labels per plot (only if not hovering)
        # If hovering, the mouse move handler takes care of updates
        for plot in self._plots_config:
            # Check if crosshair is visible (implies hovering)
            is_hovering = False
            lines = self._crosshairs.get(plot.id)
            if isinstance(lines, dict):
                if lines.get('v') and lines['v'].isVisible():
                    is_hovering = True
            elif lines and hasattr(lines, 'isVisible') and lines.isVisible():
                # Backward compatibility or if lines is just the object
                is_hovering = True

            if is_hovering:
                continue

            self._update_plot_label(plot.id, hover_x=None)

    def _normalize_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Strip meta keys and return only signal data."""
        return {k: v for k, v in payload.items() if k != "_update_type"}

    def _merge_incremental_payload(self, payload: dict[str, Any]) -> None:
        """Merge incremental updates into the cached payload."""
        if self._latest_payload is None or not isinstance(self._latest_payload, dict):
            self._latest_payload = {}

        for signal_id, data in payload.items():
            if signal_id == "_update_type":
                continue

            if not isinstance(data, dict):
                self._latest_payload[signal_id] = data
                continue

            append = bool(data.get("append", False))
            existing = self._latest_payload.get(signal_id)
            if not append or not isinstance(existing, dict):
                self._latest_payload[signal_id] = data
                continue

            try:
                old_t = np.asarray(existing.get("timestamps", []), dtype=np.float64)
                old_v = np.asarray(existing.get("values", []))
                new_t = np.asarray(data.get("timestamps", []), dtype=np.float64)
                new_v = np.asarray(data.get("values", []))

                if new_t.size == 0:
                    continue

                if old_t.size == 0:
                    merged_t = new_t
                    merged_v = new_v
                else:
                    merged_t = np.concatenate([old_t, new_t])
                    if old_v.ndim == 2 and new_v.ndim == 2:
                        merged_v = np.concatenate([old_v, new_v], axis=0)
                    else:
                        merged_v = np.concatenate([old_v.ravel(), new_v.ravel()])

                limit = int(self._display_points)
                if merged_t.size > limit:
                    merged_t = merged_t[-limit:]
                    merged_v = merged_v[-limit:] if merged_v.ndim == 1 else merged_v[-limit:, :]

                self._latest_payload[signal_id] = {
                    "timestamps": merged_t,
                    "values": merged_v,
                    "version": data.get("version", existing.get("version", -1)),
                    "append": False,
                }
            except Exception:
                self._latest_payload[signal_id] = data

    def _extract_signal_data(self, data: Any) -> tuple[Any, Any]:
        """Extract timestamps and values from payload data (dict or tuple)."""
        if isinstance(data, dict):
            timestamps = data.get("timestamps", [])
            values = data.get("values", [])
        else:
            timestamps, values = data

        # Trim to display_points (keep most recent points) to avoid UI cache growth
        try:
            limit = self._display_points
            if limit and len(timestamps) > limit:
                timestamps = timestamps[-limit:]
                values = values[-limit:]
        except Exception:
            pass

        return timestamps, values

    def _drain_queue(self) -> SnapshotPayload | None:
        items = self._drain_queue_items()
        return items[-1] if items else None

    def _drain_queue_items(self) -> list[Any]:
        if not self._data_queue:
            return []
        items: list[Any] = []
        while True:
            try:
                items.append(self._data_queue.get_nowait())
            except queue.Empty:
                break
            except Exception as exc:  # pragma: no cover - defensive
                logger.warning("Snapshot queue error: %s", exc)
                break
        return items

    def _ingest_batch_payload(self, payload: dict[str, Any]) -> None:
        signal_id = payload.get("signal_id")
        if not signal_id:
            return
        try:
            mode = ReadMode(payload.get("mode", "single"))
        except Exception:
            mode = ReadMode.SINGLE
        batch = SampleBatch(
            signal_id=str(signal_id),
            t0=float(payload.get("t0", 0.0)),
            dt=float(payload["dt"]) if payload.get("dt") is not None else None,
            values=np.asarray(payload.get("values", []), dtype=float),
            mode=mode,
            meta={},
            rtt_ms=float(payload["rtt_ms"]) if payload.get("rtt_ms") is not None else None,
            kind=str(payload.get("kind", "time_series")),
        )
        self._local_aggregator.ingest(batch)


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
        self.resize(920, 760)
        self.setStyleSheet("background-color: #0b0f16; color: #e6edf3;")
        self._stop_event = stop_event
        self._refresh_ms = max(100, int(refresh_ms))
        self._metrics_queue: Any = None
        self._latest_metrics: dict[str, Any] = {}
        self._status_value = QtWidgets.QLabel("WAITING")
        self._status_value.setStyleSheet("font-weight: 700; color: #ffd166;")
        self._status_reason = QtWidgets.QLabel("Waiting for metrics...")
        self._status_reason.setStyleSheet("font-size: 10px; color: #9aa0a6;")
        self._metric_labels: dict[str, QtWidgets.QLabel] = {}
        self._device_summary_label = QtWidgets.QLabel("Devices: --")
        self._device_summary_label.setStyleSheet("font-family: Consolas, monospace; color: #9aa0a6;")
        self._device_table: QtWidgets.QTableWidget | None = None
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

    def bind_metrics_queue(self, metrics_queue: Any) -> None:
        self._metrics_queue = metrics_queue

    def _setup_ui(self) -> None:
        central = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout()
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)

        header = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("System Health")
        title.setStyleSheet("font-size: 14px; font-weight: 700;")
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(QtWidgets.QLabel("Status:"))
        header.addWidget(self._status_value)
        layout.addLayout(header)
        layout.addWidget(self._status_reason)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignLeft)
        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 0)
        grid.setColumnMinimumWidth(0, 180)
        grid.setColumnMinimumWidth(1, 140)
        rows = [
            ("Uptime", "uptime"),
            ("Lag (s)", "lag_s"),
            ("Sample Age (s)", "sample_age_s"),
            ("Transport Idle (s)", "transport_idle_s"),
            ("Queue", "queue"),
            ("Dropped", "dropped"),
            ("Update Rate (Hz)", "update_rate"),
            ("Inc/Full", "ratio"),
            ("IPC (KB/s)", "ipc_kb_s"),
            ("Backend CPU (%)", "backend_cpu"),
            ("Backend Mem (MB)", "backend_mem"),
            ("UI CPU (%)", "ui_cpu"),
            ("UI Mem (MB)", "ui_mem"),
        ]
        for idx, (label, key) in enumerate(rows):
            lbl = QtWidgets.QLabel(f"{label}:")
            lbl.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
            val = QtWidgets.QLabel("--")
            val.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
            val.setStyleSheet("font-family: Consolas, monospace; min-width: 120px;")
            self._metric_labels[key] = val
            grid.addWidget(lbl, idx, 0)
            grid.addWidget(val, idx, 1)
        layout.addLayout(grid)
        layout.addWidget(self._device_summary_label)

        devices_group = QtWidgets.QGroupBox("Device Heartbeats")
        devices_layout = QtWidgets.QVBoxLayout(devices_group)
        self._device_table = QtWidgets.QTableWidget(0, 6)
        self._device_table.setHorizontalHeaderLabels(
            ["Device", "State", "Last OK (s)", "Errors", "Restart #", "Last Error"]
        )
        self._device_table.horizontalHeader().setStretchLastSection(True)
        self._device_table.verticalHeader().setVisible(False)
        self._device_table.setAlternatingRowColors(True)
        self._device_table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self._device_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self._device_table.setMinimumHeight(180)
        devices_layout.addWidget(self._device_table)
        layout.addWidget(devices_group)

        plots_group = QtWidgets.QGroupBox("Live Metrics")
        plots_layout = QtWidgets.QVBoxLayout(plots_group)
        plots_layout.setContentsMargins(8, 8, 8, 8)
        plots_layout.setSpacing(6)

        plots_grid = QtWidgets.QGridLayout()
        plots_grid.setHorizontalSpacing(8)
        plots_grid.setVerticalSpacing(8)

        self._plot_lag = pg.PlotWidget(title="Lag (s)")
        self._plot_lag.showGrid(x=True, y=True, alpha=0.2)
        self._plot_lag.setLabel("bottom", "Time (s)")
        self._curve_lag = self._plot_lag.plot(pen=pg.mkPen("#ffdd57", width=1.8))

        self._plot_sample_age = pg.PlotWidget(title="Sample Age (s)")
        self._plot_sample_age.showGrid(x=True, y=True, alpha=0.2)
        self._plot_sample_age.setLabel("bottom", "Time (s)")
        self._curve_sample_age = self._plot_sample_age.plot(pen=pg.mkPen("#ffd166", width=1.8))

        self._plot_transport_idle = pg.PlotWidget(title="Transport Idle (s)")
        self._plot_transport_idle.showGrid(x=True, y=True, alpha=0.2)
        self._plot_transport_idle.setLabel("bottom", "Time (s)")
        self._curve_transport_idle = self._plot_transport_idle.plot(pen=pg.mkPen("#f9844a", width=1.8))

        self._plot_queue = pg.PlotWidget(title="Queue Utilization (%)")
        self._plot_queue.showGrid(x=True, y=True, alpha=0.2)
        self._plot_queue.setLabel("bottom", "Time (s)")
        self._curve_queue = self._plot_queue.plot(pen=pg.mkPen("#209cee", width=1.8))

        self._plot_drop = pg.PlotWidget(title="Dropped Updates Rate (/s)")
        self._plot_drop.showGrid(x=True, y=True, alpha=0.2)
        self._plot_drop.setLabel("bottom", "Time (s)")
        self._curve_drop_rate = self._plot_drop.plot(pen=pg.mkPen("#ff3860", width=1.8))

        self._plot_backend_cpu = pg.PlotWidget(title="Backend CPU (%)")
        self._plot_backend_cpu.showGrid(x=True, y=True, alpha=0.2)
        self._plot_backend_cpu.setLabel("bottom", "Time (s)")
        self._curve_backend_cpu = self._plot_backend_cpu.plot(pen=pg.mkPen("#48c774", width=1.8))

        self._plot_ui_cpu = pg.PlotWidget(title="UI CPU (%)")
        self._plot_ui_cpu.showGrid(x=True, y=True, alpha=0.2)
        self._plot_ui_cpu.setLabel("bottom", "Time (s)")
        self._curve_ui_cpu = self._plot_ui_cpu.plot(pen=pg.mkPen("#b86bff", width=1.8))

        self._plot_backend_mem = pg.PlotWidget(title="Backend Memory (MB)")
        self._plot_backend_mem.showGrid(x=True, y=True, alpha=0.2)
        self._plot_backend_mem.setLabel("bottom", "Time (s)")
        self._curve_backend_mem = self._plot_backend_mem.plot(pen=pg.mkPen("#ff9f1c", width=1.8))

        self._plot_ui_mem = pg.PlotWidget(title="UI Memory (MB)")
        self._plot_ui_mem.showGrid(x=True, y=True, alpha=0.2)
        self._plot_ui_mem.setLabel("bottom", "Time (s)")
        self._curve_ui_mem = self._plot_ui_mem.plot(pen=pg.mkPen("#00d1b2", width=1.8))

        plots_grid.addWidget(self._plot_lag, 0, 0)
        plots_grid.addWidget(self._plot_sample_age, 0, 1)
        plots_grid.addWidget(self._plot_transport_idle, 1, 0)
        plots_grid.addWidget(self._plot_queue, 1, 1)
        plots_grid.addWidget(self._plot_drop, 2, 0)
        plots_grid.addWidget(self._plot_backend_cpu, 2, 1)
        plots_grid.addWidget(self._plot_ui_cpu, 3, 0)
        plots_grid.addWidget(self._plot_backend_mem, 3, 1)
        plots_grid.addWidget(self._plot_ui_mem, 4, 0, 1, 2)
        plots_layout.addLayout(plots_grid)

        layout.addWidget(plots_group)

        central.setLayout(layout)
        self.setCentralWidget(central)

    def _on_tick(self) -> None:
        if self._stop_event and self._stop_event.is_set():
            QtWidgets.QApplication.instance().quit()
            return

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
            label.setStyleSheet("font-family: Consolas, monospace; color: #ef476f; font-weight: 700;")
        elif severity == "warn":
            label.setStyleSheet("font-family: Consolas, monospace; color: #ffd166; font-weight: 700;")
        else:
            label.setStyleSheet("font-family: Consolas, monospace; color: #f5f7fa;")

    def _update_labels(self, metrics: dict[str, Any]) -> None:
        now = time.time()
        last_ts = float(metrics.get("timestamp", now))
        age = max(0.0, now - last_ts)

        sent = int(metrics.get("updates_sent", 0))
        dropped = int(metrics.get("updates_dropped", 0))
        inc = int(metrics.get("incremental_updates", 0))
        full = int(metrics.get("full_updates", 0))
        lag = float(metrics.get("lag_s", 0.0))
        sample_age = float(metrics.get("sample_age_s", lag))
        transport_idle = float(metrics.get("transport_idle_s", 0.0))
        queue_size = int(metrics.get("queue_size", 0))
        queue_max = max(1, int(metrics.get("queue_max", 1)))
        queue_percent = (queue_size / queue_max) * 100.0 if queue_max > 0 else 0.0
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
        self._metric_labels["lag_s"].setText(f"{lag:.3f}")
        self._metric_labels["sample_age_s"].setText(f"{sample_age:.3f}")
        self._metric_labels["transport_idle_s"].setText(f"{transport_idle:.3f}")
        self._metric_labels["queue"].setText(f"{queue_size}/{queue_max}")
        self._metric_labels["dropped"].setText(str(dropped))
        self._metric_labels["update_rate"].setText(f"{update_rate:.2f}")
        self._metric_labels["ratio"].setText(ratio)
        self._metric_labels["ipc_kb_s"].setText(f"{ipc_kb_s:.2f}")
        self._metric_labels["backend_cpu"].setText("--" if backend_cpu is None else f"{float(backend_cpu):.1f}")
        self._metric_labels["backend_mem"].setText("--" if backend_mem is None else f"{float(backend_mem):.1f}")
        self._metric_labels["ui_cpu"].setText("--" if ui_cpu is None else f"{ui_cpu:.1f}")
        self._metric_labels["ui_mem"].setText("--" if ui_mem is None else f"{ui_mem:.1f}")

        t_rel = uptime
        self._history_t.append(t_rel)
        self._history_lag.append(lag)
        self._history_sample_age.append(sample_age)
        self._history_transport_idle.append(transport_idle)
        self._history_queue.append(queue_percent)
        self._history_drop_rate.append(drop_rate)
        self._history_backend_cpu.append(float(backend_cpu) if backend_cpu is not None else 0.0)
        self._history_ui_cpu.append(float(ui_cpu) if ui_cpu is not None else 0.0)
        self._history_backend_mem.append(float(backend_mem) if backend_mem is not None else 0.0)
        self._history_ui_mem.append(float(ui_mem) if ui_mem is not None else 0.0)
        self._update_plots()
        self._update_device_panel(metrics)

        warn_reasons: list[str] = []
        crit_reasons: list[str] = []

        stale_warn_s = self._thresholds["stale_warn_s"]
        lag_warn_s = self._thresholds["lag_warn_s"]
        lag_critical_s = self._thresholds["lag_critical_s"]
        queue_warn_percent = self._thresholds["queue_warn_percent"]
        dropped_warn = self._thresholds["dropped_warn"]

        if age >= stale_warn_s:
            crit_reasons.append(f"metrics stale ({age:.1f}s)")
        if sample_age >= lag_critical_s:
            crit_reasons.append(f"sample age {sample_age:.2f}s")
        elif sample_age >= lag_warn_s:
            warn_reasons.append(f"sample age {sample_age:.2f}s")
        if transport_idle >= lag_critical_s:
            crit_reasons.append(f"transport idle {transport_idle:.2f}s")
        elif transport_idle >= lag_warn_s:
            warn_reasons.append(f"transport idle {transport_idle:.2f}s")
        if queue_percent >= 100.0:
            crit_reasons.append(f"queue full ({queue_size}/{queue_max})")
        elif queue_percent >= queue_warn_percent:
            warn_reasons.append(f"queue {queue_percent:.0f}%")
        if dropped >= max(0, dropped_warn):
            # dropped_warn=0 means any run starts in warn immediately; keep it useful by requiring >0 in that case.
            if dropped_warn == 0 and dropped > 0:
                warn_reasons.append(f"dropped {dropped}")
            elif dropped_warn > 0 and dropped >= dropped_warn:
                warn_reasons.append(f"dropped {dropped}")

        lag_severity = "critical" if sample_age >= lag_critical_s else ("warn" if sample_age >= lag_warn_s else "ok")
        idle_severity = "critical" if transport_idle >= lag_critical_s else ("warn" if transport_idle >= lag_warn_s else "ok")
        self._set_metric_severity("lag_s", lag_severity)
        self._set_metric_severity("sample_age_s", lag_severity)
        self._set_metric_severity("transport_idle_s", idle_severity)
        self._set_metric_severity("queue", "critical" if queue_percent >= 100.0 else ("warn" if queue_percent >= queue_warn_percent else "ok"))
        if dropped_warn == 0:
            dropped_sev = "warn" if dropped > 0 else "ok"
        else:
            dropped_sev = "warn" if dropped >= dropped_warn else "ok"
        self._set_metric_severity("dropped", dropped_sev)

        if crit_reasons:
            self._status_value.setText("CRITICAL")
            self._status_value.setStyleSheet("font-weight: 700; color: #ef476f;")
            self._status_reason.setText("; ".join(crit_reasons[:3]))
            self._status_reason.setStyleSheet("font-size: 10px; color: #ef476f;")
        elif warn_reasons:
            self._status_value.setText("WARN")
            self._status_value.setStyleSheet("font-weight: 700; color: #ffd166;")
            self._status_reason.setText("; ".join(warn_reasons[:3]))
            self._status_reason.setStyleSheet("font-size: 10px; color: #ffd166;")
        else:
            self._status_value.setText("OK")
            self._status_value.setStyleSheet("font-weight: 700; color: #06d6a0;")
            self._status_reason.setText("Within configured thresholds")
            self._status_reason.setStyleSheet("font-size: 10px; color: #9aa0a6;")

    def _update_device_panel(self, metrics: dict[str, Any]) -> None:
        if self._device_table is None:
            return
        summary = metrics.get("device_health_summary")
        if not isinstance(summary, dict):
            summary = {}
        total = int(summary.get("devices_total", metrics.get("devices_total", 0)) or 0)
        healthy = int(summary.get("devices_healthy", metrics.get("devices_healthy", 0)) or 0)
        degraded = int(summary.get("devices_degraded", metrics.get("devices_degraded", 0)) or 0)
        restarting = int(summary.get("devices_restarting", metrics.get("devices_restarting", 0)) or 0)
        unavailable = int(summary.get("devices_unavailable", metrics.get("devices_unavailable", 0)) or 0)
        self._device_summary_label.setText(
            f"Devices H/D/R/U: {healthy}/{degraded}/{restarting}/{unavailable} (total={total})"
        )

        rows = metrics.get("device_health_rows")
        if not isinstance(rows, list):
            rows = []
        self._device_table.setRowCount(len(rows))

        for idx, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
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
                if col == 1:
                    lowered = state.lower()
                    if lowered == "healthy":
                        item.setForeground(QtGui.QColor("#06d6a0"))
                    elif lowered in {"degraded", "restarting"}:
                        item.setForeground(QtGui.QColor("#ffd166"))
                    elif lowered == "unavailable":
                        item.setForeground(QtGui.QColor("#ef476f"))
                self._device_table.setItem(idx, col, item)

        self._device_table.resizeColumnsToContents()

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


class UiApp(QtWidgets.QApplication):
    def __init__(self, argv: Iterable[str] | None = None) -> None:
        super().__init__(list(argv or []))
        self.setApplicationName("LabDAQ")
        self.setQuitOnLastWindowClosed(True)
