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
    def __init__(self, plots: Iterable[PlotDescriptor], refresh_ms: int, stop_event: Any | None = None) -> None:
        super().__init__()
        self.setWindowTitle("LabDAQ Live Plots")
        self._plots_config = list(plots)
        self._refresh_ms = refresh_ms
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
            y_val = mouse_point.y()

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
                    timestamps, values = data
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

                    timestamps, values = data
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
            timestamps, values = data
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
        payload = self._drain_queue()

        # If paused, we still drain the queue to prevent overflow, but we don't update the plots
        if self._pause_action.isChecked():
            return

        if payload is None:
            payload = self._latest_payload
        if payload is None:
            return

        # Check if this is an incremental or full update
        update_type = payload.get("_update_type", "full")

        if update_type == "full":
            # Full snapshot - replace all data
            self._latest_payload = payload
        else:
            # Incremental update - append to existing data
            if self._latest_payload is None:
                # No previous data, treat as full
                self._latest_payload = payload
            else:
                # Merge new data with existing
                for signal_id, data in payload.items():
                    if signal_id == "_update_type":
                        continue
                    if isinstance(data, dict) and data.get("append"):
                        # Incremental append
                        existing = self._latest_payload.get(signal_id)
                        if existing:
                            # Append new timestamps and values
                            if isinstance(existing, dict):
                                existing["timestamps"].extend(data["timestamps"])
                                existing["values"].extend(data["values"])
                                existing["version"] = data["version"]
                            else:
                                # Legacy tuple format
                                old_ts, old_vals = existing
                                old_ts.extend(data["timestamps"])
                                old_vals.extend(data["values"])
                                self._latest_payload[signal_id] = (old_ts, old_vals)
                        else:
                            # First data for this signal
                            self._latest_payload[signal_id] = data
                    else:
                        # Full replacement for this signal
                        self._latest_payload[signal_id] = data

        # Now update curves from the accumulated payload
        for signal_id, curves in self._curves.items():
            data = self._latest_payload.get(signal_id)
            if not data:
                continue

            # Handle both dict (new) and tuple (legacy) formats
            if isinstance(data, dict):
                timestamps = data.get("timestamps", [])
                values = data.get("values", [])
            else:
                timestamps, values = data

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
                max_render_points = 2000  # Match display_points config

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
