from __future__ import annotations

import csv
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.core.config.loader import load_system_config
from src.core.contracts import SampleBatch, SampleChunk
from src.core.logging_config import clear_runtime_log_context, set_runtime_log_context
from src.core.output_paths import resolve_output_root
from src.core.services.common.contracts import ServiceIdentity, ServiceKind, ServiceState
from src.core.services.common.runtime import ManagedServiceRuntime, ServiceRunContext
from src.core.services.common.transport import deserialize_stream_message

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RecorderStats:
    envelopes_received: int
    buffered_batches: int
    max_buffered_batches: int
    rows_written: int
    flush_count: int
    fsync_count: int
    write_errors: int
    last_flush_age_s: float | None
    output_path: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "envelopes_received": self.envelopes_received,
            "buffered_batches": self.buffered_batches,
            "max_buffered_batches": self.max_buffered_batches,
            "rows_written": self.rows_written,
            "flush_count": self.flush_count,
            "fsync_count": self.fsync_count,
            "write_errors": self.write_errors,
            "last_flush_age_s": self.last_flush_age_s,
            "output_path": self.output_path,
        }


class RecorderCsvWriter:
    def __init__(
        self,
        *,
        directory: str,
        filename: str = "labdaq.csv",
        flush_every: int = 50,
        auto_timestamp: bool = False,
        flush_interval_s: float = 1.0,
        fsync_interval_s: float = 1.0,
    ) -> None:
        self.directory = resolve_output_root(directory)
        self.flush_every = max(1, int(flush_every))
        self.flush_interval_s = max(0.0, float(flush_interval_s))
        self.fsync_interval_s = max(0.0, float(fsync_interval_s))
        if auto_timestamp:
            stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
            self.filename = f"{stamp}_{filename}"
        else:
            self.filename = filename

        self._buffer: deque[SampleChunk | SampleBatch] = deque()
        self._buffer_lock = threading.Lock()
        self._writer_lock = threading.Lock()
        self._fh: Any | None = None
        self._csv_writer: csv.DictWriter | None = None
        self._path: Path | None = None
        self._envelopes_received = 0
        self._max_buffered_batches = 0
        self._rows_written = 0
        self._flush_count = 0
        self._fsync_count = 0
        self._write_errors = 0
        self._last_flush_ts = 0.0
        self._last_fsync_ts = 0.0

    @property
    def path(self) -> Path | None:
        return self._path

    def open(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        self._path = self.directory / self.filename
        self._fh = open(self._path, "a", newline="", encoding="utf-8")
        self._csv_writer = None
        return self._path

    def close(self) -> None:
        self.flush(force=True)
        if self._fh is not None:
            self._fh.close()
            self._fh = None
        self._csv_writer = None

    def append(self, chunk: SampleChunk | SampleBatch) -> None:
        should_flush = False
        with self._buffer_lock:
            self._buffer.append(chunk)
            self._envelopes_received += 1
            if len(self._buffer) > self._max_buffered_batches:
                self._max_buffered_batches = len(self._buffer)
            if len(self._buffer) >= self.flush_every:
                should_flush = True
        if should_flush:
            self.flush()

    def flush(self, *, force: bool = False) -> None:
        with self._writer_lock:
            rows: list[SampleChunk | SampleBatch] = []
            with self._buffer_lock:
                while self._buffer:
                    rows.append(self._buffer.popleft())
                if not rows and not force:
                    return
            if not rows:
                return
            if self._csv_writer is None:
                self._csv_writer = self._create_writer()
            try:
                row_count = 0
                for chunk in rows:
                    row_count += self._write_chunk(chunk)
                if self._fh is not None:
                    self._fh.flush()
                now = time.time()
                self._rows_written += row_count
                self._flush_count += 1
                self._last_flush_ts = now
                self._maybe_fsync(now, force=force)
            except Exception:
                self._write_errors += 1
                raise

    def maybe_flush_due(self, *, now: float) -> None:
        if self.flush_interval_s <= 0:
            return
        if self._last_flush_ts <= 0 or (now - self._last_flush_ts) >= self.flush_interval_s:
            self.flush(force=False)

    def stats(self) -> RecorderStats:
        buffered_batches = 0
        with self._buffer_lock:
            buffered_batches = len(self._buffer)
        last_flush_age = None
        if self._last_flush_ts > 0:
            last_flush_age = max(0.0, time.time() - self._last_flush_ts)
        return RecorderStats(
            envelopes_received=self._envelopes_received,
            buffered_batches=buffered_batches,
            max_buffered_batches=self._max_buffered_batches,
            rows_written=self._rows_written,
            flush_count=self._flush_count,
            fsync_count=self._fsync_count,
            write_errors=self._write_errors,
            last_flush_age_s=last_flush_age,
            output_path=str(self._path) if self._path is not None else None,
        )

    def _create_writer(self) -> csv.DictWriter:
        assert self._fh is not None
        writer = csv.DictWriter(
            self._fh,
            fieldnames=[
                "timestamp",
                "signal_id",
                "source_kind",
                "source_service",
                "source_component_id",
                "source_channel",
                "source_output_id",
                "source_upstream_signal_ids",
                "mode",
                "dt",
                "value_index",
                "value",
                "value_x",
                "value_y",
                "rtt_ms",
            ],
        )
        if self._fh.tell() == 0:
            writer.writeheader()
        return writer

    def _write_chunk(self, chunk: SampleChunk | SampleBatch) -> int:
        import numpy as np

        assert self._csv_writer is not None
        values_array = np.asarray(chunk.values)
        is_scatter = values_array.ndim == 2 and values_array.shape[1] >= 3
        source = chunk.data_source
        source_upstream = "|".join(source.upstream_signal_ids)

        rows_written = 0
        if is_scatter:
            for idx, row_data in enumerate(values_array):
                self._csv_writer.writerow(
                    {
                        "timestamp": row_data[0],
                        "signal_id": chunk.signal_id,
                        "source_kind": source.kind,
                        "source_service": source.source_service or "",
                        "source_component_id": source.component_id or "",
                        "source_channel": source.channel or "",
                        "source_output_id": source.output_id or "",
                        "source_upstream_signal_ids": source_upstream,
                        "mode": chunk.mode.value,
                        "dt": chunk.dt or "",
                        "value_index": idx,
                        "value": "",
                        "value_x": row_data[1],
                        "value_y": row_data[2],
                        "rtt_ms": chunk.rtt_ms if chunk.rtt_ms is not None else "",
                    }
                )
                rows_written += 1
        else:
            for idx, value in enumerate(chunk.values):
                self._csv_writer.writerow(
                    {
                        "timestamp": chunk.t0 + (chunk.dt * idx if chunk.dt else 0.0),
                        "signal_id": chunk.signal_id,
                        "source_kind": source.kind,
                        "source_service": source.source_service or "",
                        "source_component_id": source.component_id or "",
                        "source_channel": source.channel or "",
                        "source_output_id": source.output_id or "",
                        "source_upstream_signal_ids": source_upstream,
                        "mode": chunk.mode.value,
                        "dt": chunk.dt or "",
                        "value_index": idx,
                        "value": value,
                        "value_x": "",
                        "value_y": "",
                        "rtt_ms": chunk.rtt_ms if chunk.rtt_ms is not None else "",
                    }
                )
                rows_written += 1
        return rows_written

    def _maybe_fsync(self, now: float, *, force: bool) -> None:
        if self.fsync_interval_s <= 0 and not force:
            return
        if not force and (now - self._last_fsync_ts) < self.fsync_interval_s:
            return
        if self._fh is None:
            return
        try:
            self._fh.flush()
            os.fsync(self._fh.fileno())
        except OSError:
            logger.warning("RecorderCsvWriter fsync failed", exc_info=True)
            self._write_errors += 1
            return
        self._fsync_count += 1
        self._last_fsync_ts = now


def run_recorder_service(
    *,
    config_path: str,
    stop_event: Any,
    run_context_fields: dict[str, Any],
    watchdog_endpoint: str | None = None,
    observability_endpoint: str | None = None,
    heartbeat_interval_s: float = 1.0,
) -> None:
    set_runtime_log_context(**run_context_fields)
    logger.info("Recorder service starting with config: %s", config_path)

    writer: RecorderCsvWriter | None = None
    context: Any | None = None
    socket: Any | None = None
    started_monotonic = time.monotonic()
    runtime = ManagedServiceRuntime(
        identity=ServiceIdentity(
            kind=ServiceKind.RECORDER,
            instance_id="recorder-main",
            display_name="Recorder",
        ),
        run_context=ServiceRunContext.from_log_fields(run_context_fields),
        watchdog_endpoint=watchdog_endpoint,
        observability_endpoint=observability_endpoint,
        heartbeat_interval_s=heartbeat_interval_s,
    )

    try:
        cfg = load_system_config(Path(config_path))
        if not cfg.csv_sink.enabled:
            raise RuntimeError("csv_sink.enabled must be true to start recorder service")
        if not cfg.stream.enabled:
            raise RuntimeError("stream.enabled must be true to start recorder service")

        try:
            import zmq  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise RuntimeError(
                "pyzmq is required for recorder service. Install dependencies and retry."
            ) from exc

        writer = RecorderCsvWriter(
            directory=cfg.csv_sink.directory,
            filename=cfg.csv_sink.filename,
            flush_every=cfg.csv_sink.flush_every,
            auto_timestamp=cfg.csv_sink.auto_timestamp,
            flush_interval_s=cfg.csv_sink.flush_interval_s,
            fsync_interval_s=cfg.csv_sink.fsync_interval_s,
        )
        output_path = writer.open()

        context = zmq.Context()
        socket = context.socket(zmq.SUB)
        if hasattr(zmq, "RCVHWM"):
            socket.setsockopt(zmq.RCVHWM, max(1024, int(cfg.stream.sndhwm)))
        if hasattr(zmq, "LINGER"):
            socket.setsockopt(zmq.LINGER, 0)
        if hasattr(zmq, "RCVTIMEO"):
            socket.setsockopt(zmq.RCVTIMEO, 250)
        socket.setsockopt(zmq.SUBSCRIBE, str(cfg.csv_sink.topic_prefix).encode("utf-8"))
        socket.connect(cfg.stream.endpoint)

        runtime.publish_heartbeat(
            state=ServiceState.RUNNING,
            ready=True,
            status={
                "config_path": str(config_path),
                "output_path": str(output_path),
                "topic_prefix": str(cfg.csv_sink.topic_prefix),
            },
            metrics={"writer": writer.stats().as_dict()},
            now_monotonic=started_monotonic,
        )
        logger.info(
            "Recorder service subscribed endpoint=%s topic_prefix=%s output=%s",
            cfg.stream.endpoint,
            cfg.csv_sink.topic_prefix,
            output_path,
        )

        again_exc = getattr(zmq, "Again", None)
        while not stop_event.is_set():
            try:
                assert socket is not None
                frames = socket.recv_multipart()
            except Exception as exc:
                if again_exc is not None and isinstance(exc, again_exc):
                    pass
                elif stop_event.is_set():
                    break
                else:
                    logger.warning("Recorder service receive failed: %s", exc)
            else:
                try:
                    envelope = deserialize_stream_message(frames)
                except Exception as exc:
                    logger.warning("Recorder service failed to decode stream payload: %s", exc)
                    runtime.publish_event(
                        event="decode_failed",
                        severity="warning",
                        payload={"error": str(exc)},
                    )
                    continue
                assert writer is not None
                writer.append(envelope.to_sample_batch())

            now_monotonic = time.monotonic()
            if writer is not None:
                writer.maybe_flush_due(now=time.time())
            if runtime.heartbeat_due(now_monotonic=now_monotonic):
                stats = writer.stats() if writer is not None else None
                runtime.publish_heartbeat(
                    state=ServiceState.RUNNING,
                    ready=True,
                    status={
                        "config_path": str(config_path),
                        "output_path": stats.output_path if stats is not None else None,
                        "topic_prefix": str(cfg.csv_sink.topic_prefix),
                    },
                    metrics={"writer": stats.as_dict() if stats is not None else {}},
                    now_monotonic=now_monotonic,
                )
    except Exception as exc:
        runtime.publish_event(
            event="service_failed",
            severity="error",
            payload={"config_path": str(config_path), "error": str(exc)},
        )
        logger.exception("Recorder service failed")
        raise
    finally:
        try:
            if writer is not None:
                writer.close()
        except Exception:
            logger.exception("Failed closing recorder writer")
        try:
            if socket is not None:
                socket.close()
        except Exception:
            logger.exception("Failed closing recorder socket")
        runtime.publish_heartbeat(
            state=ServiceState.STOPPED,
            ready=False,
            status={
                "config_path": str(config_path),
                "output_path": str(writer.path) if writer is not None and writer.path is not None else None,
            },
            metrics={"writer": writer.stats().as_dict() if writer is not None else {}},
        )
        runtime.close()
        try:
            if context is not None:
                context.term()
        except Exception:
            logger.exception("Failed terminating recorder ZMQ context")
        clear_runtime_log_context()
        logger.info("Recorder service stopped")
