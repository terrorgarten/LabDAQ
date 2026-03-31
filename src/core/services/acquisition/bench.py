from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional

from src.core.config.loader import load_system_config
from src.core.contracts import SampleBatch
from src.core.logging_config import clear_runtime_log_context, set_runtime_log_context
from src.core.runtime_context import RunContext
from src.core.services.acquisition.performance_monitor import PerformanceMonitor
from src.core.services.acquisition.runtime import AcquisitionOrchestrator
from src.core.services.acquisition.runtime.bus import LocalBus
from src.core.services.common.transport import DATA_TOPIC_PREFIX

logger = logging.getLogger(__name__)


def run_bench(
    config_path: Path,
    *,
    duration_s: float = 60.0,
    interval_s: float = 1.0,
    out_dir: Optional[Path] = None,
    enable_tracemalloc: bool = False,
) -> None:
    """Run a time-bounded acquisition session and record comprehensive performance metrics.

    Args:
        config_path: Path to system configuration file
        duration_s: How long to run the benchmark
        interval_s: Sampling interval for metrics
        out_dir: Directory for output CSV files (default: data/benchmarks)
        enable_tracemalloc: Enable Python memory profiling
    """

    run_context = RunContext.create(prefix="bench")
    set_runtime_log_context(**run_context.as_log_fields())
    logger.info(
        "Benchmark runtime context initialized (run_id=%s session_id=%s restart_attempt=%s)",
        run_context.run_id,
        run_context.session_id,
        run_context.restart_attempt,
    )

    if out_dir is None:
        out_dir = Path("data/benchmarks")

    cfg = load_system_config(config_path)
    bus = LocalBus()
    orchestrator = AcquisitionOrchestrator(cfg, bus)

    # Create performance monitor
    monitor = PerformanceMonitor(
        output_dir=out_dir,
        interval_s=interval_s,
        enable_tracemalloc=enable_tracemalloc,
        track_ui=cfg.ui.enabled,
    )

    # Subscribe to bus to collect batch metrics
    def on_batch(topic: str, batch: SampleBatch) -> None:
        monitor.record_batch(batch)

    subscription = bus.subscribe(DATA_TOPIC_PREFIX, on_batch)

    # Attach monitor to process-boundary publishers if they expose debug hooks.
    if hasattr(orchestrator, "_publishers"):
        for publisher in orchestrator._publishers:
            if hasattr(publisher, "set_performance_monitor"):
                publisher.set_performance_monitor(monitor)

    start_time = time.time()

    try:
        monitor.start()
        orchestrator.start()

        logger.info(f"Benchmark running for {duration_s}s...")
        logger.info(f"Metrics will be written to {out_dir}")

        while True:
            elapsed = time.time() - start_time
            if elapsed >= duration_s:
                break

            # Update bus stats
            monitor.update_bus_metrics(bus.stats())

            time.sleep(min(0.5, interval_s))

        logger.info("Benchmark complete")

    except KeyboardInterrupt:
        logger.info("Benchmark interrupted")
    finally:
        try:
            subscription.unsubscribe()
        except Exception as exc:
            logger.debug(f"Bench unsubscribe failed: {exc}")

        try:
            orchestrator.stop()
        finally:
            bus.close()

        monitor.stop()
        clear_runtime_log_context()
        logger.info("Benchmark stopped")
