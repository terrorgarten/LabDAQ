"""Performance monitoring and statistics collection for acquisition benchmarks.

Collects comprehensive metrics including:
- Bus/IPC statistics (throughput, queue depths, drops)
- Live-plot consumer performance (update rates, lag, memory)
- Acquisition performance (sample rates, RTT)
- System resources (CPU, memory, threads)

Metrics are written to CSV files for post-run analysis and plotting.
"""

from __future__ import annotations

import csv
import logging
import threading
import time
import tracemalloc
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import psutil

logger = logging.getLogger(__name__)


@dataclass
class BusMetrics:
    """Metrics from the message bus."""

    published: int = 0
    reliable_published: int = 0
    enqueued: int = 0
    dropped: int = 0
    subscriber_count: int = 0


@dataclass
class UIMetrics:
    """Metrics from live-plot consumers (if available)."""

    queue_size: int = 0
    queue_max: int = 0
    updates_sent: int = 0
    updates_dropped: int = 0
    incremental_updates: int = 0
    full_updates: int = 0
    bytes_sent: int = 0
    lag_seconds: float = 0.0
    last_update_timestamp: float = 0.0


@dataclass
class AcquisitionMetrics:
    """Metrics from data acquisition."""

    batches_received: int = 0
    samples_received: int = 0
    rtt_mean_ms: Optional[float] = None
    rtt_max_ms: Optional[float] = None
    rtt_min_ms: Optional[float] = None


@dataclass
class SystemMetrics:
    """System resource metrics."""

    cpu_percent: float = 0.0
    memory_rss_mb: float = 0.0
    memory_vms_mb: float = 0.0
    threads: int = 0
    open_files: int = 0


@dataclass
class PerformanceSnapshot:
    """Complete performance snapshot at a point in time."""

    timestamp: float
    elapsed_s: float
    bus: BusMetrics = field(default_factory=BusMetrics)
    ui: UIMetrics = field(default_factory=UIMetrics)
    acquisition: AcquisitionMetrics = field(default_factory=AcquisitionMetrics)
    system: SystemMetrics = field(default_factory=SystemMetrics)
    tracemalloc_current_mb: Optional[float] = None
    tracemalloc_peak_mb: Optional[float] = None


class PerformanceMonitor:
    """Collects and logs performance metrics during acquisition."""

    def __init__(
        self,
        output_dir: Path,
        interval_s: float = 1.0,
        enable_tracemalloc: bool = False,
        track_ui: bool = True,
    ):
        """Initialize performance monitor.

        Args:
            output_dir: Directory for output CSV files
            interval_s: Sampling interval in seconds
            enable_tracemalloc: Enable Python memory profiling
            track_ui: Track live-plot metrics when available
        """
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.interval_s = interval_s
        self.enable_tracemalloc = enable_tracemalloc
        self.track_ui = track_ui

        # Metrics collection
        self._lock = threading.Lock()
        self._bus_metrics = BusMetrics()
        self._ui_metrics = UIMetrics()
        self._acq_metrics = AcquisitionMetrics()

        # RTT tracking
        self._rtt_samples: list[float] = []

        # Monitoring thread
        self._monitor_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._start_time: Optional[float] = None

        # Process for system metrics
        self._process = psutil.Process()

        # CSV writer
        self._csv_file: Optional[Any] = None
        self._csv_writer: Optional[csv.DictWriter] = None

    def start(self) -> None:
        """Start monitoring."""
        if self._monitor_thread and self._monitor_thread.is_alive():
            logger.warning("Monitor already running")
            return

        self._start_time = time.time()

        if self.enable_tracemalloc:
            tracemalloc.start()

        # Open CSV file
        timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = self.output_dir / f"performance_{timestamp_str}.csv"
        self._csv_file = open(csv_path, "w", newline="", encoding="utf-8")

        fieldnames = [
            # Time
            "timestamp",
            "elapsed_s",
            # Bus/IPC
            "bus_published",
            "bus_reliable_published",
            "bus_enqueued",
            "bus_dropped",
            "bus_subscribers",
            "bus_throughput_msg_s",
            # UI
            "ui_queue_size",
            "ui_queue_max",
            "ui_updates_sent",
            "ui_updates_dropped",
            "ui_incremental_updates",
            "ui_full_updates",
            "ui_bytes_sent",
            "ui_lag_s",
            "ui_update_rate_hz",
            # Acquisition
            "acq_batches",
            "acq_samples",
            "acq_batch_rate_hz",
            "acq_rtt_mean_ms",
            "acq_rtt_max_ms",
            "acq_rtt_min_ms",
            # System
            "sys_cpu_percent",
            "sys_memory_rss_mb",
            "sys_memory_vms_mb",
            "sys_threads",
            "sys_open_files",
            "tracemalloc_current_mb",
            "tracemalloc_peak_mb",
        ]

        self._csv_writer = csv.DictWriter(self._csv_file, fieldnames=fieldnames)
        self._csv_writer.writeheader()
        self._csv_file.flush()

        # Start monitoring thread
        self._stop_event.clear()
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop, name="performance-monitor", daemon=True
        )
        self._monitor_thread.start()

        logger.info(f"Performance monitoring started: {csv_path}")

    def stop(self) -> None:
        """Stop monitoring."""
        self._stop_event.set()

        if self._monitor_thread and self._monitor_thread.is_alive():
            self._monitor_thread.join(timeout=5.0)

        if self._csv_file:
            self._csv_file.close()
            self._csv_file = None

        if self.enable_tracemalloc:
            tracemalloc.stop()

        logger.info("Performance monitoring stopped")

    def update_bus_metrics(self, stats: Any) -> None:
        """Update bus metrics from bus.stats()."""
        with self._lock:
            self._bus_metrics.published = stats.published
            self._bus_metrics.reliable_published = getattr(
                stats, "reliable_published", stats.published
            )
            self._bus_metrics.enqueued = stats.enqueued
            self._bus_metrics.dropped = stats.dropped
            self._bus_metrics.subscriber_count = stats.subscriber_count

    def update_ui_metrics(
        self,
        queue_size: int = 0,
        queue_max: int = 0,
        updates_sent: int = 0,
        updates_dropped: int = 0,
        incremental_updates: int = 0,
        full_updates: int = 0,
        bytes_sent: int = 0,
        lag_seconds: float = 0.0,
    ) -> None:
        """Update live-plot metrics."""
        with self._lock:
            self._ui_metrics.queue_size = queue_size
            self._ui_metrics.queue_max = queue_max
            self._ui_metrics.updates_sent = updates_sent
            self._ui_metrics.updates_dropped = updates_dropped
            self._ui_metrics.incremental_updates = incremental_updates
            self._ui_metrics.full_updates = full_updates
            self._ui_metrics.bytes_sent = bytes_sent
            self._ui_metrics.lag_seconds = lag_seconds
            self._ui_metrics.last_update_timestamp = time.time()

    def record_batch(self, batch: Any) -> None:
        """Record a received batch (called from bus subscriber)."""
        with self._lock:
            self._acq_metrics.batches_received += 1
            if hasattr(batch, "values"):
                self._acq_metrics.samples_received += len(batch.values)
            if hasattr(batch, "rtt_ms") and batch.rtt_ms is not None:
                self._rtt_samples.append(float(batch.rtt_ms))

    def _collect_system_metrics(self) -> SystemMetrics:
        """Collect current system metrics."""
        try:
            cpu_percent = self._process.cpu_percent()
            mem_info = self._process.memory_info()
            threads = threading.active_count()

            try:
                open_files = len(self._process.open_files())
            except (psutil.AccessDenied, AttributeError):
                open_files = 0

            return SystemMetrics(
                cpu_percent=cpu_percent,
                memory_rss_mb=mem_info.rss / (1024 * 1024),
                memory_vms_mb=mem_info.vms / (1024 * 1024),
                threads=threads,
                open_files=open_files,
            )
        except Exception as e:
            logger.warning(f"Failed to collect system metrics: {e}")
            return SystemMetrics()

    def _monitor_loop(self) -> None:
        """Main monitoring loop."""
        last_snapshot_time = time.time()
        last_bus_published = 0
        last_acq_batches = 0
        last_ui_updates = 0

        while not self._stop_event.is_set():
            time.sleep(self.interval_s)

            now = time.time()
            elapsed = now - self._start_time if self._start_time else 0.0
            delta_t = now - last_snapshot_time

            # Collect metrics
            with self._lock:
                bus = BusMetrics(
                    published=self._bus_metrics.published,
                    reliable_published=self._bus_metrics.reliable_published,
                    enqueued=self._bus_metrics.enqueued,
                    dropped=self._bus_metrics.dropped,
                    subscriber_count=self._bus_metrics.subscriber_count,
                )

                ui = UIMetrics(
                    queue_size=self._ui_metrics.queue_size,
                    queue_max=self._ui_metrics.queue_max,
                    updates_sent=self._ui_metrics.updates_sent,
                    updates_dropped=self._ui_metrics.updates_dropped,
                    incremental_updates=self._ui_metrics.incremental_updates,
                    full_updates=self._ui_metrics.full_updates,
                    bytes_sent=self._ui_metrics.bytes_sent,
                    lag_seconds=self._ui_metrics.lag_seconds,
                )

                acq = AcquisitionMetrics(
                    batches_received=self._acq_metrics.batches_received,
                    samples_received=self._acq_metrics.samples_received,
                )

                # Calculate RTT stats
                if self._rtt_samples:
                    acq.rtt_mean_ms = sum(self._rtt_samples) / len(self._rtt_samples)
                    acq.rtt_max_ms = max(self._rtt_samples)
                    acq.rtt_min_ms = min(self._rtt_samples)
                    self._rtt_samples.clear()

            sys_metrics = self._collect_system_metrics()

            # Calculate rates
            bus_throughput = (bus.published - last_bus_published) / delta_t if delta_t > 0 else 0
            acq_batch_rate = (
                (acq.batches_received - last_acq_batches) / delta_t if delta_t > 0 else 0
            )
            ui_update_rate = (ui.updates_sent - last_ui_updates) / delta_t if delta_t > 0 else 0

            # Tracemalloc
            tracemalloc_current_mb = None
            tracemalloc_peak_mb = None
            if self.enable_tracemalloc:
                current, peak = tracemalloc.get_traced_memory()
                tracemalloc_current_mb = current / (1024 * 1024)
                tracemalloc_peak_mb = peak / (1024 * 1024)

            # Write to CSV
            if self._csv_writer:
                row = {
                    "timestamp": now,
                    "elapsed_s": round(elapsed, 3),
                    # Bus
                    "bus_published": bus.published,
                    "bus_reliable_published": bus.reliable_published,
                    "bus_enqueued": bus.enqueued,
                    "bus_dropped": bus.dropped,
                    "bus_subscribers": bus.subscriber_count,
                    "bus_throughput_msg_s": round(bus_throughput, 2),
                    # UI
                    "ui_queue_size": ui.queue_size,
                    "ui_queue_max": ui.queue_max,
                    "ui_updates_sent": ui.updates_sent,
                    "ui_updates_dropped": ui.updates_dropped,
                    "ui_incremental_updates": ui.incremental_updates,
                    "ui_full_updates": ui.full_updates,
                    "ui_bytes_sent": ui.bytes_sent,
                    "ui_lag_s": round(ui.lag_seconds, 3),
                    "ui_update_rate_hz": round(ui_update_rate, 2),
                    # Acquisition
                    "acq_batches": acq.batches_received,
                    "acq_samples": acq.samples_received,
                    "acq_batch_rate_hz": round(acq_batch_rate, 2),
                    "acq_rtt_mean_ms": round(acq.rtt_mean_ms, 3) if acq.rtt_mean_ms else None,
                    "acq_rtt_max_ms": round(acq.rtt_max_ms, 3) if acq.rtt_max_ms else None,
                    "acq_rtt_min_ms": round(acq.rtt_min_ms, 3) if acq.rtt_min_ms else None,
                    # System
                    "sys_cpu_percent": round(sys_metrics.cpu_percent, 2),
                    "sys_memory_rss_mb": round(sys_metrics.memory_rss_mb, 2),
                    "sys_memory_vms_mb": round(sys_metrics.memory_vms_mb, 2),
                    "sys_threads": sys_metrics.threads,
                    "sys_open_files": sys_metrics.open_files,
                    "tracemalloc_current_mb": round(tracemalloc_current_mb, 2)
                    if tracemalloc_current_mb
                    else None,
                    "tracemalloc_peak_mb": round(tracemalloc_peak_mb, 2)
                    if tracemalloc_peak_mb
                    else None,
                }

                self._csv_writer.writerow(row)
                self._csv_file.flush()

            # Update last values
            last_snapshot_time = now
            last_bus_published = bus.published
            last_acq_batches = acq.batches_received
            last_ui_updates = ui.updates_sent
