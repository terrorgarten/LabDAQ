from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np

from src.core.engine import AcquisitionEngine, SignalConfig
from src.core.models import ReadMode, ReadSettings, SampleChunk


@dataclass
class _Published:
    topic: str
    payload: object


class _CapturingBus:
    def __init__(self) -> None:
        self.published: list[_Published] = []

    def publish(self, topic: str, payload: object) -> None:
        self.published.append(_Published(topic=topic, payload=payload))

    def subscribe(self, topic: str, callback):  # pragma: no cover - not used
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - not used
        pass


class _FakeDriver:
    def __init__(self, device_id: str, *, channel_id: str = "ch1") -> None:
        self.id = device_id
        self._channel_id = channel_id
        self._configured: dict[str, ReadSettings] | None = None

    def configure_channels(self, channel_settings: dict[str, ReadSettings]) -> None:
        self._configured = channel_settings

    def start_acquisition(self) -> None:  # pragma: no cover
        pass

    def stop_acquisition(self) -> None:  # pragma: no cover
        pass

    def shutdown(self) -> None:  # pragma: no cover
        pass

    def read(self) -> dict[str, SampleChunk]:
        now = time.time()
        return {
            self._channel_id: SampleChunk(
                signal_id="",
                t0=now,
                dt=0.1,
                values=np.array([1, 2, 3], dtype=float),
                mode=ReadMode.BUFFERED,
                meta={"src": "fake"},
                rtt_ms=1.0,
            )
        }


def test_engine_publishes_batches_per_signal() -> None:
    bus = _CapturingBus()
    engine = AcquisitionEngine(bus)  # type: ignore[arg-type]

    driver = _FakeDriver("dev1")
    engine.attach_device("dev1", driver)  # type: ignore[arg-type]

    engine.configure_signals(
        [
            SignalConfig(
                signal_id="sig1",
                device_id="dev1",
                channel_id="ch1",
                settings=ReadSettings(mode=ReadMode.BUFFERED, rate_hz=10.0, batch_size=3, options={}),
            )
        ]
    )

    engine.poll_once()

    assert len(bus.published) == 1
    pub = bus.published[0]
    assert pub.topic == "data.sig1"

    # Payload is a SampleBatch; validate minimal contract without importing extra types.
    payload = pub.payload
    assert getattr(payload, "signal_id") == "sig1"
    assert getattr(payload, "dt") == 0.1
    values = getattr(payload, "values")
    assert isinstance(values, np.ndarray)
    assert values.dtype.kind == "f"  # engine coerces to float
    assert values.shape == (3,)


def test_engine_ignores_unmapped_channels() -> None:
    bus = _CapturingBus()
    engine = AcquisitionEngine(bus)  # type: ignore[arg-type]

    driver = _FakeDriver("dev1", channel_id="ch_unmapped")
    engine.attach_device("dev1", driver)  # type: ignore[arg-type]

    engine.configure_signals(
        [
            SignalConfig(
                signal_id="sig1",
                device_id="dev1",
                channel_id="ch1",
                settings=ReadSettings(mode=ReadMode.SINGLE, rate_hz=1.0, batch_size=1, options={}),
            )
        ]
    )

    engine.poll_once()
    assert bus.published == []
