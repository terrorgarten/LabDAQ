from __future__ import annotations

import queue
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from src.core.models import ReadMode, SampleBatch
from src.core.config.models import UiConfig
import src.core.sinks.ui.sink as ui_sink_module
from src.core.sinks.ui.sink import PyQtGraphSink


class _RecordingSubscription:
    def unsubscribe(self) -> None:
        return None


class _RecordingBus:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def subscribe(
        self,
        topic: str | tuple[str, ...],
        callback: Any,
        queue_size: int | None = None,
        drop_if_full: bool = True,
        name: str | None = None,
    ) -> _RecordingSubscription:
        self.calls.append(
            {
                "topic": topic,
                "queue_size": queue_size,
                "drop_if_full": drop_if_full,
                "name": name,
            }
        )
        return _RecordingSubscription()


def test_ui_sink_subscribes_only_to_configured_signal_topics(monkeypatch) -> None:
    sink = PyQtGraphSink(
        UiConfig(enabled=True, refresh_hz=10.0, queue_size=3),
        signal_ids=["sig_a", "sig_b"],
        group_id="test",
    )
    bus = _RecordingBus()
    monkeypatch.setattr(ui_sink_module.mp, "Queue", lambda maxsize=0: queue.Queue(maxsize=maxsize))
    monkeypatch.setattr(sink, "_start_ui", lambda: None)
    monkeypatch.setattr(sink, "_start_metrics", lambda: None)
    monkeypatch.setattr(sink, "_start_dispatch", lambda: None)

    sink.attach(bus)  # type: ignore[arg-type]

    assert len(bus.calls) == 1
    assert bus.calls[0]["topic"] == ("data.sig_a", "data.sig_b")
    assert bus.calls[0]["drop_if_full"] is True
    assert bus.calls[0]["name"] == "ui:test"
    assert bus.calls[0]["queue_size"] == sink._ingress_queue_size
    assert sink._ingress_queue_size > sink._transport_queue_size
    assert sink._transport_queue_size == 3

    sink.detach()


def _batch(signal_id: str, value: float, t0: float) -> SampleBatch:
    return SampleBatch(
        signal_id=signal_id,
        t0=t0,
        dt=None,
        values=np.asarray([value], dtype=float),
        mode=ReadMode.SINGLE,
        meta={},
    )


def test_ui_sink_batches_raw_updates_before_ipc() -> None:
    sink = PyQtGraphSink(
        UiConfig(enabled=True, refresh_hz=10.0, queue_size=2),
        signal_ids=["sig_a", "sig_b"],
        group_id="test",
    )
    sink._snapshot_queue = queue.Queue(maxsize=2)

    sink._handle_batch("data.sig_a", _batch("sig_a", 1.0, 10.0))
    sink._handle_batch("data.sig_b", _batch("sig_b", 2.0, 10.1))
    sink._handle_batch("data.sig_a", _batch("sig_a", 3.0, 10.2))
    sink._flush_pending_batches()

    item = sink._snapshot_queue.get_nowait()
    assert item["_kind"] == "sample_batch_bundle"
    assert [batch["signal_id"] for batch in item["batches"]] == ["sig_a", "sig_b", "sig_a"]
    assert sink._stats_updates_sent == 3
    assert sink._stats_incremental_updates == 3
    assert sink._stats_updates_dropped == 0


def test_ui_sink_mailbox_drops_oldest_bundle_not_raw_input() -> None:
    sink = PyQtGraphSink(
        UiConfig(enabled=True, refresh_hz=10.0, queue_size=1),
        signal_ids=["sig_a"],
        group_id="test",
    )
    sink._snapshot_queue = queue.Queue(maxsize=1)

    sink._handle_batch("data.sig_a", _batch("sig_a", 1.0, 10.0))
    sink._handle_batch("data.sig_a", _batch("sig_a", 2.0, 10.1))
    sink._flush_pending_batches()

    sink._handle_batch("data.sig_a", _batch("sig_a", 3.0, 10.2))
    sink._flush_pending_batches()

    item = sink._snapshot_queue.get_nowait()
    assert item["_kind"] == "sample_batch"
    assert item["values"].tolist() == [3.0]
    assert sink._stats_updates_sent == 3
    assert sink._stats_updates_dropped == 2


def test_ui_sink_metrics_payload_reports_distinct_idle_and_drop_counters() -> None:
    sink = PyQtGraphSink(
        UiConfig(enabled=True, refresh_hz=5.0, queue_size=8),
        signal_ids=["sig_a"],
        group_id="test",
    )
    with sink._stats_lock:
        sink._stats_updates_sent = 120
        sink._stats_updates_dropped = 5
        sink._stats_pending_updates_dropped = 2
        sink._stats_transport_updates_dropped = 3
        sink._stats_incremental_updates = 120
        sink._stats_full_updates = 4
        sink._stats_bytes_sent = 4096
        sink._stats_last_data_timestamp = 100.0
        sink._stats_last_input_arrival_ts = 115.0
        sink._stats_last_transport_enqueue_ts = 118.0
    with sink._pending_lock:
        sink._pending_batches = [({"signal_id": "sig_a"}, 100.0, 1)] * 3

    payload = sink._build_metrics_payload(
        now=120.0,
        queue_size=4,
        device_health={},
        proc_cpu=12.5,
        proc_mem_mb=64.0,
    )

    assert payload["queue_fill_pct"] == pytest.approx(50.0)
    assert payload["pending_batches"] == 3
    assert payload["pending_batch_limit"] == sink._max_pending_batches
    assert payload["updates_dropped"] == 5
    assert payload["pending_dropped_updates"] == 2
    assert payload["transport_dropped_updates"] == 3
    assert payload["source_age_s"] == pytest.approx(20.0)
    assert payload["input_idle_s"] == pytest.approx(5.0)
    assert payload["transport_idle_s"] == pytest.approx(2.0)
    assert payload["lag_s"] == payload["source_age_s"]
    assert payload["sample_age_s"] == payload["source_age_s"]


def test_ui_sink_debug_metrics_csv_respects_configured_directory(tmp_path) -> None:
    debug_dir = tmp_path / "data_sharp"
    sink = PyQtGraphSink(
        UiConfig(
            enabled=True,
            refresh_hz=10.0,
            queue_size=2,
            debug_metrics_csv=True,
            debug_metrics_directory=str(debug_dir),
        ),
        signal_ids=["sig_a"],
        group_id="test",
    )

    sink._open_debug_metrics_csv()

    assert sink._debug_metrics_fh is not None
    assert Path(sink._debug_metrics_fh.name).parent == debug_dir
    sink._debug_metrics_fh.close()
