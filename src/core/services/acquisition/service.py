from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

import pyvisa

from src.core.config.loader import load_system_config
from src.core.logging_config import clear_runtime_log_context, set_runtime_log_context
from src.core.services.acquisition.runtime import AcquisitionOrchestrator
from src.core.services.acquisition.runtime.bus import LocalBus
from src.core.services.common.contracts import ServiceIdentity, ServiceKind, ServiceState
from src.core.services.common.runtime import ManagedServiceRuntime, ServiceRunContext

logger = logging.getLogger(__name__)


def check_ni_visa_available() -> tuple[bool, str]:
    """Best-effort NI-VISA preflight for Windows deployments.

    By default, this performs a fast library-load check only.
    Set ``LABDAQ_VISA_PREFLIGHT_STRICT=1`` to also execute
    ``list_resources()`` (slower on some setups).
    """
    strict = os.getenv("LABDAQ_VISA_PREFLIGHT_STRICT", "0").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    started = time.perf_counter()
    try:
        rm = pyvisa.ResourceManager()
        try:
            if strict:
                rm.list_resources()
        finally:
            try:
                rm.close()
            except Exception:
                pass
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        mode = "strict" if strict else "fast"
        return True, f"ok:{mode}:{elapsed_ms:.1f}ms"
    except Exception as exc:
        return False, f"NI-VISA preflight failed: {exc}"

def _summarize_bus_subscribers(bus_stats: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    subscribers = list(getattr(bus_stats, "subscribers", ()) or ())
    details: list[dict[str, Any]] = []
    best_effort_dropped = 0
    reliable_blocked = 0
    hot_name = None
    hot_fill_pct = 0.0
    hot_dropped = 0
    hot_blocked = 0

    for sub in subscribers:
        capacity = max(1, int(getattr(sub, "queue_capacity", 0) or 0))
        queue_size = int(getattr(sub, "queue_size", 0) or 0)
        fill_pct = (float(queue_size) / float(capacity)) * 100.0 if capacity > 0 else 0.0
        dropped = int(getattr(sub, "dropped", 0) or 0)
        blocked_puts = int(getattr(sub, "blocked_puts", 0) or 0)
        drop_if_full = bool(getattr(sub, "drop_if_full", True))
        if drop_if_full:
            best_effort_dropped += dropped
        else:
            reliable_blocked += blocked_puts
        details.append(
            {
                "name": getattr(sub, "name", "unknown"),
                "drop_if_full": drop_if_full,
                "queue_size": queue_size,
                "queue_capacity": capacity,
                "queue_fill_pct": round(fill_pct, 2),
                "matched": int(getattr(sub, "matched", 0) or 0),
                "enqueued": int(getattr(sub, "enqueued", 0) or 0),
                "dropped": dropped,
                "blocked_puts": blocked_puts,
                "max_queue_depth": int(getattr(sub, "max_queue_depth", 0) or 0),
            }
        )
        if (
            fill_pct > hot_fill_pct
            or (fill_pct == hot_fill_pct and dropped > hot_dropped)
            or (fill_pct == hot_fill_pct and dropped == hot_dropped and blocked_puts > hot_blocked)
        ):
            hot_name = getattr(sub, "name", "unknown")
            hot_fill_pct = fill_pct
            hot_dropped = dropped
            hot_blocked = blocked_puts

    summary = {
        "best_effort_dropped_total": best_effort_dropped,
        "reliable_blocked_puts_total": reliable_blocked,
        "hot_subscriber": hot_name,
        "hot_queue_fill_pct": round(hot_fill_pct, 2),
        "hot_dropped": hot_dropped,
        "hot_blocked_puts": hot_blocked,
    }
    return summary, details


def _summarize_plugin_workers(plugin_stats: list[dict[str, object]]) -> dict[str, Any]:
    if not plugin_stats:
        return {
            "workers": 0,
            "buffered_batches": 0,
            "max_buffered_batches": 0,
            "total_processed": 0,
            "total_dropped": 0,
            "blocked_puts": 0,
        }
    return {
        "workers": len(plugin_stats),
        "buffered_batches": sum(int(item.get("buffered_batches", 0) or 0) for item in plugin_stats),
        "max_buffered_batches": max(
            int(item.get("max_buffered_batches", 0) or 0) for item in plugin_stats
        ),
        "total_processed": sum(int(item.get("total_processed", 0) or 0) for item in plugin_stats),
        "total_dropped": sum(int(item.get("total_dropped", 0) or 0) for item in plugin_stats),
        "blocked_puts": sum(int(item.get("blocked_puts", 0) or 0) for item in plugin_stats),
    }


def run_acquisition_service(
    *,
    config_path: str,
    stop_event: Any,
    run_context_fields: dict[str, Any],
    watchdog_endpoint: str | None = None,
    observability_endpoint: str | None = None,
    heartbeat_interval_s: float = 1.0,
) -> None:
    """Process entrypoint for acquisition owned by supervisor."""
    set_runtime_log_context(**run_context_fields)
    logger.info("Acquisition service starting with config: %s", config_path)

    bus = LocalBus()
    orchestrator = None
    started_monotonic = time.monotonic()
    runtime = ManagedServiceRuntime(
        identity=ServiceIdentity(
            kind=ServiceKind.ACQUISITION,
            instance_id="acquisition-main",
            display_name="Acquisition",
        ),
        run_context=ServiceRunContext.from_log_fields(run_context_fields),
        watchdog_endpoint=watchdog_endpoint,
        observability_endpoint=observability_endpoint,
        heartbeat_interval_s=heartbeat_interval_s,
    )
    try:
        cfg = load_system_config(Path(config_path))
        orchestrator = AcquisitionOrchestrator(cfg, bus)
        orchestrator.start()
        logger.info("Acquisition service started")
        runtime.publish_heartbeat(
            state=ServiceState.RUNNING,
            ready=True,
            status={"config_path": str(config_path)},
            metrics={},
            now_monotonic=started_monotonic,
        )

        while not stop_event.is_set():
            now_monotonic = time.monotonic()
            if runtime.heartbeat_due(now_monotonic=now_monotonic):
                bus_stats = bus.stats()
                device_summary: dict[str, int] = {}
                device_health: dict[str, dict[str, Any]] = {}
                publisher_stats: list[dict[str, Any]] = []
                plugin_stats: list[dict[str, Any]] = []
                if orchestrator is not None:
                    try:
                        device_summary = orchestrator.device_health_summary()
                        device_health = orchestrator.device_health_snapshot()
                        publisher_stats = list(orchestrator.publisher_stats())
                        plugin_stats = list(orchestrator.plugin_worker_stats())
                    except Exception as exc:
                        logger.debug("Failed collecting device health snapshot: %s", exc)
                bus_summary, bus_subscribers_detail = _summarize_bus_subscribers(bus_stats)
                plugin_summary = _summarize_plugin_workers(plugin_stats)
                runtime.publish_heartbeat(
                    state=ServiceState.RUNNING,
                    ready=True,
                    status={
                        "config_path": str(config_path),
                        "device_health_summary": device_summary,
                        "device_health": device_health,
                    },
                    metrics={
                        "progress_counter": int(bus_stats.reliable_published),
                        "bus_published": int(bus_stats.published),
                        "bus_reliable_published": int(bus_stats.reliable_published),
                        "bus_enqueued": int(bus_stats.enqueued),
                        "bus_dropped": int(bus_stats.dropped),
                        "bus_subscribers": int(bus_stats.subscriber_count),
                        "bus_subscriber_summary": bus_summary,
                        "bus_subscribers_detail": bus_subscribers_detail,
                        "publishers": publisher_stats,
                        "plugin_workers": plugin_stats,
                        "plugin_workers_summary": plugin_summary,
                    },
                    now_monotonic=now_monotonic,
                )
            time.sleep(0.2)
    except Exception as exc:
        runtime.publish_event(
            event="service_failed",
            severity="error",
            payload={"config_path": str(config_path), "error": str(exc)},
        )
        logger.exception("Acquisition service failed")
        raise
    finally:
        try:
            if orchestrator is not None:
                orchestrator.stop()
        except Exception:
            logger.exception("Failed stopping acquisition orchestrator")
        try:
            bus.close()
        except Exception:
            logger.exception("Failed closing local bus")
        runtime.publish_heartbeat(
            state=ServiceState.STOPPED,
            ready=False,
            status={"config_path": str(config_path)},
            metrics={},
        )
        runtime.close()
        clear_runtime_log_context()
        logger.info("Acquisition service stopped")
