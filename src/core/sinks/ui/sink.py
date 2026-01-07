from __future__ import annotations

import logging
import multiprocessing as mp
import queue
import signal
import threading
import time
from typing import Any, Iterable, Optional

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
from src.core.sinks.ui.aggregator import DataAggregator, create_decimator
from src.core.sinks.ui.view import LivePlotWindow, PlotDescriptor, CurveDescriptor, ConstantLine, UiApp

logger = logging.getLogger(__name__)


def _ui_process_entry(
    plots: list[PlotDescriptor],
    refresh_ms: int,
    snapshot_queue: mp.Queue[Any],
    control_queue: mp.Queue[str],
    status_queue: mp.Queue[str],
    ready: MpEvent,
    stop_flag: MpEvent,
    window_title: str = "LabDAQ Live Plot",
) -> None:
    try:
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        except (ValueError, AttributeError):  # pragma: no cover - platform specific
            pass
        app = UiApp([])
        window = LivePlotWindow(plots, refresh_ms, stop_flag)
        window.setWindowTitle(window_title)
        window.bind_snapshot_queue(snapshot_queue)
        window.show()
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
        decimator = create_decimator(config.decimation)
        self._aggregator = DataAggregator(
            signal_ids=self._signal_ids,
            window_seconds=config.window_seconds,
            max_points=config.max_points,
            decimator=decimator,
        )
        self._ready_event = mp.Event()
        self._stop_event = mp.Event()
        self._snapshot_queue: Optional[mp.Queue[Any]] = None
        self._control_queue: Optional[mp.Queue[str]] = None
        self._status_queue: Optional[mp.Queue[str]] = None
        self._ui_service: SubprocessService | None = None
        self._backpressure_logger = logging.getLogger(f"{__name__}.queue")
        self._publisher_thread: Optional[threading.Thread] = None
        self._publisher_stop = threading.Event()
        self._last_payload: dict[str, tuple[list[float], list[float]]] | None = None
        self._monitor_thread: Optional[threading.Thread] = None
        self._monitor_stop = threading.Event()

    def attach(self, bus: AbstractBus) -> None:
        self._bus = bus
        # Initialize queues here to ensure they are fresh on every attach
        self._snapshot_queue = mp.Queue(maxsize=self._config.queue_size)
        self._control_queue = mp.Queue(maxsize=8)
        
        self._subscription = bus.subscribe(self._config.topic_prefix, self._handle_batch)
        logger.info("PyQtGraph sink subscribed to %s", self._config.topic_prefix)
        self._start_ui()
        self._start_publisher()

    def detach(self) -> None:
        if self._subscription:
            self._subscription.unsubscribe()
            self._subscription = None
        self._publisher_stop.set()
        if self._publisher_thread and self._publisher_thread.is_alive():
            self._publisher_thread.join(timeout=1.0)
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
        
        if self._status_queue:
            try:
                self._status_queue.cancel_join_thread()
                self._status_queue.close()
            except Exception:
                pass
            self._status_queue = None
            
        self._ui_service = None
        self._bus = None

    def _handle_batch(self, topic: str, batch: SampleBatch) -> None:
        self._aggregator.ingest(batch)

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
                self._control_queue,
                self._status_queue,
                self._ready_event,
                self._stop_event,
                self._window_title,
            ),
        )
        self._ui_service.start()
        if not self._ready_event.wait(timeout=5.0):
            raise RuntimeError(f"UI process for group '{self._group_id}' failed to initialize")
        self._start_monitor()

    def _start_publisher(self) -> None:
        if self._publisher_thread and self._publisher_thread.is_alive():
            return

        def publish_loop() -> None:
            interval = 1.0 / max(1.0, self._config.refresh_hz)
            next_emit = time.time()
            last_versions: dict[str, int] = {}
            drop_count = 0
            last_drop_log = 0.0

            while not self._publisher_stop.is_set():
                now = time.time()
                if now < next_emit:
                    time.sleep(min(0.01, next_emit - now))
                    continue

                snapshot = self._aggregator.snapshot()
                if not snapshot:
                    next_emit = now + interval
                    continue

                # Only send if data has changed (check versions)
                has_new_data = False
                for sid, snap in snapshot.items():
                    if sid not in last_versions or last_versions[sid] != snap.version:
                        has_new_data = True
                        last_versions[sid] = snap.version

                if not has_new_data:
                    next_emit = now + interval
                    continue

                # Build payload - convert numpy arrays to lists for IPC
                payload: dict[str, tuple[list[float], list[Any]]] = {}
                for sid, snap in snapshot.items():
                    timestamps_list = snap.timestamps.tolist()
                    # Handle both 1D and 2D arrays
                    if snap.values.ndim == 2:
                        values_list = snap.values.tolist()
                    else:
                        values_list = snap.values.tolist()
                    payload[sid] = (timestamps_list, values_list)

                try:
                    self._snapshot_queue.put_nowait(payload)
                    drop_count = 0
                except queue.Full:
                    # CRITICAL FIX: UI is behind real-time!
                    # Flush old frames from queue to stay current
                    discarded = 0
                    while not self._snapshot_queue.empty():
                        try:
                            self._snapshot_queue.get_nowait()
                            discarded += 1
                        except queue.Empty:
                            break
                    
                    # Now put the latest data
                    try:
                        self._snapshot_queue.put_nowait(payload)
                        if now - last_drop_log > 2.0:
                            self._backpressure_logger.warning(
                                "UI behind real-time, flushed %d old frames to catch up", discarded
                            )
                            last_drop_log = now
                    except queue.Full:
                        # Still full after flush? Log and skip
                        drop_count += 1
                        if now - last_drop_log > 2.0:
                            self._backpressure_logger.warning(
                                "UI queue still full after flush; dropped %d frames", drop_count
                            )
                            drop_count = 0
                            last_drop_log = now
                except (EOFError, OSError, ValueError):
                    break

                next_emit = now + interval

        self._publisher_stop.clear()
        self._publisher_thread = threading.Thread(target=publish_loop, name="ui-publisher", daemon=True)
        self._publisher_thread.start()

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
