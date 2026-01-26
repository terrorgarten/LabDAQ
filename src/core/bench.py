from __future__ import annotations

import csv
import logging
import os
import threading
import time
import tracemalloc
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from src.core.acquisition.orchestrator import AcquisitionOrchestrator
from src.core.bus.local_bus import LocalBus
from src.core.config.loader import load_system_config
from src.core.models import SampleBatch


logger = logging.getLogger(__name__)


@dataclass
class RttStats:
    count: int = 0
    total_ms: float = 0.0
    max_ms: float = 0.0

    def add(self, rtt_ms: float) -> None:
        self.count += 1
        self.total_ms += rtt_ms
        if rtt_ms > self.max_ms:
            self.max_ms = rtt_ms

    @property
    def mean_ms(self) -> float | None:
        if self.count == 0:
            return None
        return self.total_ms / self.count


class BenchCollector:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._batches = 0
        self._rtt = RttStats()

    def on_message(self, topic: str, payload: Any) -> None:
        if not isinstance(payload, SampleBatch):
            return
        with self._lock:
            self._batches += 1
            if payload.rtt_ms is not None:
                self._rtt.add(float(payload.rtt_ms))

    def snapshot(self) -> tuple[int, RttStats]:
        with self._lock:
            # Return a copy to avoid races.
            rtt = RttStats(count=self._rtt.count, total_ms=self._rtt.total_ms, max_ms=self._rtt.max_ms)
            return self._batches, rtt


def _cpu_percent_of_one_core(prev_cpu_s: float, prev_wall_s: float, now_cpu_s: float, now_wall_s: float) -> float:
    wall = max(1e-9, now_wall_s - prev_wall_s)
    cpu = max(0.0, now_cpu_s - prev_cpu_s)
    return (cpu / wall) * 100.0


def run_bench(
    config_path: Path,
    *,
    duration_s: float = 60.0,
    interval_s: float = 1.0,
    out_csv: Optional[Path] = None,
    enable_tracemalloc: bool = False,
) -> None:
    """Run a time-bounded acquisition session and record lightweight performance metrics.

    Args:
        config_path: Path to system configuration file
        duration_s: How long to run the benchmark
        interval_s: Sampling interval for metrics
        out_csv: Optional path to write metrics CSV
        enable_tracemalloc: Enable Python memory profiling
    """

    cfg = load_system_config(config_path)
    bus = LocalBus()
    orchestrator = AcquisitionOrchestrator(cfg, bus)

    collector = BenchCollector()
    subscription = bus.subscribe("data.", collector.on_message)

    if enable_tracemalloc:
        tracemalloc.start()

    start_wall = time.time()
    start_cpu = time.process_time()
    last_wall = start_wall
    last_cpu = start_cpu
    last_batches = 0

    writer = None
    fh = None

    if out_csv is not None:
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        fh = out_csv.open("w", newline="", encoding="utf-8")
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "t_s",
                "published",
                "enqueued",
                "dropped",
                "subscribers",
                "batches_total",
                "batches_per_s",
                "rtt_mean_ms",
                "rtt_max_ms",
                "cpu_pct_1core",
                "cpu_pct_total",
                "threads",
                "tracemalloc_current_mb",
                "tracemalloc_peak_mb",
            ],
        )
        writer.writeheader()

    try:
        orchestrator.start()

        while True:
            now_wall = time.time()
            if now_wall - start_wall >= duration_s:
                break

            time.sleep(max(0.05, interval_s))

            now_wall = time.time()
            now_cpu = time.process_time()

            batches_total, rtt = collector.snapshot()
            bus_stats = bus.stats()

            cpu_pct_1 = _cpu_percent_of_one_core(last_cpu, last_wall, now_cpu, now_wall)
            cpu_pct_total = cpu_pct_1 / max(1, (os.cpu_count() or 1))

            batches_per_s = (batches_total - last_batches) / max(1e-9, now_wall - last_wall)
            last_batches = batches_total
            last_wall = now_wall
            last_cpu = now_cpu

            current_mb = peak_mb = None
            if enable_tracemalloc:
                current, peak = tracemalloc.get_traced_memory()
                current_mb = current / (1024 * 1024)
                peak_mb = peak / (1024 * 1024)

            row = {
                "t_s": round(now_wall - start_wall, 3),
                "published": bus_stats.published,
                "enqueued": bus_stats.enqueued,
                "dropped": bus_stats.dropped,
                "subscribers": bus_stats.subscriber_count,
                "batches_total": batches_total,
                "batches_per_s": round(batches_per_s, 3),
                "rtt_mean_ms": None if rtt.mean_ms is None else round(rtt.mean_ms, 3),
                "rtt_max_ms": round(rtt.max_ms, 3) if rtt.count else None,
                "cpu_pct_1core": round(cpu_pct_1, 2),
                "cpu_pct_total": round(cpu_pct_total, 2),
                "threads": threading.active_count(),
                "tracemalloc_current_mb": None if current_mb is None else round(current_mb, 2),
                "tracemalloc_peak_mb": None if peak_mb is None else round(peak_mb, 2),
            }

            if writer is not None:
                writer.writerow(row)

    except KeyboardInterrupt:
        pass
    finally:
        try:
            subscription.unsubscribe()
        except Exception as exc:
            logger.debug("Bench unsubscribe failed: %s", exc)

        try:
            orchestrator.stop()
        finally:
            bus.close()

        if fh is not None:
            fh.close()

        if enable_tracemalloc:
            tracemalloc.stop()
