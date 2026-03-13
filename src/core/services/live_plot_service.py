from __future__ import annotations

import logging
from pathlib import Path

from src.core.config.models import PlotGroupConfig, SystemConfig, SystemConfigFile, UiConfig
from src.core.sinks.ui.debug_window import DebugMonitorWindow
from src.core.sinks.ui.view import ConstantLine, CurveDescriptor, LivePlotWindow, PlotDescriptor, UiApp
from src.core.sinks.ui.zmq_subscriber import ZmqLiveDataSubscriber

logger = logging.getLogger(__name__)


def build_live_plot_runtime(
    config: SystemConfig,
    *,
    group_id: str | None = None,
) -> tuple[UiConfig, list[str], str]:
    ui_cfg = config.ui.model_copy(deep=True)
    if not ui_cfg.enabled:
        raise ValueError("ui.enabled must be true to launch a live plot service")
    if not config.stream.enabled:
        raise ValueError("stream.enabled must be true to launch a live plot service")
    if not str(config.stream.endpoint or "").strip():
        raise ValueError("stream.endpoint must be set for live plot service")
    if not ui_cfg.endpoint:
        ui_cfg.endpoint = config.stream.endpoint
    if not ui_cfg.debug_metrics_directory:
        ui_cfg.debug_metrics_directory = config.csv_sink.directory

    all_signal_ids = [sig.id for sig in config.signals]
    for plugin_cfg in config.plugins.global_plugins:
        all_signal_ids.extend([output.id for output in plugin_cfg.outputs])
    known_signal_ids = set(all_signal_ids)

    if group_id:
        group = _get_plot_group(config.ui.groups, group_id)
        if not group.enabled:
            raise ValueError(f"Plot group '{group_id}' is disabled")
        _apply_group_overrides(ui_cfg, group)
        ui_cfg.plots = list(group.plots)
        signal_ids = _collect_signal_ids(ui_cfg.plots, known_signal_ids)
        if not signal_ids:
            raise ValueError(f"Plot group '{group_id}' has no valid signals")
        return ui_cfg, signal_ids, group.name

    if ui_cfg.groups:
        raise ValueError("group_id is required when ui.groups are configured")
    return ui_cfg, all_signal_ids, "LabDAQ Live Plot"


def run_live_plot_service(config_path: Path, *, group_id: str | None = None) -> None:
    system_config = SystemConfigFile.load(config_path)
    ui_cfg, signal_ids, window_title = build_live_plot_runtime(system_config, group_id=group_id)
    signal_topics = tuple(
        f"{ui_cfg.topic_prefix}{signal_id}" for signal_id in dict.fromkeys(signal_ids)
    )

    app = UiApp([])
    window = LivePlotWindow(
        _build_plot_descriptors(ui_cfg, signal_ids),
        max(1, int(1000.0 / max(1.0, ui_cfg.refresh_hz))),
        stop_event=None,
        display_points=ui_cfg.display_points,
        window_seconds=ui_cfg.window_seconds,
        max_points=ui_cfg.max_points,
        decimation=ui_cfg.decimation,
        ingest_nth=ui_cfg.ingest_nth,
        snapshot_directory=ui_cfg.debug_metrics_directory,
    )
    window.setWindowTitle(window_title)

    subscriber = ZmqLiveDataSubscriber(
        endpoint=str(ui_cfg.endpoint),
        topics=signal_topics if signal_topics else (ui_cfg.topic_prefix,),
        queue_size=ui_cfg.queue_size,
        debug_monitor=ui_cfg.debug_monitor,
        debug_monitor_refresh_hz=ui_cfg.debug_monitor_refresh_hz,
        debug_metrics_csv=ui_cfg.debug_metrics_csv,
        debug_metrics_directory=ui_cfg.debug_metrics_directory,
        debug_metrics_filename=ui_cfg.debug_metrics_filename,
        group_id=group_id or "default",
    )
    subscriber.start()
    window.bind_snapshot_queue(subscriber.snapshot_queue)
    window.show()

    debug_window: DebugMonitorWindow | None = None
    if ui_cfg.debug_monitor:
        debug_window = DebugMonitorWindow(
            stop_event=None,
            refresh_ms=max(100, int(1000.0 / max(0.1, ui_cfg.debug_monitor_refresh_hz))),
            title=f"{window_title} - Debug Monitor",
            thresholds={
                "lag_warn_s": float(ui_cfg.debug_lag_warn_s),
                "lag_critical_s": float(ui_cfg.debug_lag_critical_s),
                "queue_warn_percent": float(ui_cfg.debug_queue_warn_percent),
                "dropped_warn": int(ui_cfg.debug_dropped_warn),
                "stale_warn_s": float(ui_cfg.debug_stale_warn_s),
            },
        )
        debug_window.bind_metrics_queue(subscriber.metrics_queue)
        debug_window.show()

    app.aboutToQuit.connect(subscriber.stop)
    app.exec_()


def _get_plot_group(groups: list[PlotGroupConfig], group_id: str) -> PlotGroupConfig:
    for group in groups:
        if group.id == group_id:
            return group
    raise ValueError(f"Unknown plot group '{group_id}'")


def _collect_signal_ids(plots: list, known_signal_ids: set[str]) -> list[str]:
    ordered: list[str] = []
    for plot in plots:
        for curve in plot.curves:
            if curve.signal_id in known_signal_ids and curve.signal_id not in ordered:
                ordered.append(curve.signal_id)
    return ordered


def _apply_group_overrides(ui_cfg: UiConfig, group: PlotGroupConfig) -> None:
    if group.refresh_hz is not None:
        ui_cfg.refresh_hz = group.refresh_hz
    if group.window_seconds is not None:
        ui_cfg.window_seconds = group.window_seconds
    if group.max_points is not None:
        ui_cfg.max_points = group.max_points
    if group.queue_size is not None:
        ui_cfg.queue_size = group.queue_size
    if group.display_points is not None:
        ui_cfg.display_points = group.display_points
    if group.ingest_nth is not None:
        ui_cfg.ingest_nth = group.ingest_nth
    if group.debug_monitor is not None:
        ui_cfg.debug_monitor = group.debug_monitor
    if group.debug_monitor_refresh_hz is not None:
        ui_cfg.debug_monitor_refresh_hz = group.debug_monitor_refresh_hz
    if group.debug_lag_warn_s is not None:
        ui_cfg.debug_lag_warn_s = group.debug_lag_warn_s
    if group.debug_lag_critical_s is not None:
        ui_cfg.debug_lag_critical_s = group.debug_lag_critical_s
    if group.debug_queue_warn_percent is not None:
        ui_cfg.debug_queue_warn_percent = group.debug_queue_warn_percent
    if group.debug_dropped_warn is not None:
        ui_cfg.debug_dropped_warn = group.debug_dropped_warn
    if group.debug_stale_warn_s is not None:
        ui_cfg.debug_stale_warn_s = group.debug_stale_warn_s
    if group.debug_metrics_csv is not None:
        ui_cfg.debug_metrics_csv = group.debug_metrics_csv
    if group.debug_metrics_filename is not None:
        ui_cfg.debug_metrics_filename = group.debug_metrics_filename
    if group.debug_metrics_directory is not None:
        ui_cfg.debug_metrics_directory = group.debug_metrics_directory


def _build_plot_descriptors(ui_cfg: UiConfig, signal_ids: list[str]) -> list[PlotDescriptor]:
    if ui_cfg.plots:
        descriptors: list[PlotDescriptor] = []
        for idx, plot_cfg in enumerate(ui_cfg.plots):
            constant_lines = None
            if getattr(plot_cfg, "constant_lines", None):
                constant_lines = [
                    ConstantLine(
                        value=const_line.value,
                        label=const_line.label,
                        color=const_line.color,
                        style=const_line.style,
                    )
                    for const_line in plot_cfg.constant_lines
                ]
            descriptors.append(
                PlotDescriptor(
                    id=f"plot_{idx}",
                    title=plot_cfg.title,
                    curves=[
                        CurveDescriptor(signal_id=curve.signal_id, label=curve.label, color=curve.color)
                        for curve in plot_cfg.curves
                    ],
                    y_min=plot_cfg.y_min,
                    y_max=plot_cfg.y_max,
                    x_axis_label=plot_cfg.x_axis_label,
                    y_axis_label=plot_cfg.y_axis_label,
                    constant_lines=constant_lines,
                )
            )
        return descriptors
    return [
        PlotDescriptor(
            id=f"plot_{signal_id}",
            title=signal_id,
            curves=[CurveDescriptor(signal_id=signal_id, label=signal_id)],
        )
        for signal_id in signal_ids
    ]
