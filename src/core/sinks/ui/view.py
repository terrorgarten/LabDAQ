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


class LivePlotWindow(QtWidgets.QMainWindow):
    def __init__(self, plots: Iterable[PlotDescriptor], refresh_ms: int, stop_event: Any | None = None) -> None:
        super().__init__()
        self.setWindowTitle("LabDAQ Live Plots")
        self._plots_config = list(plots)
        self._refresh_ms = refresh_ms
        self._curves: Dict[str, pg.PlotDataItem] = {}
        self._data_queue: Any = None
        self._stop_event = stop_event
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
        cols = max(1, int(len(self._plots_config) ** 0.5))
        row = col = 0
        for plot in self._plots_config:
            widget = pg.PlotWidget(title=plot.label or plot.signal_id)
            widget.showGrid(x=True, y=True, alpha=0.3)
            if plot.y_min is not None or plot.y_max is not None:
                widget.setYRange(plot.y_min if plot.y_min is not None else -1,
                                 plot.y_max if plot.y_max is not None else 1)
            curve = widget.plot(pen=plot.color or pg.mkPen(pg.mkColor("#00d1b2")))
            grid.addWidget(widget, row, col)
            col += 1
            if col >= cols:
                col = 0
                row += 1
            self._curves[plot.signal_id] = curve
        central.setLayout(grid)
        self.setCentralWidget(central)

    def _on_tick(self) -> None:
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
            curve.setData(ts_array, val_array)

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
