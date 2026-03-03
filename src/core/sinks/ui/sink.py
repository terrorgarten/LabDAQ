from __future__ import annotations

import csv
import logging
import multiprocessing as mp
import os
import queue
import signal
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

try:
    # multiprocessing.Event is a factory; the concrete type lives in multiprocessing.synchronize
    from multiprocessing.synchronize import Event as MpEvent
except Exception:  # pragma: no cover - platform specific
    MpEvent = Any  # type: ignore[assignment]

from src.core.bus.base import AbstractBus, Subscription
from src.core.config.models import UiConfig
from src.core.models import SampleBatch
from src.core.process.service import SubprocessService
from src.core.sinks.base import BaseSink
from src.core.sinks.ui.view import (
    ConstantLine,
    CurveDescriptor,
    DebugMonitorWindow,
    LivePlotWindow,
    PlotDescriptor,
    UiApp,
)

logger = logging.getLogger(__name__)

try:
    import psutil
except Exception:  # pragma: no cover - optional dependency
    psutil = None  # type: ignore[assignment]


def _build_ui_payload(
    snapshot: dict[str, Any],
    last_versions: dict[str, int],
    last_sent_timestamps: dict[str, float] | None,
    full_every: int,
    full_counter: int,
) -> tuple[dict[str, Any] | None, int, str | None, float, int]:
    """Legacy helper retained for unit tests and optional tooling."""
    if last_sent_timestamps is None:
        last_sent_timestamps = {}

    changed_ids = [sid for sid, snap in snapshot.items() if last_versions.get(sid) != snap.version]
    if not changed_ids:
        return None, full_counter, None, 0.0, 0

    force_full = full_counter >= full_every or not last_versions
    update_type = "full" if force_full else "incremental"
    payload_signal_ids = snapshot.keys() if force_full else changed_ids
    next_full_counter = 0 if force_full else (full_counter + 1)

    payload: dict[str, Any] = {"_update_type": update_type}
    payload_size_estimate = 0
    latest_ts = 0.0
    for sid in payload_signal_ids:
        snap = snapshot[sid]
        timestamps = snap.timestamps
        values = snap.values
        if timestamps.size == 0:
            continue
        append = False
        send_timestamps = timestamps
        send_values = values
        if not force_full:
            prev_ts = last_sent_timestamps.get(sid)
            if prev_ts is not None and float(timestamps[-1]) >= float(prev_ts):
                idx = int(timestamps.searchsorted(prev_ts, side="right"))
                if idx >= timestamps.size:
                    continue
                send_timestamps = timestamps[idx:]
                send_values = values[idx:] if values.ndim == 1 else values[idx:, :]
                append = True
        payload[sid] = {
            "timestamps": send_timestamps,
            "values": send_values,
            "version": snap.version,
            "append": append,
        }
        payload_size_estimate += int(send_timestamps.size) * 16
        latest_ts = max(latest_ts, float(timestamps[-1]))
        last_sent_timestamps[sid] = float(timestamps[-1])

    if len(payload) == 1:
        return None, full_counter, None, 0.0, 0
    for sid, snap in snapshot.items():
        last_versions[sid] = snap.version
    return payload, next_full_counter, update_type, latest_ts, payload_size_estimate


def _ui_process_entry(
    plots: list[PlotDescriptor],
    refresh_ms: int,
    snapshot_queue: mp.Queue[Any],
    metrics_queue: mp.Queue[Any] | None,
    control_queue: mp.Queue[str],
    status_queue: mp.Queue[str],
    ready: MpEvent,
    stop_flag: MpEvent,
    window_title: str = "LabDAQ Live Plot",
    display_points: int | None = None,
    window_seconds: float = 60.0,
    max_points: int = 10000,
    decimation: str = "minmax",
    ingest_nth: int = 1,
    debug_monitor: bool = False,
    debug_monitor_refresh_ms: int = 500,
    debug_thresholds: dict[str, float | int] | None = None,
) -> None:
    try:
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        except (ValueError, AttributeError):  # pragma: no cover - platform specific
            pass
        app = UiApp([])
        window = LivePlotWindow(
            plots,
            refresh_ms,
            stop_flag,
            display_points=display_points,
            window_seconds=window_seconds,
            max_points=max_points,
            decimation=decimation,
            ingest_nth=ingest_nth,
        )
        window.setWindowTitle(window_title)
        window.bind_snapshot_queue(snapshot_queue)
        window.show()

        debug_window: DebugMonitorWindow | None = None
        if debug_monitor and metrics_queue is not None:
            debug_window = DebugMonitorWindow(
                stop_event=stop_flag,
                refresh_ms=max(100, int(debug_monitor_refresh_ms)),
                title=f"{window_title} - Debug Monitor",
                thresholds=debug_thresholds or {},
            )
            debug_window.bind_metrics_queue(metrics_queue)
            debug_window.show()

        ready.set()

        from PyQt5 import QtCore  # Local import confined to UI process

        def poll_control() -> None:
            while True:
                try:
                    command = control_queue.get_nowait()
                except queue.Empty:
                    break
                if command == "stop":
                    stop_flag.set()
                    app.quit()
                    return

        control_timer = QtCore.QTimer()
        control_timer.setInterval(200)
        control_timer.timeout.connect(poll_control)
        control_timer.start()
        app.exec_()
    except Exception as exc:  # pragma: no cover - UI only
        logger.exception("UI process failed: %s", exc)
        ready.set()
    finally:
        try:
            status_queue.put_nowait("closed")
        except Exception:  # pragma: no cover - best effort
            pass


class PyQtGraphSink(BaseSink):
    """Live plotting sink that stays decoupled from acquisition workers."""

    def __init__(
        self,
        config: UiConfig,
        signal_ids: Iterable[str],
        group_id: str = "default",
        window_title: str = "LabDAQ Live Plot"
    ) -> None:
        if not config.enabled:
            raise ValueError("UI sink initialized while disabled in config")
        self._config = config
        self._signal_ids = list(signal_ids)
        self._group_id = group_id
        self._window_title = window_title
        self._subscription: Optional[Subscription] = None
        self._bus: Optional[AbstractBus] = None
        self._ready_event = mp.Event()
        self._stop_event = mp.Event()
        self._snapshot_queue: Optional[mp.Queue[Any]] = None
        self._metrics_queue: Optional[mp.Queue[Any]] = None
        self._control_queue: Optional[mp.Queue[str]] = None
        self._status_queue: Optional[mp.Queue[str]] = None
        self._ui_service: SubprocessService | None = None
        self._backpressure_logger = logging.getLogger(f"{__name__}.queue")
        self._metrics_thread: Optional[threading.Thread] = None
        self._metrics_stop = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None
        self._monitor_stop = threading.Event()
        self._stats_lock = threading.Lock()
        self._transport_queue_size = max(256, int(self._config.queue_size) * 64)

        # Performance monitoring
        self._perf_monitor: Optional[Any] = None  # PerformanceMonitor instance
        self._stats_updates_sent = 0
        self._stats_updates_dropped = 0
        self._stats_incremental_updates = 0
        self._stats_full_updates = 0
        self._stats_bytes_sent = 0
        self._stats_last_data_timestamp = 0.0
        self._stats_last_batch_arrival_ts = 0.0
        self._started_at = time.time()
        self._proc = None
        self._device_health_provider: Callable[[], dict[str, dict[str, Any]]] | None = None
        if psutil is not None:
            try:
                self._proc = psutil.Process(os.getpid())
                # Prime cpu_percent for non-blocking delta-based reads.
                self._proc.cpu_percent(interval=None)
            except Exception:
                self._proc = None
        self._debug_metrics_fh: Any | None = None
        self._debug_metrics_writer: csv.DictWriter | None = None

    def attach(self, bus: AbstractBus) -> None:
        self._bus = bus
        # Raw batch transport needs deeper queue than mailbox snapshots.
        self._snapshot_queue = mp.Queue(maxsize=self._transport_queue_size)
        self._metrics_queue = mp.Queue(maxsize=2)
        self._control_queue = mp.Queue(maxsize=8)
        self._open_debug_metrics_csv()

        self._subscription = bus.subscribe(self._config.topic_prefix, self._handle_batch)
        logger.info("PyQtGraph sink subscribed to %s", self._config.topic_prefix)
        self._start_ui()
        self._start_metrics()

    def set_performance_monitor(self, monitor: Any) -> None:
        """Set the performance monitor for metrics collection."""
        self._perf_monitor = monitor

    def set_device_health_provider(
        self, provider: Callable[[], dict[str, dict[str, Any]]]
    ) -> None:
        self._device_health_provider = provider

    def detach(self) -> None:
        if self._subscription:
            self._subscription.unsubscribe()
            self._subscription = None
        self._metrics_stop.set()
        if self._metrics_thread and self._metrics_thread.is_alive():
            self._metrics_thread.join(timeout=1.0)
        self._stop_event.set()

        if self._control_queue:
            try:
                self._control_queue.put_nowait("stop")
            except (queue.Full, ValueError, BrokenPipeError, ConnectionResetError, EOFError, OSError):
                pass

        self._stop_monitor()
        if self._ui_service:
            self._ui_service.stop()

        # Prevent hanging on exit if queues are full
        if self._snapshot_queue:
            try:
                self._snapshot_queue.cancel_join_thread()
                self._snapshot_queue.close()
            except Exception:
                pass
            self._snapshot_queue = None

        if self._control_queue:
            try:
                self._control_queue.cancel_join_thread()
                self._control_queue.close()
            except Exception:
                pass
            self._control_queue = None

        if self._metrics_queue:
            try:
                self._metrics_queue.cancel_join_thread()
                self._metrics_queue.close()
            except Exception:
                pass
            self._metrics_queue = None

        if self._status_queue:
            try:
                self._status_queue.cancel_join_thread()
                self._status_queue.close()
            except Exception:
                pass
            self._status_queue = None

        if self._debug_metrics_fh:
            try:
                self._debug_metrics_fh.flush()
                self._debug_metrics_fh.close()
            except Exception:
                pass
            self._debug_metrics_fh = None
            self._debug_metrics_writer = None

        self._ui_service = None
        self._bus = None

    def _handle_batch(self, topic: str, batch: SampleBatch) -> None:
        if self._snapshot_queue is None:
            return
        values = batch.values
        latest_ts = float(batch.t0)
        if batch.dt is not None and batch.dt > 0:
            try:
                count = int(values.shape[0]) if hasattr(values, "shape") and len(values.shape) > 0 else int(values.size)
            except Exception:
                count = int(values.size)
            if count > 0:
                latest_ts = float(batch.t0) + (float(batch.dt) * float(max(0, count - 1)))

        payload = {
            "_kind": "sample_batch",
            "signal_id": batch.signal_id,
            "t0": float(batch.t0),
            "dt": float(batch.dt) if batch.dt is not None else None,
            "mode": batch.mode.value,
            "kind": batch.kind,
            "rtt_ms": float(batch.rtt_ms) if batch.rtt_ms is not None else None,
            "values": values,
        }

        dropped = False
        if self._snapshot_queue.full():
            try:
                self._snapshot_queue.get_nowait()
                dropped = True
            except queue.Empty:
                pass
        try:
            self._snapshot_queue.put_nowait(payload)
            with self._stats_lock:
                self._stats_updates_sent += 1
                self._stats_incremental_updates += 1
                self._stats_bytes_sent += int(values.size) * 8
                self._stats_last_data_timestamp = latest_ts
                self._stats_last_batch_arrival_ts = time.time()
                if dropped:
                    self._stats_updates_dropped += 1
        except queue.Full:
            with self._stats_lock:
                self._stats_updates_dropped += 1

    def _start_ui(self) -> None:
        plots = list(self._build_plots())
        self._ready_event.clear()
        self._stop_event.clear()
        self._status_queue = mp.Queue(maxsize=32)
        self._ui_service = SubprocessService(
            name=f"ui-sink-{self._group_id}",
            target=_ui_process_entry,
            args=(
                plots,
                self._refresh_interval_ms,
                self._snapshot_queue,
                self._metrics_queue,
                self._control_queue,
                self._status_queue,
                self._ready_event,
                self._stop_event,
                self._window_title,
                self._config.display_points,
                self._config.window_seconds,
                self._config.max_points,
                self._config.decimation,
                self._config.ingest_nth,
                self._config.debug_monitor,
                max(100, int(1000.0 / max(0.1, self._config.debug_monitor_refresh_hz))),
                {
                    "lag_warn_s": float(self._config.debug_lag_warn_s),
                    "lag_critical_s": float(self._config.debug_lag_critical_s),
                    "queue_warn_percent": float(self._config.debug_queue_warn_percent),
                    "dropped_warn": int(self._config.debug_dropped_warn),
                    "stale_warn_s": float(self._config.debug_stale_warn_s),
                },
            ),
        )
        self._ui_service.start()
        if not self._ready_event.wait(timeout=5.0):
            raise RuntimeError(f"UI process for group '{self._group_id}' failed to initialize")
        self._start_monitor()

    def _start_metrics(self) -> None:
        if self._metrics_thread and self._metrics_thread.is_alive():
            return

        def metrics_loop() -> None:
            metrics_interval = 1.0 / max(0.1, self._config.debug_monitor_refresh_hz)
            while not self._metrics_stop.is_set():
                now = time.time()
                queue_size = 0
                if self._snapshot_queue is not None and hasattr(self._snapshot_queue, "qsize"):
                    try:
                        queue_size = int(self._snapshot_queue.qsize())
                    except Exception:
                        queue_size = 0
                with self._stats_lock:
                    sent = int(self._stats_updates_sent)
                    dropped = int(self._stats_updates_dropped)
                    inc = int(self._stats_incremental_updates)
                    full = int(self._stats_full_updates)
                    bytes_sent = int(self._stats_bytes_sent)
                    last_ts = float(self._stats_last_data_timestamp)
                    last_batch_arrival_ts = float(self._stats_last_batch_arrival_ts)
                sample_age = now - last_ts if last_ts > 0 else 0.0
                transport_idle = now - last_batch_arrival_ts if last_batch_arrival_ts > 0 else 0.0
                proc_cpu = None
                proc_mem_mb = None
                if self._proc is not None:
                    try:
                        proc_cpu = float(self._proc.cpu_percent(interval=None))
                        proc_mem_mb = float(self._proc.memory_info().rss / (1024 * 1024))
                    except Exception:
                        proc_cpu = None
                        proc_mem_mb = None
                if self._perf_monitor:
                    try:
                        self._perf_monitor.update_ui_metrics(
                            queue_size=queue_size,
                            queue_max=self._transport_queue_size,
                            updates_sent=sent,
                            updates_dropped=dropped,
                            incremental_updates=inc,
                            full_updates=full,
                            bytes_sent=bytes_sent,
                            lag_seconds=sample_age,
                        )
                    except Exception:
                        pass
                device_health = {}
                if self._device_health_provider is not None:
                    try:
                        device_health = self._device_health_provider() or {}
                    except Exception:
                        device_health = {}
                device_rows = []
                counts = {
                    "devices_total": 0,
                    "devices_healthy": 0,
                    "devices_degraded": 0,
                    "devices_restarting": 0,
                    "devices_unavailable": 0,
                }
                for device_id, item in sorted(device_health.items()):
                    if not isinstance(item, dict):
                        continue
                    state = str(item.get("state", "")).strip().lower()
                    if state == "healthy":
                        counts["devices_healthy"] += 1
                    elif state == "degraded":
                        counts["devices_degraded"] += 1
                    elif state == "restarting":
                        counts["devices_restarting"] += 1
                    elif state == "unavailable":
                        counts["devices_unavailable"] += 1
                    counts["devices_total"] += 1
                    device_rows.append(
                        {
                            "device_id": device_id,
                            "state": state or "unknown",
                            "last_success_age_s": item.get("last_success_age_s"),
                            "consecutive_errors": item.get("consecutive_errors"),
                            "restart_attempt": item.get("restart_attempt"),
                            "last_error_kind": item.get("last_error_kind"),
                            "last_error_message": item.get("last_error_message"),
                        }
                    )
                payload = {
                    "timestamp": now,
                    "uptime_s": now - self._started_at,
                    "queue_size": int(queue_size),
                    "queue_max": int(self._transport_queue_size),
                    "updates_sent": sent,
                    "updates_dropped": dropped,
                    "incremental_updates": inc,
                    "full_updates": full,
                    "bytes_sent": bytes_sent,
                    "lag_s": float(sample_age),
                    "sample_age_s": float(sample_age),
                    "transport_idle_s": float(transport_idle),
                    "backend_cpu_percent": proc_cpu,
                    "backend_memory_mb": proc_mem_mb,
                    "device_health_summary": counts,
                    "device_health_rows": device_rows,
                    "devices_total": counts["devices_total"],
                    "devices_healthy": counts["devices_healthy"],
                    "devices_degraded": counts["devices_degraded"],
                    "devices_restarting": counts["devices_restarting"],
                    "devices_unavailable": counts["devices_unavailable"],
                }
                if self._config.debug_monitor and self._metrics_queue is not None:
                    try:
                        if self._metrics_queue.full():
                            try:
                                self._metrics_queue.get_nowait()
                            except queue.Empty:
                                pass
                        self._metrics_queue.put_nowait(payload)
                    except Exception:
                        pass
                self._write_debug_metrics_row(payload)
                self._metrics_stop.wait(timeout=metrics_interval)

        self._metrics_stop.clear()
        self._metrics_thread = threading.Thread(target=metrics_loop, daemon=True, name="ui-metrics")
        self._metrics_thread.start()
        logger.info("PyQtGraphSink metrics started for group '%s'", self._group_id)

    def _open_debug_metrics_csv(self) -> None:
        if not self._config.debug_metrics_csv:
            return
        try:
            directory = Path(self._config.debug_metrics_directory or "data")
            directory.mkdir(parents=True, exist_ok=True)
            filename = self._config.debug_metrics_filename
            if self._group_id != "default":
                stem, ext = os.path.splitext(filename)
                ext = ext or ".csv"
                filename = f"{stem}_{self._group_id}{ext}"
            path = directory / filename
            self._debug_metrics_fh = open(path, "a", newline="", encoding="utf-8")
            fieldnames = [
                "timestamp",
                "uptime_s",
                "queue_size",
                "queue_max",
                "updates_sent",
                "updates_dropped",
                "incremental_updates",
                "full_updates",
                "bytes_sent",
                "lag_s",
                "sample_age_s",
                "transport_idle_s",
                "backend_cpu_percent",
                "backend_memory_mb",
                "devices_total",
                "devices_healthy",
                "devices_degraded",
                "devices_restarting",
                "devices_unavailable",
            ]
            self._debug_metrics_writer = csv.DictWriter(self._debug_metrics_fh, fieldnames=fieldnames)
            if self._debug_metrics_fh.tell() == 0:
                self._debug_metrics_writer.writeheader()
            self._debug_metrics_fh.flush()
        except Exception as exc:
            logger.warning("Failed to initialize debug metrics CSV: %s", exc)
            self._debug_metrics_fh = None
            self._debug_metrics_writer = None

    def _write_debug_metrics_row(self, payload: dict[str, Any]) -> None:
        if not self._debug_metrics_writer or not self._debug_metrics_fh:
            return
        try:
            fieldnames = self._debug_metrics_writer.fieldnames or []
            row = {key: payload.get(key) for key in fieldnames}
            self._debug_metrics_writer.writerow(row)
            self._debug_metrics_fh.flush()
        except Exception:
            pass

    def _start_monitor(self) -> None:
        if not self._status_queue:
            return

        def watch() -> None:
            while not self._monitor_stop.is_set():
                try:
                    msg = self._status_queue.get(timeout=0.5)
                    if msg == "closed":
                        logger.info("UI process exited; continuing acquisition without plots")
                        self._monitor_stop.set()
                        break
                except queue.Empty:
                    continue
                except (EOFError, ValueError, OSError):
                    break

        self._monitor_stop.clear()
        self._monitor_thread = threading.Thread(target=watch, name="ui-monitor", daemon=True)
        self._monitor_thread.start()

    def _stop_monitor(self) -> None:
        self._monitor_stop.set()
        if self._monitor_thread and self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=1.0)
        self._monitor_thread = None

    def _build_plots(self) -> Iterable[PlotDescriptor]:
        if self._config.plots:
            for idx, plot_cfg in enumerate(self._config.plots):
                # Convert constant_lines from config to ConstantLine objects
                constant_lines = None
                if hasattr(plot_cfg, 'constant_lines') and plot_cfg.constant_lines:
                    constant_lines = [
                        ConstantLine(
                            value=cl.get('value') if isinstance(cl, dict) else getattr(cl, 'value', 0.0),
                            label=cl.get('label') if isinstance(cl, dict) else getattr(cl, 'label', None),
                            color=cl.get('color') if isinstance(cl, dict) else getattr(cl, 'color', None),
                            style=cl.get('style', 'solid') if isinstance(cl, dict) else getattr(cl, 'style', 'solid')
                        ) for cl in plot_cfg.constant_lines
                    ]

                yield PlotDescriptor(
                    id=f"plot_{idx}",
                    title=plot_cfg.title,
                    curves=[
                        CurveDescriptor(
                            signal_id=c.signal_id,
                            label=c.label,
                            color=c.color
                        ) for c in plot_cfg.curves
                    ],
                    y_min=plot_cfg.y_min,
                    y_max=plot_cfg.y_max,
                    x_axis_label=plot_cfg.x_axis_label,
                    y_axis_label=plot_cfg.y_axis_label,
                    constant_lines=constant_lines
                )
        else:
            # Default: one plot per signal
            for sid in self._signal_ids:
                yield PlotDescriptor(
                    id=f"plot_{sid}",
                    title=sid,
                    curves=[CurveDescriptor(signal_id=sid, label=sid)]
                )

    @property
    def _refresh_interval_ms(self) -> int:
        return max(1, int(1000.0 / max(1.0, self._config.refresh_hz)))
