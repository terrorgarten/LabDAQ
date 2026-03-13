from __future__ import annotations

import numpy as np

from src.core.models import DataSource, ReadMode
from src.core.sinks.ui.zmq_subscriber import ZmqLiveDataSubscriber
from src.core.transport import StreamDataEnvelope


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


def test_live_plot_subscriber_drops_oldest_when_local_queue_is_full() -> None:
    subscriber = ZmqLiveDataSubscriber(
        endpoint="tcp://127.0.0.1:5556",
        topics=("data.sig_a",),
        queue_size=1,
        debug_metrics_csv=False,
    )

    subscriber._handle_envelope(_envelope("sig_a", 1.0, 10.0, 1), payload_size=64)
    subscriber._handle_envelope(_envelope("sig_a", 2.0, 11.0, 2), payload_size=64)

    item = subscriber.snapshot_queue.get_nowait()
    assert item["values"].tolist() == [2.0]

    metrics = subscriber._build_metrics_payload(12.0)
    assert metrics["updates_sent"] == 2
    assert metrics["updates_dropped"] == 1
