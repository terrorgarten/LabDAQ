from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from src.core.config.models import PlotGroupConfig, SystemConfig, SystemConfigFile, UiConfig
from src.core.logging_config import clear_runtime_log_context, set_runtime_log_context
from src.core.services.common.contracts import ServiceIdentity, ServiceKind, ServiceState
from src.core.services.common.runtime import ManagedServiceRuntime, ServiceRunContext
from src.core.services.live_plot.debug_window import DebugMonitorWindow
from src.core.services.live_plot.subscriber import ZmqLiveDataSubscriber
from src.core.services.live_plot.view import (
    ConstantLine,
    CurveDescriptor,
    LivePlotWindow,
    PlotDescriptor,
    UiApp,
)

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


def run_live_plot_service(
    config_path: Path,
    *,
    group_id: str | None = None,
    stop_event: Any | None = None,
    run_context_fields: dict[str, Any] | None = None,
    watchdog_endpoint: str | None = None,
    observability_endpoint: str | None = None,
    heartbeat_interval_s: float = 1.0,
) -> None:
    if run_context_fields:
        set_runtime_log_context(**run_context_fields)
    runtime = ManagedServiceRuntime(
        identity=ServiceIdentity(
            kind=ServiceKind.LIVE_PLOT,
            instance_id="live-plot",
            display_name="Live Plot",
            group_id=group_id or "default",
        ),
        run_context=ServiceRunContext.from_log_fields(run_context_fields),
        watchdog_endpoint=watchdog_endpoint,
        observability_endpoint=observability_endpoint,
        heartbeat_interval_s=heartbeat_interval_s,
    )
    subscriber: ZmqLiveDataSubscriber | None = None
    heartbeat_thread_stop = threading.Event()
    heartbeat_thread: threading.Thread | None = None
    try:
        system_config = SystemConfigFile.load(config_path)
        ui_cfg, signal_ids, window_title = build_live_plot_runtime(system_config, group_id=group_id)
        signal_topics = tuple(
            f"{ui_cfg.topic_prefix}{signal_id}" for signal_id in dict.fromkeys(signal_ids)
        )

        runtime.publish_heartbeat(
            state=ServiceState.STARTING,
            ready=False,
            status={
                "config_path": str(config_path),
                "group_id": group_id or "default",
                "signal_ids": list(signal_ids),
            },
            metrics={},
        )

        from PyQt5 import QtCore

        app = UiApp([])
        window = LivePlotWindow(
            _build_plot_descriptors(ui_cfg, signal_ids),
            max(1, int(1000.0 / max(1.0, ui_cfg.refresh_hz))),
            stop_event=stop_event,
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
            service_observability_enabled=ui_cfg.debug_monitor,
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

        runtime.publish_heartbeat(
            state=ServiceState.RUNNING,
            ready=True,
            status={
                "config_path": str(config_path),
                "group_id": group_id or "default",
                "signal_ids": list(signal_ids),
            },
            metrics={
                "signal_topic_count": len(signal_topics),
                "debug_monitor": bool(ui_cfg.debug_monitor),
            },
        )

        def emit_running_heartbeat() -> None:
            queue_size = 0
            queue_max = 0
            try:
                queue_size = int(subscriber.snapshot_queue.qsize()) if subscriber is not None else 0
            except Exception:
                queue_size = 0
            try:
                queue_max = int(subscriber.snapshot_queue.maxsize) if subscriber is not None else 0
            except Exception:
                queue_max = 0
            runtime.publish_heartbeat(
                state=ServiceState.RUNNING,
                ready=True,
                status={
                    "config_path": str(config_path),
                    "group_id": group_id or "default",
                    "signal_ids": list(signal_ids),
                },
                metrics={
                    "signal_topic_count": len(signal_topics),
                    "debug_monitor": bool(ui_cfg.debug_monitor),
                    "queue_size": queue_size,
                    "queue_max": queue_max,
                },
            )
        heartbeat_thread_stop.clear()

        def heartbeat_worker() -> None:
            interval_s = max(0.2, float(heartbeat_interval_s))
            while not heartbeat_thread_stop.wait(interval_s):
                try:
                    emit_running_heartbeat()
                except Exception:
                    logger.debug("Failed emitting live plot heartbeat", exc_info=True)

        heartbeat_thread = threading.Thread(
            target=heartbeat_worker,
            daemon=True,
            name=f"live-plot-heartbeat-{group_id or 'default'}",
        )
        heartbeat_thread.start()

        if stop_event is not None:
            stop_timer = QtCore.QTimer()
            stop_timer.setInterval(200)

            def poll_stop_event() -> None:
                if stop_event.is_set():
                    app.quit()

            stop_timer.timeout.connect(poll_stop_event)
            stop_timer.start()

        app.aboutToQuit.connect(subscriber.stop)
        app.exec_()
    except Exception as exc:
        runtime.publish_event(
            event="service_failed",
            severity="error",
            payload={
                "config_path": str(config_path),
                "group_id": group_id or "default",
                "error": str(exc),
            },
        )
        raise
    finally:
        heartbeat_thread_stop.set()
        if heartbeat_thread is not None and heartbeat_thread.is_alive():
            heartbeat_thread.join(timeout=1.0)
        if subscriber is not None:
            try:
                subscriber.stop()
            except Exception:
                logger.debug("Failed stopping live plot subscriber", exc_info=True)
        runtime.publish_heartbeat(
            state=ServiceState.STOPPED,
            ready=False,
            status={"config_path": str(config_path), "group_id": group_id or "default"},
            metrics={},
        )
        runtime.close()
        clear_runtime_log_context()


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
