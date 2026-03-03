from __future__ import annotations

import threading
import time

import numpy as np
from src.core.acquisition.worker import DeviceWorker
from src.core.health.device_health import DeviceHealthRegistry
from src.core.models import ReadMode, SampleChunk
from src.drivers.session.exceptions import SessionTimeoutError


class _FlakyDevice:
    def __init__(self, device_id: str, *, fail_count: int) -> None:
        self.id = device_id
        self._fail_count = fail_count
        self._reads = 0
        self.started = False
        self.stopped = False

    def start_acquisition(self) -> None:
        self.started = True

    def stop_acquisition(self) -> None:
        self.stopped = True

    def shutdown(self) -> None:  # pragma: no cover
        pass

    def configure_channels(self, *_args, **_kwargs) -> None:  # pragma: no cover
        pass

    def read(self):
        self._reads += 1
        if self._reads <= self._fail_count:
            raise SessionTimeoutError("simulated timeout")

        return {
            "ch1": SampleChunk(
                signal_id="",
                t0=time.time(),
                dt=None,
                values=np.array([1.0], dtype=float),
                mode=ReadMode.SINGLE,
                meta={},
                rtt_ms=1.0,
            )
        }


class _NoopBus:
    def publish(self, *_args, **_kwargs) -> None:
        pass


class _AlwaysTimeoutAfterFirstReadDevice(_FlakyDevice):
    def __init__(self, device_id: str) -> None:
        super().__init__(device_id, fail_count=10_000)

    def read(self):
        self._reads += 1
        if self._reads == 1:
            return {
                "ch1": SampleChunk(
                    signal_id="",
                    t0=time.time(),
                    dt=None,
                    values=np.array([1.0], dtype=float),
                    mode=ReadMode.SINGLE,
                    meta={},
                    rtt_ms=1.0,
                )
            }
        raise SessionTimeoutError("simulated permanent timeout")


def test_device_worker_fault_state_retries_and_recovers(monkeypatch) -> None:
    # Avoid slow backoff sleeps in tests.
    monkeypatch.setattr(DeviceWorker, "MAX_CONSECUTIVE_ERRORS", 3)
    monkeypatch.setattr(DeviceWorker, "FAULT_BACKOFF_SECONDS", 0.0)

    device = _FlakyDevice("dev1", fail_count=3)
    stop_event = threading.Event()

    worker = DeviceWorker(
        device=device,  # type: ignore[arg-type]
        signal_mappings=[("sig1", "ch1")],
        bus=_NoopBus(),  # type: ignore[arg-type]
        stop_event=stop_event,
        poll_interval=0.0,
    )

    worker.start()
    # Allow worker to pass the timeout streak and eventually read successfully.
    time.sleep(0.05)
    stop_event.set()
    worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert device.started is True
    assert device.stopped is True
    # Worker should have continued reading after initial fault instead of exiting.
    assert device._reads > 3


def test_device_worker_marks_unavailable_after_restart_budget_exhausted(monkeypatch) -> None:
    monkeypatch.setattr(DeviceWorker, "MAX_CONSECUTIVE_ERRORS", 2)
    monkeypatch.setattr(DeviceWorker, "FAULT_BACKOFF_SECONDS", 0.0)

    registry = DeviceHealthRegistry(heartbeat_stale_s=2.0, success_stale_s=2.0)
    device = _AlwaysTimeoutAfterFirstReadDevice("dev2")
    stop_event = threading.Event()
    worker = DeviceWorker(
        device=device,  # type: ignore[arg-type]
        signal_mappings=[("sig1", "ch1")],
        bus=_NoopBus(),  # type: ignore[arg-type]
        stop_event=stop_event,
        poll_interval=0.0,
        heartbeat_interval_s=0.1,
        progress_timeout_s=0.2,
        max_consecutive_errors_before_restart=2,
        restart_max_attempts=2,
        restart_window_s=60.0,
        restart_delay_schedule_s=[0.05, 0.05],
        health_registry=registry,
    )

    worker.start()
    deadline = time.time() + 3.0
    state = "unknown"
    while time.time() < deadline:
        state = str(registry.snapshot().get("dev2", {}).get("state", "unknown"))
        if state == "unavailable":
            break
        time.sleep(0.05)

    stop_event.set()
    worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert state == "unavailable"
    summary = registry.summary()
    assert summary["devices_unavailable"] == 1
