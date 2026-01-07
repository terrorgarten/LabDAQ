from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

import numpy as np

from src.core.models import ReadMode, SampleBatch, SampleChunk
from src.plugins.base import BaseSignalPlugin
from src.plugins.worker import PluginWorker


class _Subscription:
    def __init__(self, bus: "_TestBus", sub_id: int) -> None:
        self._bus = bus
        self._sub_id = sub_id
        self._unsubscribed = False

    def unsubscribe(self) -> None:
        if self._unsubscribed:
            return
        self._unsubscribed = True
        self._bus._unsubscribe(self._sub_id)


@dataclass
class _SubState:
    topic_prefix: str
    callback: Callable[[str, Any], None]


class _TestBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[int, _SubState] = {}
        self._next_id = 1
        self.published: list[tuple[str, Any]] = []

    def publish(self, topic: str, payload: Any) -> None:
        with self._lock:
            self.published.append((topic, payload))
            subs = list(self._subs.values())

        for sub in subs:
            if topic.startswith(sub.topic_prefix):
                sub.callback(topic, payload)

    def subscribe(self, topic_prefix: str, callback: Callable[[str, Any], None]) -> _Subscription:
        with self._lock:
            sub_id = self._next_id
            self._next_id += 1
            self._subs[sub_id] = _SubState(topic_prefix=topic_prefix, callback=callback)
        return _Subscription(self, sub_id)

    def _unsubscribe(self, sub_id: int) -> None:
        with self._lock:
            self._subs.pop(sub_id, None)


class _SumPlugin(BaseSignalPlugin):
    @property
    def input_signals(self) -> list[str]:
        return ["a", "b"]

    @property
    def output_signals(self) -> list[str]:
        return ["out"]

    def process(self, inputs: dict[str, SampleChunk]) -> list[SampleChunk]:
        a = float(inputs["a"].values[0])
        b = float(inputs["b"].values[0])
        t0 = max(float(inputs["a"].t0), float(inputs["b"].t0))
        out = SampleChunk(
            signal_id="out",
            t0=t0,
            dt=None,
            values=np.array([a + b], dtype=float),
            mode=ReadMode.SINGLE,
            meta={},
            rtt_ms=None,
        )
        return [out]


def _batch(signal_id: str, value: float) -> SampleBatch:
    return SampleBatch(
        signal_id=signal_id,
        t0=time.time(),
        dt=None,
        values=np.array([value], dtype=float),
        mode=ReadMode.SINGLE,
        meta={},
        rtt_ms=None,
        kind="time_series",
    )


def test_plugin_worker_process_all_aligns_by_batch_index() -> None:
    bus = _TestBus()
    stop_event = threading.Event()

    worker = PluginWorker(
        plugin=_SumPlugin({}),
        bus=bus,  # type: ignore[arg-type]
        stop_event=stop_event,
        buffer_size=10,
        batch_interval=0.01,
        policy="process_all",
    )
    worker.start()

    # Publish 3 batches for a and 2 for b. process_all should process min_len=2.
    bus.publish("data.a", _batch("a", 1.0))
    bus.publish("data.b", _batch("b", 10.0))
    bus.publish("data.a", _batch("a", 2.0))
    bus.publish("data.b", _batch("b", 20.0))
    bus.publish("data.a", _batch("a", 3.0))

    deadline = time.time() + 2.0
    while time.time() < deadline:
        outputs = [p for (t, p) in bus.published if t == "data.out"]
        if len(outputs) >= 2:
            break
        time.sleep(0.01)

    stop_event.set()
    worker.join(timeout=2.0)

    outputs = [p for (t, p) in bus.published if t == "data.out"]
    assert len(outputs) == 2
    vals = [float(o.values[0]) for o in outputs]
    assert vals == [11.0, 22.0]


def test_plugin_worker_latest_only_uses_most_recent() -> None:
    bus = _TestBus()
    stop_event = threading.Event()

    worker = PluginWorker(
        plugin=_SumPlugin({}),
        bus=bus,  # type: ignore[arg-type]
        stop_event=stop_event,
        buffer_size=10,
        batch_interval=0.01,
        policy="latest_only",
    )
    worker.start()

    # Cycle 1
    bus.publish("data.a", _batch("a", 1.0))
    bus.publish("data.b", _batch("b", 10.0))

    # Give the worker time to process one interval so this cycle is not coalesced.
    time.sleep(0.05)

    # Cycle 2 (publish newer values)
    bus.publish("data.a", _batch("a", 2.0))
    bus.publish("data.b", _batch("b", 20.0))

    deadline = time.time() + 2.0
    while time.time() < deadline:
        outputs = [p for (t, p) in bus.published if t == "data.out"]
        if len(outputs) >= 2:
            break
        time.sleep(0.01)

    stop_event.set()
    worker.join(timeout=2.0)

    outputs = [p for (t, p) in bus.published if t == "data.out"]
    assert len(outputs) == 2
    # latest_only clears buffers each run; with our two cycles, expect both sums.
    vals = {float(o.values[0]) for o in outputs}
    assert vals == {11.0, 22.0}
