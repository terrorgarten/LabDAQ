from __future__ import annotations

import csv
import logging
import os
import queue
import threading
import time
from collections import deque
from typing import Any, Iterable

from src.core.output_paths import resolve_output_root
from src.core.services.common.contracts import SERVICE_OBSERVABILITY_ENDPOINT, ServiceKind
from src.core.services.common.observability_store import ServiceObservabilityStore
from src.core.services.common.status_subscriber import ServiceStatusSubscriber
from src.core.services.common.transport import StreamDataEnvelope, deserialize_stream_message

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
    "stream_messages_received",
    "stream_samples_received",
    "stream_decode_errors",
    "stream_receive_errors",
    "service_events_seen",
    "devices_total",
    "devices_healthy",
    "devices_degraded",
    "devices_restarting",
    "devices_unavailable",
]


class SnapshotBatchQueue(queue.Queue[dict[str, Any]]):
    def __init__(self, *, maxsize: int) -> None:
        super().__init__(maxsize=maxsize)
        self._pending_batches = 0
        self._pending_lock = threading.Lock()

    @staticmethod
    def _batch_count(item: Any) -> int:
        if not isinstance(item, dict):
            return 0
        if item.get("_kind") == "sample_batch_bundle":
            batches = item.get("batches", [])
            if isinstance(batches, list):
                return sum(1 for batch in batches if isinstance(batch, dict))
            return 0
        if item.get("_kind") == "sample_batch":
            return 1
        return 0

    def put(self, item: dict[str, Any], block: bool = True, timeout: float | None = None) -> None:
        super().put(item, block=block, timeout=timeout)
        count = self._batch_count(item)
        if count <= 0:
            return
        with self._pending_lock:
            self._pending_batches += count

    def get(self, block: bool = True, timeout: float | None = None) -> dict[str, Any]:
        item = super().get(block=block, timeout=timeout)
        count = self._batch_count(item)
        if count > 0:
            with self._pending_lock:
                self._pending_batches = max(0, self._pending_batches - count)
        return item

    def pending_batches(self) -> int:
        with self._pending_lock:
            return int(self._pending_batches)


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
        service_observability_enabled: bool = False,
        service_observability_endpoint: str = SERVICE_OBSERVABILITY_ENDPOINT,
        zmq_module: Any | None = None,
    ) -> None:
        self.endpoint = str(endpoint).strip()
        self.topics = tuple(dict.fromkeys(str(topic).strip() for topic in topics if str(topic).strip()))
        self.snapshot_queue = SnapshotBatchQueue(maxsize=max(1, int(queue_size)))
        self.metrics_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=2)
        self._pending_batch_limit = max(64, self.snapshot_queue.maxsize * 16)
        self._debug_monitor = bool(debug_monitor)
        self._metrics_enabled = self._debug_monitor or bool(debug_metrics_csv)
        requested_metrics_interval_s = 1.0 / max(0.1, float(debug_monitor_refresh_hz))
        self._metrics_interval_s = (
            requested_metrics_interval_s if self._debug_monitor else max(2.0, requested_metrics_interval_s)
        )
        self._debug_metrics_csv_enabled = bool(debug_metrics_csv)
        self._debug_metrics_directory = debug_metrics_directory
        self._debug_metrics_filename = debug_metrics_filename
        self._group_id = group_id
        self._service_observability_enabled = bool(service_observability_enabled)
        self._service_observability_endpoint = str(service_observability_endpoint).strip()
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
        self._stats_samples_received = 0
        self._stats_receive_errors = 0
        self._stats_decode_errors = 0
        self._stats_last_data_timestamp = 0.0
        self._stats_last_input_arrival_ts = 0.0
        self._stats_last_transport_enqueue_ts = 0.0
        self._stream_topic_stats: dict[str, dict[str, Any]] = {}
        self._recent_messages: deque[dict[str, Any]] = deque(maxlen=96)
        self._service_status_subscriber: ServiceStatusSubscriber | None = None
        self._service_observability = ServiceObservabilityStore(max_events=64)
        self._proc = None
        self._debug_metrics_fh: Any | None = None
        self._debug_metrics_writer: csv.DictWriter | None = None
        self._last_debug_metrics_flush_monotonic = 0.0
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
        if self._service_observability_enabled and self._service_observability_endpoint:
            self._service_status_subscriber = ServiceStatusSubscriber(
                endpoint=self._service_observability_endpoint
            )
            self._service_status_subscriber.start()
        self._stop_event.clear()
        self._receive_thread = threading.Thread(
            target=self._receive_loop,
            daemon=True,
            name=f"ui-zmq-subscriber-{self._group_id}",
        )
        self._receive_thread.start()
        if self._metrics_enabled:
            self._open_debug_metrics_csv()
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
        if self._service_status_subscriber is not None:
            try:
                self._service_status_subscriber.stop()
            except Exception:
                logger.debug("Failed stopping service status subscriber", exc_info=True)
            self._service_status_subscriber = None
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
                with self._stats_lock:
                    self._stats_receive_errors += 1
                logger.warning("Live plot subscriber receive failed: %s", exc)
                continue
            try:
                envelope = deserialize_stream_message(frames)
            except Exception as exc:
                with self._stats_lock:
                    self._stats_decode_errors += 1
                logger.warning("Failed to decode ZMQ stream payload: %s", exc)
                continue
            self._handle_envelope(
                envelope,
                payload_size=sum(len(frame) for frame in frames),
            )

    def _handle_envelope(self, envelope: StreamDataEnvelope, *, payload_size: int) -> None:
        payload = envelope.to_payload()
        payload["_kind"] = "sample_batch"
        dropped = self._enqueue_snapshot_payload(payload)
        latest_ts = self._latest_timestamp(envelope)
        now = time.time()
        sample_count = self._sample_count(envelope)
        source = envelope.data_source
        topic_stats = self._stream_topic_stats.setdefault(
            str(envelope.topic),
            {
                "topic": str(envelope.topic),
                "signal_id": envelope.signal_id,
                "source_kind": source.kind,
                "source_component_id": source.component_id,
                "message_count": 0,
                "sample_count": 0,
                "bytes_received": 0,
                "last_seq": None,
                "seq_gap_count": 0,
                "last_seen_s": 0.0,
                "last_sample_age_s": None,
                "last_preview": "-",
            },
        )
        last_seq = topic_stats.get("last_seq")
        current_seq = envelope.seq
        seq_gap = 0
        if isinstance(last_seq, int) and isinstance(current_seq, int) and current_seq > (last_seq + 1):
            seq_gap = current_seq - last_seq - 1
        topic_stats.update(
            {
                "signal_id": envelope.signal_id,
                "source_kind": source.kind,
                "source_component_id": source.component_id,
                "message_count": int(topic_stats.get("message_count", 0)) + 1,
                "sample_count": int(topic_stats.get("sample_count", 0)) + sample_count,
                "bytes_received": int(topic_stats.get("bytes_received", 0)) + int(max(0, payload_size)),
                "last_seq": current_seq,
                "seq_gap_count": int(topic_stats.get("seq_gap_count", 0)) + seq_gap,
                "last_seen_s": now,
                "last_sample_age_s": max(0.0, now - latest_ts) if latest_ts > 0 else None,
                "last_preview": self._preview_values(envelope),
            }
        )
        self._recent_messages.append(
            {
                "timestamp_s": now,
                "topic": str(envelope.topic),
                "signal_id": envelope.signal_id,
                "seq": current_seq,
                "samples": sample_count,
                "source_kind": source.kind,
                "source_component_id": source.component_id,
                "payload_bytes": int(max(0, payload_size)),
                "preview": self._preview_values(envelope),
            }
        )
        with self._stats_lock:
            self._stats_updates_sent += 1
            self._stats_bytes_sent += int(max(0, payload_size))
            self._stats_samples_received += sample_count
            self._stats_last_data_timestamp = latest_ts
            self._stats_last_input_arrival_ts = now
            self._stats_last_transport_enqueue_ts = now
            if dropped:
                self._stats_updates_dropped += dropped

    def _metrics_loop(self) -> None:
        while not self._stop_event.is_set():
            payload = self._build_metrics_payload(
                time.time(),
                include_detail=self._debug_monitor,
            )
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

    def _build_metrics_payload(self, now: float, *, include_detail: bool = True) -> dict[str, Any]:
        if include_detail:
            self._drain_service_observability()
        queue_size = 0
        pending_batches = 0
        try:
            queue_size = int(self.snapshot_queue.qsize())
        except Exception:
            queue_size = 0
        try:
            pending_batches = int(self.snapshot_queue.pending_batches())
        except Exception:
            pending_batches = 0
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
            samples_received = int(self._stats_samples_received)
            receive_errors = int(self._stats_receive_errors)
            decode_errors = int(self._stats_decode_errors)
            last_ts = float(self._stats_last_data_timestamp)
            last_input_arrival_ts = float(self._stats_last_input_arrival_ts)
            last_transport_enqueue_ts = float(self._stats_last_transport_enqueue_ts)
        device_health_summary = {}
        device_health_rows: list[dict[str, Any]] = []
        acq_bus_subscribers_detail: list[dict[str, Any]] = []
        acq_publishers: list[dict[str, Any]] = []
        acq_plugin_workers: list[dict[str, Any]] = []
        service_rows: list[dict[str, Any]] = []
        service_event_rows: list[dict[str, Any]] = []
        stream_topic_rows: list[dict[str, Any]] = []
        stream_recent_messages: list[dict[str, Any]] = []
        service_events_seen = 0
        if include_detail:
            acq_heartbeat = self._service_observability.first_heartbeat(ServiceKind.ACQUISITION)
        else:
            acq_heartbeat = None
        if include_detail and acq_heartbeat is not None:
            device_health_summary = dict(acq_heartbeat.status.get("device_health_summary") or {})
            device_health_raw = acq_heartbeat.status.get("device_health")
            if isinstance(device_health_raw, dict):
                device_health_rows = [
                    dict({"device_id": device_id}, **payload)
                    for device_id, payload in sorted(device_health_raw.items())
                    if isinstance(payload, dict)
                ]
            acq_bus_subscribers_detail = list(
                acq_heartbeat.metrics.get("bus_subscribers_detail") or []
            )
            acq_publishers = list(acq_heartbeat.metrics.get("publishers") or [])
            acq_plugin_workers = list(acq_heartbeat.metrics.get("plugin_workers") or [])
            service_rows = self._service_observability.service_rows(now_s=now)
            service_event_rows = self._service_observability.event_rows()
            stream_topic_rows = self._build_stream_topic_rows(now)
            stream_recent_messages = list(self._recent_messages)
            service_events_seen = len(self._service_observability.recent_events())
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
            "pending_batches": pending_batches,
            "pending_batch_limit": int(self._pending_batch_limit),
            "updates_sent": sent,
            "updates_dropped": dropped,
            "pending_dropped_updates": 0,
            "transport_dropped_updates": dropped,
            "incremental_updates": sent,
            "full_updates": 0,
            "bytes_sent": bytes_sent,
            "stream_messages_received": sent,
            "stream_samples_received": samples_received,
            "stream_decode_errors": decode_errors,
            "stream_receive_errors": receive_errors,
            "service_events_seen": service_events_seen,
            "lag_s": float(source_age),
            "sample_age_s": float(source_age),
            "source_age_s": float(source_age),
            "input_idle_s": float(input_idle),
            "transport_idle_s": float(transport_idle),
            "backend_cpu_percent": proc_cpu,
            "backend_memory_mb": proc_mem_mb,
            "device_health_summary": device_health_summary,
            "device_health_rows": device_health_rows,
            "devices_total": int(device_health_summary.get("devices_total", 0) or 0),
            "devices_healthy": int(device_health_summary.get("devices_healthy", 0) or 0),
            "devices_degraded": int(device_health_summary.get("devices_degraded", 0) or 0),
            "devices_restarting": int(device_health_summary.get("devices_restarting", 0) or 0),
            "devices_unavailable": int(device_health_summary.get("devices_unavailable", 0) or 0),
            "service_rows": service_rows,
            "service_event_rows": service_event_rows,
            "stream_topic_rows": stream_topic_rows,
            "stream_recent_messages": stream_recent_messages,
            "acq_bus_subscribers_detail": [
                dict(item) for item in acq_bus_subscribers_detail if isinstance(item, dict)
            ],
            "acq_publishers": [dict(item) for item in acq_publishers if isinstance(item, dict)],
            "acq_plugin_workers": [
                dict(item) for item in acq_plugin_workers if isinstance(item, dict)
            ],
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
            self._last_debug_metrics_flush_monotonic = time.monotonic()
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
            now_mono = time.monotonic()
            if (now_mono - self._last_debug_metrics_flush_monotonic) >= 5.0:
                self._debug_metrics_fh.flush()
                self._last_debug_metrics_flush_monotonic = now_mono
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

    def _drain_service_observability(self) -> None:
        subscriber = self._service_status_subscriber
        if subscriber is None:
            return
        while True:
            try:
                message = subscriber.message_queue.get_nowait()
            except queue.Empty:
                break
            except Exception:
                break
            self._service_observability.apply_message(message)

    def _build_stream_topic_rows(self, now: float) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for topic, payload in sorted(self._stream_topic_stats.items()):
            last_seen_s = payload.get("last_seen_s")
            age_s = None
            if isinstance(last_seen_s, (int, float)) and last_seen_s > 0:
                age_s = max(0.0, now - float(last_seen_s))
            rows.append(
                {
                    "topic": topic,
                    "signal_id": payload.get("signal_id"),
                    "source_kind": payload.get("source_kind"),
                    "source_component_id": payload.get("source_component_id"),
                    "message_count": int(payload.get("message_count", 0) or 0),
                    "sample_count": int(payload.get("sample_count", 0) or 0),
                    "bytes_received": int(payload.get("bytes_received", 0) or 0),
                    "last_seq": payload.get("last_seq"),
                    "seq_gap_count": int(payload.get("seq_gap_count", 0) or 0),
                    "last_seen_age_s": age_s,
                    "last_sample_age_s": payload.get("last_sample_age_s"),
                    "last_preview": payload.get("last_preview"),
                }
            )
        return rows

    @staticmethod
    def _sample_count(envelope: StreamDataEnvelope) -> int:
        try:
            return int(envelope.values.shape[0]) if hasattr(envelope.values, "shape") else 0
        except Exception:
            return 0

    @staticmethod
    def _preview_values(envelope: StreamDataEnvelope) -> str:
        try:
            values = envelope.values
            if hasattr(values, "tolist"):
                rendered = values.tolist()
            else:
                rendered = values
            text = str(rendered)
        except Exception:
            text = "<?>"
        if len(text) <= 60:
            return text
        return text[:57] + "..."

    def _enqueue_snapshot_payload(self, payload: dict[str, Any]) -> int:
        try:
            self.snapshot_queue.put_nowait(payload)
            return 0
        except queue.Full:
            pass

        pending: list[dict[str, Any]] = []
        while True:
            try:
                item = self.snapshot_queue.get_nowait()
            except queue.Empty:
                break
            pending.extend(self._extract_batches(item))

        pending.append(payload)
        dropped = 0
        if len(pending) > self._pending_batch_limit:
            dropped = len(pending) - self._pending_batch_limit
            pending = pending[-self._pending_batch_limit :]

        queue_payload = self._pack_batches(pending)
        if queue_payload is None:
            return dropped
        try:
            self.snapshot_queue.put_nowait(queue_payload)
        except queue.Full:
            return dropped + len(pending)
        return dropped

    @staticmethod
    def _extract_batches(item: Any) -> list[dict[str, Any]]:
        if not isinstance(item, dict):
            return []
        if item.get("_kind") == "sample_batch_bundle":
            batches = item.get("batches", [])
            if isinstance(batches, list):
                return [batch for batch in batches if isinstance(batch, dict)]
            return []
        if item.get("_kind") == "sample_batch":
            return [item]
        return []

    @staticmethod
    def _pack_batches(batches: list[dict[str, Any]]) -> dict[str, Any] | None:
        normalized = [batch for batch in batches if isinstance(batch, dict)]
        if not normalized:
            return None
        if len(normalized) == 1:
            return normalized[0]
        return {"_kind": "sample_batch_bundle", "batches": normalized}
