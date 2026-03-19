from __future__ import annotations

import threading

import numpy as np

from src.core.services.acquisition.runtime.worker import DeviceWorker
from src.core.models import DataSource, ReadMode, SampleBatch, SampleChunk
from src.core.services.common.transport import StreamDataEnvelope


class _NullBus:
    def publish(self, topic: str, payload: object) -> None:
        _ = (topic, payload)


class _DeviceStub:
    def __init__(self, device_id: str) -> None:
        self.id = device_id


def test_device_worker_infers_device_channel_data_source() -> None:
    worker = DeviceWorker(
        device=_DeviceStub("dmm_1"),  # type: ignore[arg-type]
        signal_mappings=[("sig_temp", "ch101")],
        bus=_NullBus(),  # type: ignore[arg-type]
        stop_event=threading.Event(),
    )
    chunk = SampleChunk(
        signal_id="raw",
        t0=0.0,
        dt=None,
        values=np.asarray([1.23], dtype=float),
        mode=ReadMode.SINGLE,
        meta={},
    )

    batch = worker._chunk_to_batch("sig_temp", chunk)

    assert batch.data_source.kind == "device_channel"
    assert batch.data_source.source_service == "acq"
    assert batch.data_source.component_id == "dmm_1"
    assert batch.data_source.channel == "ch101"
    assert batch.data_source.attributes["signal_id"] == "sig_temp"


def test_stream_data_envelope_round_trip_preserves_data_source() -> None:
    batch = SampleBatch(
        signal_id="derived.current",
        t0=12.5,
        dt=0.5,
        values=np.asarray([2.0, 2.1], dtype=float),
        mode=ReadMode.BUFFERED,
        meta={"unit": "A"},
        kind="time_series",
        data_source=DataSource.plugin_output(
            plugin_id="shunt_calc",
            output_id="derived.current",
            upstream_signal_ids=("daq.shunt_v",),
        ),
    )

    payload = StreamDataEnvelope.from_sample_batch(batch).to_payload()
    restored = StreamDataEnvelope.from_payload(payload).to_sample_batch()

    assert restored.signal_id == batch.signal_id
    assert restored.kind == batch.kind
    assert restored.meta == {"unit": "A"}
    assert restored.data_source.kind == "plugin_output"
    assert restored.data_source.component_id == "shunt_calc"
    assert restored.data_source.output_id == "derived.current"
    assert restored.data_source.upstream_signal_ids == ("daq.shunt_v",)
