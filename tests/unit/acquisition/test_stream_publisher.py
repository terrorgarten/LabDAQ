from __future__ import annotations

import time

import numpy as np

from src.core.services.acquisition.runtime.bus import LocalBus
from src.core.models import DataSource, ReadMode, SampleBatch
from src.core.services.acquisition.stream_publisher import ZmqDataStreamPublisher
from src.core.services.common.transport import (
    StreamDataEnvelope,
    deserialize_stream_message,
    serialize_stream_envelope,
)


class _FakeSocket:
    def __init__(self) -> None:
        self.options: dict[int, int] = {}
        self.bound: list[str] = []
        self.connected: list[str] = []
        self.sent: list[list[bytes]] = []
        self.closed = False

    def setsockopt(self, option: int, value: int) -> None:
        self.options[option] = value

    def bind(self, endpoint: str) -> None:
        self.bound.append(endpoint)

    def connect(self, endpoint: str) -> None:
        self.connected.append(endpoint)

    def send_multipart(self, frames: list[bytes]) -> None:
        self.sent.append(list(frames))

    def close(self) -> None:
        self.closed = True


class _FakeContext:
    def __init__(self) -> None:
        self.socket_instance = _FakeSocket()
        self.terminated = False

    def socket(self, sock_type: int) -> _FakeSocket:
        _ = sock_type
        return self.socket_instance

    def term(self) -> None:
        self.terminated = True


class _FakeZmq:
    PUB = 1
    SNDHWM = 2
    LINGER = 3

    def __init__(self) -> None:
        self.context_instance = _FakeContext()

    def Context(self) -> _FakeContext:
        return self.context_instance


def test_stream_envelope_zmq_round_trip_preserves_data_source_and_meta() -> None:
    envelope = StreamDataEnvelope(
        signal_id="sig.current",
        topic="data.sig.current",
        t0=1.5,
        dt=0.5,
        values=np.asarray([1.0, 2.0], dtype=float),
        mode=ReadMode.BUFFERED,
        kind="time_series",
        meta={"unit": "A", "nested": {"gain": 10}},
        data_source=DataSource.device_channel(
            device_id="dmm_a",
            channel="ch101",
            attributes={"rack": "blue"},
        ),
        seq=12,
    )

    frames = serialize_stream_envelope(envelope)
    restored = deserialize_stream_message(frames)

    assert restored.signal_id == "sig.current"
    assert restored.topic == "data.sig.current"
    assert restored.seq == 12
    assert restored.meta == {"unit": "A", "nested": {"gain": 10}}
    assert restored.data_source.kind == "device_channel"
    assert restored.data_source.component_id == "dmm_a"
    assert restored.data_source.channel == "ch101"
    assert restored.data_source.attributes == {"rack": "blue"}
    assert restored.values.tolist() == [1.0, 2.0]


def test_zmq_data_stream_publisher_publishes_batches_from_local_bus() -> None:
    bus = LocalBus()
    fake_zmq = _FakeZmq()
    sink = ZmqDataStreamPublisher(
        endpoint="tcp://127.0.0.1:5556",
        zmq_module=fake_zmq,
        sndhwm=25,
        linger_ms=5,
    )
    sink.attach(bus)

    batch = SampleBatch(
        signal_id="sig.temp",
        t0=10.0,
        dt=None,
        values=np.asarray([42.0], dtype=float),
        mode=ReadMode.SINGLE,
        meta={"unit": "K"},
        data_source=DataSource.plugin_output(
            plugin_id="temp_plugin",
            output_id="sig.temp",
            upstream_signal_ids=("raw.temp",),
        ),
    )
    bus.publish("data.sig.temp", batch)

    deadline = time.time() + 1.0
    while time.time() < deadline:
        if fake_zmq.context_instance.socket_instance.sent:
            break
        time.sleep(0.01)

    sink.detach()
    bus.close()

    socket = fake_zmq.context_instance.socket_instance
    assert socket.bound == ["tcp://127.0.0.1:5556"]
    assert socket.options[_FakeZmq.SNDHWM] == 25
    assert socket.options[_FakeZmq.LINGER] == 5
    assert len(socket.sent) == 1
    restored = deserialize_stream_message(socket.sent[0])
    assert restored.signal_id == "sig.temp"
    assert restored.seq == 1
    assert restored.data_source.kind == "plugin_output"
    assert restored.data_source.component_id == "temp_plugin"
    assert restored.meta == {"unit": "K"}
