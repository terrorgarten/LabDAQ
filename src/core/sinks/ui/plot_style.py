from __future__ import annotations

import pyqtgraph as pg

PLOT_THEME = {
    "window_bg": "#1E1E1E",
    "surface_bg": "#252526",
    "plot_bg": "#1E1E1E",
    "text": "#CCCCCC",
    "muted_text": "#9D9D9D",
    "axis": "#6E6E6E",
    "grid": "#3E3E42",
    "ok": "#06D6A0",
    "warn": "#FFD166",
    "critical": "#EF476F",
    "toolbar_text": "#CCCCCC",
    "border": "#3E3E42",
}

LIVE_CURVE_PALETTE = [
    "#59C3C3",
    "#FFD166",
    "#7CC7FF",
    "#EF476F",
    "#06D6A0",
    "#F29E4C",
    "#B392F0",
    "#90BE6D",
]

DEBUG_SERIES_COLORS = {
    "lag": "#F4C76A",
    "sample_age": "#FFDFA0",
    "transport_idle": "#F29E4C",
    "queue": "#63B3FF",
    "drop_rate": "#FF7B8A",
    "backend_cpu": "#3ED598",
    "ui_cpu": "#56D1A7",
    "backend_mem": "#A78BFA",
    "ui_mem": "#C4B5FD",
}


def configure_pyqtgraph_defaults() -> None:
    pg.setConfigOptions(
        antialias=False,
        useOpenGL=False,
        background=PLOT_THEME["plot_bg"],
        foreground=PLOT_THEME["text"],
        enableExperimental=False,
    )


def style_plot_widget(
    widget: pg.PlotWidget,
    *,
    title: str,
    x_label: str,
    y_label: str,
    min_height: int = 120,
) -> None:
    widget.setBackground(PLOT_THEME["plot_bg"])
    widget.setMinimumHeight(min_height)
    widget.showGrid(x=True, y=True, alpha=0.28)
    plot_item = widget.getPlotItem()
    plot_item.setTitle(title, color=PLOT_THEME["text"], size="11pt")
    plot_item.setLabel("left", y_label, color=PLOT_THEME["muted_text"])
    plot_item.setLabel("bottom", x_label, color=PLOT_THEME["muted_text"])

    left_axis = plot_item.getAxis("left")
    bottom_axis = plot_item.getAxis("bottom")
    left_axis.setPen(pg.mkPen(PLOT_THEME["axis"], width=1))
    bottom_axis.setPen(pg.mkPen(PLOT_THEME["axis"], width=1))
    left_axis.setTextPen(pg.mkPen(PLOT_THEME["muted_text"]))
    bottom_axis.setTextPen(pg.mkPen(PLOT_THEME["muted_text"]))
    left_axis.setStyle(tickTextOffset=8, autoExpandTextSpace=True)
    bottom_axis.setStyle(tickTextOffset=8, autoExpandTextSpace=True)
