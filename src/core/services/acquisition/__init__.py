"""Acquisition service package and acquisition-owned support code."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.services.acquisition.bench import run_bench

if TYPE_CHECKING:
    from src.core.services.acquisition.performance_monitor import PerformanceMonitor
    from src.core.services.acquisition.stream_publisher import ZmqDataStreamPublisher

__all__ = ["PerformanceMonitor", "ZmqDataStreamPublisher", "run_bench"]


def __getattr__(name: str) -> Any:
    if name == "PerformanceMonitor":
        from src.core.services.acquisition.performance_monitor import PerformanceMonitor

        return PerformanceMonitor
    if name == "ZmqDataStreamPublisher":
        from src.core.services.acquisition.stream_publisher import ZmqDataStreamPublisher

        return ZmqDataStreamPublisher
    if name == "run_bench":
        from src.core.services.acquisition.bench import run_bench

        return run_bench
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
