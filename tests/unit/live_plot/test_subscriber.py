from __future__ import annotations

import numpy as np

from src.core.models import DataSource, ReadMode
from src.core.services.common.contracts import (
    ServiceHeartbeat,
    ServiceIdentity,
    ServiceKind,
    ServiceState,
)
from src.core.services.live_plot.subscriber import ZmqLiveDataSubscriber
from src.core.services.common.transport import StreamDataEnvelope


def _envelope(signal_id: str, value: float, t0: float, seq: int) -> StreamDataEnvelope:
    return StreamDataEnvelope(
        signal_id=signal_id,
        topic=f"data.{signal_id}",
        t0=t0,
        dt=None,
        values=np.asarray([value], dtype=float),
        mode=ReadMode.SINGLE,
        kind="time_series",
        meta={"unit": "V"},
        data_source=DataSource.device_channel(device_id="dev1", channel="ch1"),
        seq=seq,
    )


def test_live_plot_subscriber_wraps_stream_payload_for_window_ingest() -> None:
    subscriber = ZmqLiveDataSubscriber(
        endpoint="tcp://127.0.0.1:5556",
        topics=("data.sig_a",),
        queue_size=2,
        debug_metrics_csv=False,
    )

    subscriber._handle_envelope(_envelope("sig_a", 1.25, 10.0, 1), payload_size=64)

    item = subscriber.snapshot_queue.get_nowait()
    assert item["_kind"] == "sample_batch"
    assert item["signal_id"] == "sig_a"
    assert item["values"].tolist() == [1.25]
    assert item["data_source"]["kind"] == "device_channel"

    metrics = subscriber._build_metrics_payload(12.0)
    assert metrics["updates_sent"] == 1
    assert metrics["updates_dropped"] == 0
    assert metrics["queue_size"] == 0


def test_live_plot_subscriber_bundles_pending_batches_when_local_queue_is_full() -> None:
    subscriber = ZmqLiveDataSubscriber(
        endpoint="tcp://127.0.0.1:5556",
        topics=("data.sig_a",),
        queue_size=1,
        debug_metrics_csv=False,
    )

    subscriber._handle_envelope(_envelope("sig_a", 1.0, 10.0, 1), payload_size=64)
    subscriber._handle_envelope(_envelope("sig_a", 2.0, 11.0, 2), payload_size=64)

    item = subscriber.snapshot_queue.get_nowait()
    assert item["_kind"] == "sample_batch_bundle"
    assert [batch["values"].tolist() for batch in item["batches"]] == [[1.0], [2.0]]

    metrics = subscriber._build_metrics_payload(12.0)
    assert metrics["updates_sent"] == 2
    assert metrics["updates_dropped"] == 0
    assert metrics["pending_batches"] == 0
    assert metrics["pending_batch_limit"] >= 64


def test_live_plot_subscriber_merges_service_observability_into_metrics() -> None:
    subscriber = ZmqLiveDataSubscriber(
        endpoint="tcp://127.0.0.1:5556",
        topics=("data.sig_a",),
        queue_size=2,
        debug_metrics_csv=False,
    )
    subscriber._handle_envelope(_envelope("sig_a", 3.5, 20.0, 7), payload_size=128)
    subscriber._service_observability.apply_heartbeat(
        ServiceHeartbeat(
            identity=ServiceIdentity(
                kind=ServiceKind.ACQUISITION,
                instance_id="acquisition-main",
                display_name="Acquisition",
            ),
            state=ServiceState.RUNNING,
            timestamp_s=20.0,
            uptime_s=4.0,
            ready=True,
            status={
                "device_health_summary": {
                    "devices_total": 2,
                    "devices_healthy": 1,
                    "devices_degraded": 1,
                    "devices_restarting": 0,
                    "devices_unavailable": 0,
                },
                "device_health": {
                    "dev1": {"state": "healthy", "last_success_age_s": 0.2},
                    "dev2": {
                        "state": "degraded",
                        "consecutive_errors": 3,
                        "restart_attempt": 1,
                        "last_error_kind": "session_timeout",
                    },
                },
            },
            metrics={
                "bus_subscribers_detail": [
                    {"name": "zmq-publisher", "drop_if_full": True, "queue_fill_pct": 12.5}
                ]
            },
        )
    )

    metrics = subscriber._build_metrics_payload(21.0)

    assert metrics["devices_total"] == 2
    assert len(metrics["device_health_rows"]) == 2
    assert metrics["device_health_rows"][0]["device_id"] == "dev1"
    assert len(metrics["stream_topic_rows"]) == 1
    assert metrics["stream_topic_rows"][0]["message_count"] == 1
    assert metrics["stream_recent_messages"][0]["seq"] == 7
    assert metrics["acq_bus_subscribers_detail"][0]["name"] == "zmq-publisher"
