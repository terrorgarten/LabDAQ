from __future__ import annotations

import csv
import logging
import os
import queue
import threading
import time
from typing import Any, Iterable

from src.core.output_paths import resolve_output_root
from src.core.transport import StreamDataEnvelope, deserialize_stream_message

logger = logging.getLogger(__name__)

try:
    import psutil
except Exception:  # pragma: no cover - optional dependency
    psutil = None  # type: ignore[assignment]


UI_DEBUG_METRICS_FIELDNAMES = [
    "timestamp",
    "uptime_s",
    "queue_size",
    "queue_max",
    "queue_fill_pct",
    "pending_batches",
    "pending_batch_limit",
    "updates_sent",
    "updates_dropped",
    "pending_dropped_updates",
    "transport_dropped_updates",
    "incremental_updates",
    "full_updates",
    "bytes_sent",
    "lag_s",
    "sample_age_s",
    "source_age_s",
    "input_idle_s",
    "transport_idle_s",
    "backend_cpu_percent",
    "backend_memory_mb",
    "devices_total",
    "devices_healthy",
    "devices_degraded",
    "devices_restarting",
    "devices_unavailable",
]


class ZmqLiveDataSubscriber:
    def __init__(
        self,
        *,
        endpoint: str,
        topics: Iterable[str],
        queue_size: int,
        debug_monitor: bool = False,
        debug_monitor_refresh_hz: float = 2.0,
        debug_metrics_csv: bool = True,
        debug_metrics_directory: str | None = None,
        debug_metrics_filename: str = "ui_debug_metrics.csv",
        group_id: str = "default",
        zmq_module: Any | None = None,
    ) -> None:
        self.endpoint = str(endpoint).strip()
        self.topics = tuple(dict.fromkeys(str(topic).strip() for topic in topics if str(topic).strip()))
        self.snapshot_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=max(1, int(queue_size)))
        self.metrics_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=2)
        self._debug_monitor = bool(debug_monitor)
        self._metrics_interval_s = 1.0 / max(0.1, float(debug_monitor_refresh_hz))
        self._debug_metrics_csv_enabled = bool(debug_metrics_csv)
        self._debug_metrics_directory = debug_metrics_directory
        self._debug_metrics_filename = debug_metrics_filename
        self._group_id = group_id
        self._zmq_module = zmq_module
        self._receive_thread: threading.Thread | None = None
        self._metrics_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._context: Any | None = None
        self._socket: Any | None = None
        self._stats_lock = threading.Lock()
        self._started_at = time.time()
        self._stats_updates_sent = 0
        self._stats_updates_dropped = 0
        self._stats_bytes_sent = 0
        self._stats_last_data_timestamp = 0.0
        self._stats_last_input_arrival_ts = 0.0
        self._stats_last_transport_enqueue_ts = 0.0
        self._proc = None
        self._debug_metrics_fh: Any | None = None
        self._debug_metrics_writer: csv.DictWriter | None = None
        if psutil is not None:
            try:
                self._proc = psutil.Process(os.getpid())
                self._proc.cpu_percent(interval=None)
            except Exception:
                self._proc = None

    def start(self) -> None:
        if not self.endpoint:
            raise ValueError("Live plot subscriber requires a non-empty endpoint")
        zmq = self._resolve_zmq()
        self._context = zmq.Context()
        self._socket = self._context.socket(zmq.SUB)
        if hasattr(zmq, "RCVHWM"):
            self._socket.setsockopt(zmq.RCVHWM, max(32, self.snapshot_queue.maxsize * 8))
        if hasattr(zmq, "LINGER"):
            self._socket.setsockopt(zmq.LINGER, 0)
        if hasattr(zmq, "RCVTIMEO"):
            self._socket.setsockopt(zmq.RCVTIMEO, 250)
        for topic in self.topics:
            self._socket.setsockopt(zmq.SUBSCRIBE, topic.encode("utf-8"))
        self._socket.connect(self.endpoint)
        self._open_debug_metrics_csv()
        self._stop_event.clear()
        self._receive_thread = threading.Thread(
            target=self._receive_loop,
            daemon=True,
            name=f"ui-zmq-subscriber-{self._group_id}",
        )
        self._receive_thread.start()
        self._metrics_thread = threading.Thread(
            target=self._metrics_loop,
            daemon=True,
            name=f"ui-zmq-metrics-{self._group_id}",
        )
        self._metrics_thread.start()
        logger.info(
            "Live plot subscriber connected endpoint=%s topics=%s group=%s",
            self.endpoint,
            self.topics,
            self._group_id,
        )

    def stop(self) -> None:
        self._stop_event.set()
        if self._receive_thread and self._receive_thread.is_alive():
            self._receive_thread.join(timeout=1.0)
        if self._metrics_thread and self._metrics_thread.is_alive():
            self._metrics_thread.join(timeout=1.0)
        if self._socket is not None:
            try:
                self._socket.close()
            except Exception:
                pass
            self._socket = None
        if self._context is not None:
            try:
                self._context.term()
            except Exception:
                pass
            self._context = None
        if self._debug_metrics_fh:
            try:
                self._debug_metrics_fh.flush()
                self._debug_metrics_fh.close()
            except Exception:
                pass
            self._debug_metrics_fh = None
            self._debug_metrics_writer = None

    def _receive_loop(self) -> None:
        zmq = self._resolve_zmq()
        again_exc = getattr(zmq, "Again", None)
        while not self._stop_event.is_set():
            if self._socket is None:
                return
            try:
                frames = self._socket.recv_multipart()
            except Exception as exc:
                if again_exc is not None and isinstance(exc, again_exc):
                    continue
                if self._stop_event.is_set():
                    return
                logger.warning("Live plot subscriber receive failed: %s", exc)
                continue
            try:
                envelope = deserialize_stream_message(frames)
            except Exception as exc:
                logger.warning("Failed to decode ZMQ stream payload: %s", exc)
                continue
            self._handle_envelope(
                envelope,
                payload_size=sum(len(frame) for frame in frames),
            )

    def _handle_envelope(self, envelope: StreamDataEnvelope, *, payload_size: int) -> None:
        payload = envelope.to_payload()
        payload["_kind"] = "sample_batch"
        dropped = 0
        if self.snapshot_queue.full():
            try:
                self.snapshot_queue.get_nowait()
                dropped = 1
            except queue.Empty:
                dropped = 0
        try:
            self.snapshot_queue.put_nowait(payload)
        except queue.Full:
            dropped += 1
        latest_ts = self._latest_timestamp(envelope)
        now = time.time()
        with self._stats_lock:
            self._stats_updates_sent += 1
            self._stats_bytes_sent += int(max(0, payload_size))
            self._stats_last_data_timestamp = latest_ts
            self._stats_last_input_arrival_ts = now
            self._stats_last_transport_enqueue_ts = now
            if dropped:
                self._stats_updates_dropped += dropped

    def _metrics_loop(self) -> None:
        while not self._stop_event.is_set():
            payload = self._build_metrics_payload(time.time())
            if self._debug_monitor:
                try:
                    if self.metrics_queue.full():
                        try:
                            self.metrics_queue.get_nowait()
                        except queue.Empty:
                            pass
                    self.metrics_queue.put_nowait(payload)
                except Exception:
                    pass
            self._write_debug_metrics_row(payload)
            self._stop_event.wait(timeout=self._metrics_interval_s)

    def _build_metrics_payload(self, now: float) -> dict[str, Any]:
        queue_size = 0
        try:
            queue_size = int(self.snapshot_queue.qsize())
        except Exception:
            queue_size = 0
        proc_cpu = None
        proc_mem_mb = None
        if self._proc is not None:
            try:
                proc_cpu = float(self._proc.cpu_percent(interval=None))
                proc_mem_mb = float(self._proc.memory_info().rss / (1024 * 1024))
            except Exception:
                proc_cpu = None
                proc_mem_mb = None
        with self._stats_lock:
            sent = int(self._stats_updates_sent)
            dropped = int(self._stats_updates_dropped)
            bytes_sent = int(self._stats_bytes_sent)
            last_ts = float(self._stats_last_data_timestamp)
            last_input_arrival_ts = float(self._stats_last_input_arrival_ts)
            last_transport_enqueue_ts = float(self._stats_last_transport_enqueue_ts)
        source_age = now - last_ts if last_ts > 0 else 0.0
        input_idle = now - last_input_arrival_ts if last_input_arrival_ts > 0 else 0.0
        transport_idle = (
            now - last_transport_enqueue_ts if last_transport_enqueue_ts > 0 else 0.0
        )
        queue_max = int(self.snapshot_queue.maxsize)
        queue_fill_pct = (queue_size / queue_max) * 100.0 if queue_max > 0 else 0.0
        return {
            "timestamp": now,
            "uptime_s": now - self._started_at,
            "queue_size": queue_size,
            "queue_max": queue_max,
            "queue_fill_pct": float(queue_fill_pct),
            "pending_batches": 0,
            "pending_batch_limit": 0,
            "updates_sent": sent,
            "updates_dropped": dropped,
            "pending_dropped_updates": 0,
            "transport_dropped_updates": dropped,
            "incremental_updates": sent,
            "full_updates": 0,
            "bytes_sent": bytes_sent,
            "lag_s": float(source_age),
            "sample_age_s": float(source_age),
            "source_age_s": float(source_age),
            "input_idle_s": float(input_idle),
            "transport_idle_s": float(transport_idle),
            "backend_cpu_percent": proc_cpu,
            "backend_memory_mb": proc_mem_mb,
            "device_health_summary": {},
            "device_health_rows": [],
            "devices_total": 0,
            "devices_healthy": 0,
            "devices_degraded": 0,
            "devices_restarting": 0,
            "devices_unavailable": 0,
        }

    def _open_debug_metrics_csv(self) -> None:
        if not self._debug_metrics_csv_enabled:
            return
        try:
            directory = resolve_output_root(self._debug_metrics_directory)
            directory.mkdir(parents=True, exist_ok=True)
            filename = self._debug_metrics_filename
            if self._group_id != "default":
                stem, ext = os.path.splitext(filename)
                ext = ext or ".csv"
                filename = f"{stem}_{self._group_id}{ext}"
            path = directory / filename
            self._debug_metrics_fh = open(path, "a", newline="", encoding="utf-8")
            self._debug_metrics_writer = csv.DictWriter(
                self._debug_metrics_fh,
                fieldnames=UI_DEBUG_METRICS_FIELDNAMES,
            )
            if self._debug_metrics_fh.tell() == 0:
                self._debug_metrics_writer.writeheader()
            self._debug_metrics_fh.flush()
        except Exception as exc:
            logger.warning("Failed to initialize live plot metrics CSV: %s", exc)
            self._debug_metrics_fh = None
            self._debug_metrics_writer = None

    def _write_debug_metrics_row(self, payload: dict[str, Any]) -> None:
        if not self._debug_metrics_writer or not self._debug_metrics_fh:
            return
        try:
            row = {
                key: payload.get(key)
                for key in (self._debug_metrics_writer.fieldnames or UI_DEBUG_METRICS_FIELDNAMES)
            }
            self._debug_metrics_writer.writerow(row)
            self._debug_metrics_fh.flush()
        except Exception:
            pass

    def _resolve_zmq(self) -> Any:
        if self._zmq_module is not None:
            return self._zmq_module
        try:
            import zmq  # type: ignore
        except Exception as exc:  # pragma: no cover - import guard
            raise RuntimeError(
                "pyzmq is required for live plot ZMQ subscribers. Install dependencies and retry."
            ) from exc
        return zmq

    @staticmethod
    def _latest_timestamp(envelope: StreamDataEnvelope) -> float:
        latest_ts = float(envelope.t0)
        dt = envelope.dt
        if dt is None or dt <= 0:
            return latest_ts
        try:
            count = int(envelope.values.shape[0]) if hasattr(envelope.values, "shape") else 0
        except Exception:
            count = 0
        if count > 0:
            latest_ts = float(envelope.t0) + (float(dt) * float(max(0, count - 1)))
        return latest_ts
