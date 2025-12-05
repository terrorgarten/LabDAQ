"""Timing utilities for measuring device communication round-trip time (RTT)."""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Generator


class RTTTimer:
    """Context manager for measuring round-trip time of device communication.

    This provides a device-agnostic way to profile communication latency
    with instruments across different session types (VISA, TCP, Serial, etc.).

    Usage:
        timer = RTTTimer()
        with timer:
            session.query("*IDN?")
        print(f"RTT: {timer.elapsed_seconds:.6f} seconds")
    """

    def __init__(self):
        self._start_time: float | None = None
        self._end_time: float | None = None
        self.elapsed_seconds: float | None = None

    def __enter__(self):
        self._start_time = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._end_time = time.perf_counter()
        if self._start_time is not None:
            self.elapsed_seconds = self._end_time - self._start_time
        return False

    def reset(self):
        """Reset the timer for reuse."""
        self._start_time = None
        self._end_time = None
        self.elapsed_seconds = None

    @property
    def elapsed_ms(self) -> float | None:
        """Return elapsed time in milliseconds if measured."""
        return self.elapsed_seconds * 1000.0 if self.elapsed_seconds is not None else None


@contextmanager
def measure_rtt() -> Generator[RTTTimer, None, None]:
    """Convenience context manager for one-off RTT measurements.

    Usage:
        with measure_rtt() as timer:
            session.query("READ?")
        rtt = timer.elapsed_seconds
    """
    timer = RTTTimer()
    with timer:
        yield timer
