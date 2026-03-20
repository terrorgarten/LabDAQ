from __future__ import annotations

import pyqtgraph as pg

PLOT_THEME = {
    "window_bg": "#101722",
    "surface_bg": "#182131",
    "plot_bg": "#0D141F",
    "card_bg": "#131C2A",
    "card_header_bg": "#1A2536",
    "text": "#E6EDF7",
    "muted_text": "#93A1B6",
    "axis": "#5A6982",
    "grid": "#2B3B55",
    "ok": "#06D6A0",
    "warn": "#FFD166",
    "critical": "#EF476F",
    "toolbar_text": "#E6EDF7",
    "border": "#2B3950",
    "accent": "#66D9EF",
    "accent_soft": "#244D64",
    "value_label_bg": "rgba(10, 16, 26, 228)",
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
    widget.showGrid(x=True, y=True, alpha=0.22)
    plot_item = widget.getPlotItem()
    if title:
        plot_item.setTitle(title, color=PLOT_THEME["text"], size="10pt")
        if hasattr(plot_item, "titleLabel"):
            plot_item.titleLabel.show()
    else:
        plot_item.setTitle("")
        if hasattr(plot_item, "titleLabel"):
            plot_item.titleLabel.hide()
    plot_item.setLabel("left", y_label, color=PLOT_THEME["muted_text"])
    plot_item.setLabel("bottom", x_label, color=PLOT_THEME["muted_text"])
    view_box = plot_item.getViewBox()
    view_box.setDefaultPadding(0.03)
    if hasattr(view_box, "setBorder"):
        view_box.setBorder(pg.mkPen(PLOT_THEME["border"], width=1))

    left_axis = plot_item.getAxis("left")
    bottom_axis = plot_item.getAxis("bottom")
    left_axis.setPen(pg.mkPen(PLOT_THEME["axis"], width=1))
    bottom_axis.setPen(pg.mkPen(PLOT_THEME["axis"], width=1))
    left_axis.setTextPen(pg.mkPen(PLOT_THEME["muted_text"]))
    bottom_axis.setTextPen(pg.mkPen(PLOT_THEME["muted_text"]))
    left_axis.setStyle(tickTextOffset=8, autoExpandTextSpace=True)
    bottom_axis.setStyle(tickTextOffset=8, autoExpandTextSpace=True)
