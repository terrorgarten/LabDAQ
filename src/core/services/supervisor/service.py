from __future__ import annotations

import csv
import json
import logging
import multiprocessing as mp
import os
import socket
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.core.config.loader import load_system_config
from src.core.output_paths import resolve_metrics_dir
from src.core.runtime_context import RunContext
from src.core.services.acquisition.runtime import run_startup_preflight
from src.core.services.acquisition.service import (
    check_ni_visa_available,
    run_acquisition_service,
)
from src.core.services.common.contracts import (
    SERVICE_OBSERVABILITY_ENDPOINT,
    SERVICE_OBSERVABILITY_INGEST_ENDPOINT,
    SERVICE_WATCHDOG_ENDPOINT,
    SUPERVISOR_STATUS_SCHEMA_VERSION,
    ServiceEvent,
    ServiceHeartbeat,
    ServiceIdentity,
    ServiceKind,
    ServiceState,
)
from src.core.services.common.process_launch import spawn_detached_command
from src.core.services.common.protocol import (
    COMMAND_PING,
    COMMAND_PSU_CONTROL,
    COMMAND_RESTART_UI,
    COMMAND_SHUTDOWN_SUPERVISOR,
    COMMAND_START_PSU,
    COMMAND_START_RUN,
    COMMAND_STATUS,
    COMMAND_STOP_PSU,
    COMMAND_STOP_RUN,
    COMMAND_TEST_PSU_CONNECTION,
    COMMAND_UI_LEASE,
    CONTROL_ENDPOINT,
    build_labdaq_command,
    current_runtime_metadata,
)
from src.core.services.common.status_publisher import (
    ServiceObservabilityPublisher,
    SupervisorObservabilityBroker,
    SupervisorWatchdogCollector,
)
from src.core.services.common.status_subscriber import ServiceStatusSubscriber
from src.core.services.live_plot.service import run_live_plot_service
from src.core.services.psu.contracts import (
    PSU_SIMULATED_SIGNAL_ID,
    PsuControlCommand,
    PsuSessionRequest,
    normalize_psu_devices_payload,
)
from src.core.services.psu.devices import probe_psu_devices
from src.core.services.psu.service import run_psu_service
from src.core.services.recorder.service import run_recorder_service
from src.core.services.supervisor.notifications import (
    EVENT_ACQUISITION_ERROR,
    EVENT_ACQUISITION_HALTED,
    EVENT_DEVICE_STOPPED_RESPONDING,
    EVENT_DEVICE_UNABLE_TO_RESTART,
    NotificationManager,
    build_notification_manager,
)
from src.core.services.supervisor.watchdog_policy import (
    WatchdogThresholds,
    evaluate_health,
)
from src.drivers.session.factory import device_uses_visa

logger = logging.getLogger(__name__)


def _run_psu_service_entry(
    *,
    crash_report_path: str | None = None,
    **kwargs: Any,
) -> None:
    try:
        run_psu_service(**kwargs)
    except Exception:
        if crash_report_path:
            try:
                report_path = Path(crash_report_path)
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(traceback.format_exc(), encoding="utf-8")
            except Exception:
                pass
        raise SystemExit(1) from None


def _read_positive_float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("Invalid %s=%r; using default %.3f", name, raw, default)
        return default
    if value <= 0:
        logger.warning("Non-positive %s=%.3f; using default %.3f", name, value, default)
        return default
    return value


def _read_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return bool(default)
    normalized = str(raw).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    logger.warning("Invalid %s=%r; using default %s", name, raw, default)
    return bool(default)


UI_LEASE_TIMEOUT_S = 15.0
ACQ_RESTART_MAX = 5
ACQ_RESTART_WINDOW_S = 600.0
UI_RESTART_MAX = 10
UI_RESTART_WINDOW_S = 300.0
RESTART_BACKOFF_CAP_S = 60.0
ACQ_RESTART_DELAY_SCHEDULE = (20.0, 30.0, 40.0, 50.0, 60.0)
LIVE_PLOT_RESTART_MAX = 5
LIVE_PLOT_RESTART_WINDOW_S = 300.0
LIVE_PLOT_RESTART_DELAY_SCHEDULE = (2.0, 5.0, 10.0, 20.0, 30.0)
HEARTBEAT_TIMEOUT_S = 10.0
PROGRESS_TIMEOUT_S = 20.0
ACQ_STARTUP_HEARTBEAT_GRACE_S = _read_positive_float_env(
    "LABDAQ_ACQ_STARTUP_HEARTBEAT_GRACE_S",
    90.0,
)
ACQ_START_READY_TIMEOUT_S = _read_positive_float_env(
    "LABDAQ_ACQ_START_READY_TIMEOUT_S",
    45.0,
)
METRICS_SAMPLING_INTERVAL_S = 1.0
STARTUP_PREFLIGHT_ENABLED = _read_bool_env("LABDAQ_STARTUP_PREFLIGHT", True)

try:
    import psutil  # type: ignore
except Exception:  # pragma: no cover - optional at runtime
    psutil = None  # type: ignore[assignment]


@dataclass
class RestartBudget:
    max_attempts: int
    window_s: float
    attempts: deque[float]

    @classmethod
    def create(cls, max_attempts: int, window_s: float) -> "RestartBudget":
        return cls(max_attempts=max_attempts, window_s=window_s, attempts=deque())

    def can_attempt(self, now_s: float) -> bool:
        self._prune(now_s)
        return len(self.attempts) < self.max_attempts

    def record(self, now_s: float) -> None:
        self._prune(now_s)
        self.attempts.append(now_s)

    def _prune(self, now_s: float) -> None:
        cutoff = now_s - self.window_s
        while self.attempts and self.attempts[0] < cutoff:
            self.attempts.popleft()


def _acq_restart_delay_s(next_attempt_number: int) -> float:
    """Return staged cooldown before the next acquisition restart attempt."""
    idx = max(0, min(len(ACQ_RESTART_DELAY_SCHEDULE) - 1, int(next_attempt_number) - 1))
    return float(ACQ_RESTART_DELAY_SCHEDULE[idx])


def _live_plot_restart_delay_s(next_attempt_number: int) -> float:
    idx = max(0, min(len(LIVE_PLOT_RESTART_DELAY_SCHEDULE) - 1, int(next_attempt_number) - 1))
    return float(LIVE_PLOT_RESTART_DELAY_SCHEDULE[idx])


def _stream_topology_error(config: Any) -> str | None:
    stream_enabled = bool(getattr(getattr(config, "stream", None), "enabled", False))
    csv_enabled = bool(getattr(getattr(config, "csv_sink", None), "enabled", False))
    ui_enabled = bool(getattr(getattr(config, "ui", None), "enabled", False))
    if csv_enabled and not stream_enabled:
        return "stream_required_for_recorder"
    if ui_enabled and not stream_enabled:
        return "stream_required_for_live_plot"
    return None


def _build_live_plot_specs(config_path: str, config: Any) -> list[dict[str, Any]]:
    ui_cfg = getattr(config, "ui", None)
    if ui_cfg is None or not bool(getattr(ui_cfg, "enabled", False)):
        return []
    groups = list(getattr(ui_cfg, "groups", []) or [])
    specs: list[dict[str, Any]] = []
    if groups:
        for group in groups:
            if not bool(getattr(group, "enabled", True)):
                continue
            group_id = str(getattr(group, "id", "") or "").strip()
            if not group_id:
                continue
            specs.append(
                {
                    "group_id": group_id,
                    "group_arg": group_id,
                    "name": str(getattr(group, "name", group_id)),
                }
            )
        return specs
    return [
        {
            "group_id": "default",
            "group_arg": None,
            "name": "default",
        }
    ]


def _to_service_state(raw: str | None, *, default: ServiceState = ServiceState.IDLE) -> ServiceState:
    normalized = str(raw or "").strip().lower()
    mapping = {
        "disabled": ServiceState.DISABLED,
        "idle": ServiceState.IDLE,
        "starting": ServiceState.STARTING,
        "running": ServiceState.RUNNING,
        "connected": ServiceState.RUNNING,
        "detached": ServiceState.IDLE,
        "awaiting_lease": ServiceState.STARTING,
        "recovering": ServiceState.DEGRADED,
        "unavailable": ServiceState.FAILED,
        "degraded": ServiceState.DEGRADED,
        "stopping": ServiceState.STOPPING,
        "stopped": ServiceState.STOPPED,
        "failed": ServiceState.FAILED,
        "restarting": ServiceState.DEGRADED,
    }
    return mapping.get(normalized, default)


def _parse_service_heartbeat(raw: Any) -> ServiceHeartbeat | None:
    if not isinstance(raw, dict):
        return None
    identity_raw = raw.get("identity")
    if not isinstance(identity_raw, dict):
        return None
    try:
        return ServiceHeartbeat.from_payload(raw)
    except Exception:
        logger.debug("Failed parsing service heartbeat payload", exc_info=True)
        return None


def _parse_service_event(raw: Any) -> ServiceEvent | None:
    if not isinstance(raw, dict):
        return None
    identity_raw = raw.get("identity")
    if not isinstance(identity_raw, dict):
        return None
    try:
        return ServiceEvent.from_payload(raw)
    except Exception:
        logger.debug("Failed parsing service event payload", exc_info=True)
        return None


class RunMetricsCsvWriter:
    def __init__(self, *, run_id: str, base_dir: Path | None = None) -> None:
        self.run_id = run_id
        root = base_dir or (Path("data") / "metrics")
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        self.path = root / f"{stamp}_{run_id}_supervisor_metrics.csv"
        self._fh = open(self.path, "w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(
            self._fh,
            fieldnames=[
                "timestamp_utc",
                "run_id",
                "restart_attempt",
                "acq_state",
                "acq_alive",
                "acq_pid",
                "acq_failure_reason",
                "acq_watchdog_heartbeat_age_s",
                "acq_watchdog_progress_age_s",
                "acq_bus_published",
                "acq_bus_reliable_published",
                "acq_bus_enqueued",
                "acq_bus_dropped",
                "acq_bus_subscribers",
                "acq_bus_hot_subscriber",
                "acq_bus_hot_queue_fill_pct",
                "acq_bus_best_effort_dropped_total",
                "acq_bus_reliable_blocked_puts_total",
                "acq_heartbeat_drop_count",
                "acq_plugin_workers",
                "acq_plugin_buffered_batches",
                "acq_plugin_blocked_puts",
                "acq_plugin_total_processed",
                "acq_plugin_total_dropped",
                "acq_devices_total",
                "acq_devices_healthy",
                "acq_devices_degraded",
                "acq_devices_restarting",
                "acq_devices_unavailable",
                "acq_restart_cooldown_remaining_s",
                "recorder_rows_written",
                "recorder_buffered_batches",
                "recorder_last_flush_age_s",
                "recorder_flush_count",
                "recorder_fsync_count",
                "recorder_write_errors",
                "supervisor_cpu_pct",
                "supervisor_rss_mb",
                "acq_cpu_pct",
                "acq_rss_mb",
                "ui_cpu_pct",
                "ui_rss_mb",
                "ui_state",
                "ui_pid",
            ],
        )
        self._writer.writeheader()
        self._fh.flush()

    def write_row(self, row: dict[str, Any]) -> None:
        self._writer.writerow(row)
        self._fh.flush()

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass


class RunEventJsonlWriter:
    def __init__(self, *, run_id: str, base_dir: Path | None = None) -> None:
        self.run_id = run_id
        root = base_dir or (Path("data") / "metrics")
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        self.path = root / f"{stamp}_{run_id}_supervisor_events.jsonl"
        self._fh = open(self.path, "a", encoding="utf-8")

    def write_event(self, event: str, payload: dict[str, Any]) -> None:
        row = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "event": str(event),
            "run_id": self.run_id,
        }
        row.update(payload)
        self._fh.write(json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n")
        self._fh.flush()

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass


class SupervisorRuntime:
    def __init__(
        self,
        *,
        control_endpoint: str = CONTROL_ENDPOINT,
        observability_endpoint: str = SERVICE_OBSERVABILITY_ENDPOINT,
        observability_ingest_endpoint: str = SERVICE_OBSERVABILITY_INGEST_ENDPOINT,
        watchdog_endpoint: str = SERVICE_WATCHDOG_ENDPOINT,
    ) -> None:
        self._lock = threading.RLock()
        self._shutdown = threading.Event()
        self._control_endpoint = str(control_endpoint)
        self._observability_endpoint = str(observability_endpoint)
        self._observability_ingest_endpoint = str(observability_ingest_endpoint)
        self._watchdog_endpoint = str(watchdog_endpoint)
        self._watchdog_thresholds = WatchdogThresholds(
            heartbeat_timeout_s=HEARTBEAT_TIMEOUT_S,
            progress_timeout_s=PROGRESS_TIMEOUT_S,
        )
        self._started_at = time.time()

        self._run_context: RunContext | None = None
        self._run_started_at: float | None = None
        self._config_path: str | None = None
        self._metrics_base_dir: Path | None = None

        self._acq_process: mp.Process | None = None
        self._acq_stop_event: mp.Event | None = None
        self._acq_state = "idle"
        self._acq_failure_reason: str | None = None
        self._acq_restart_budget = RestartBudget.create(ACQ_RESTART_MAX, ACQ_RESTART_WINDOW_S)
        self._acq_consecutive_restart_failures = 0
        self._acq_next_restart_allowed_s = 0.0
        self._acq_last_heartbeat: dict[str, Any] | None = None
        self._acq_last_heartbeat_s: float | None = None
        self._acq_last_progress_s: float | None = None
        self._acq_last_progress_value: int | None = None
        self._acq_heartbeat_drop_count = 0
        self._acq_device_health_summary: dict[str, int] = {}
        self._acq_device_health: dict[str, dict[str, Any]] = {}
        self._acq_device_state_cache: dict[str, str] = {}
        self._acq_watchdog_armed = False
        self._acq_launch_started_s: float | None = None

        self._recorder_process: mp.Process | None = None
        self._recorder_stop_event: mp.Event | None = None
        self._recorder_state = "disabled"
        self._recorder_failure_reason: str | None = None
        self._recorder_last_heartbeat: dict[str, Any] | None = None
        self._recorder_last_heartbeat_s: float | None = None
        self._recorder_heartbeat_drop_count = 0
        self._recorder_output_path: str | None = None

        self._live_plot_specs: list[dict[str, Any]] = []
        self._live_plot_processes: list[dict[str, Any]] = []

        self._psu_process: mp.Process | None = None
        self._psu_stop_event: mp.Event | None = None
        self._psu_command_queue: Any | None = None
        self._psu_state = "disabled"
        self._psu_failure_reason: str | None = None
        self._psu_last_heartbeat: dict[str, Any] | None = None
        self._psu_last_heartbeat_s: float | None = None
        self._psu_heartbeat_drop_count = 0
        self._psu_session_request: dict[str, Any] | None = None
        self._psu_crash_report_path: str | None = None

        self._ui_pid: int | None = None
        self._ui_command: list[str] = build_labdaq_command("gui")
        self._ui_lease_enabled = False
        self._ui_last_lease_s: float | None = None
        self._ui_state = "idle"
        self._ui_restart_budget = RestartBudget.create(UI_RESTART_MAX, UI_RESTART_WINDOW_S)
        self._ui_consecutive_restart_failures = 0
        self._ui_next_restart_allowed_s = 0.0

        self._metrics_writer: RunMetricsCsvWriter | None = None
        self._event_writer: RunEventJsonlWriter | None = None
        self._last_metrics_write_s = 0.0
        self._observability_broker = SupervisorObservabilityBroker(
            ingress_endpoint=self._observability_ingest_endpoint,
            egress_endpoint=self._observability_endpoint,
        )
        self._observability_publisher = ServiceObservabilityPublisher(
            endpoint=self._observability_ingest_endpoint
        )
        self._watchdog_collector = SupervisorWatchdogCollector(
            endpoint=self._watchdog_endpoint,
            callback=self._handle_watchdog_heartbeat,
        )
        self._observability_subscriber = ServiceStatusSubscriber(
            endpoint=self._observability_endpoint,
            queue_size=1024,
            subscribe_status=False,
            subscribe_events=True,
            latest_only=False,
        )
        self._ps_supervisor = psutil.Process(os.getpid()) if psutil is not None else None
        self._notification_manager: NotificationManager | None = None
        self._device_fault_alert_open: set[str] = set()
        self._started = False

        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            name="supervisor-monitor",
            daemon=True,
        )

    def start(self) -> None:
        if self._started:
            return
        self._observability_broker.start()
        self._observability_publisher.start()
        self._watchdog_collector.start()
        self._observability_subscriber.start()
        self._monitor_thread.start()
        self._started = True
        logger.info("Supervisor runtime started control=%s", self._control_endpoint)

    def shutdown(self) -> None:
        if not self._started and self._shutdown.is_set():
            return
        with self._lock:
            self._shutdown.set()
            self._stop_acquisition_locked(reason="supervisor_shutdown")
            self._close_metrics_writer_locked()
            self._close_notifications_locked()
        self._observability_subscriber.stop()
        self._watchdog_collector.close()
        self._observability_publisher.close()
        self._observability_broker.close()
        self._started = False
        logger.info("Supervisor runtime shutdown complete")

    def handle_command(self, command: str, payload: dict[str, Any]) -> dict[str, Any]:
        if command != COMMAND_SHUTDOWN_SUPERVISOR and not self._started:
            self.start()
        try:
            if command == COMMAND_PING:
                return {"ok": True, "result": "pong", "status": self.status_snapshot()}
            if command == COMMAND_STATUS:
                return {"ok": True, "status": self.status_snapshot()}
            if command == COMMAND_START_RUN:
                return self._handle_start_run(payload)
            if command == COMMAND_STOP_RUN:
                return self._handle_stop_run(payload)
            if command == COMMAND_UI_LEASE:
                return self._handle_ui_lease(payload)
            if command == COMMAND_RESTART_UI:
                return self._handle_restart_ui(payload)
            if command == COMMAND_START_PSU:
                return self._handle_start_psu(payload)
            if command == COMMAND_STOP_PSU:
                return self._handle_stop_psu(payload)
            if command == COMMAND_PSU_CONTROL:
                return self._handle_psu_control(payload)
            if command == COMMAND_TEST_PSU_CONNECTION:
                return self._handle_test_psu_connection(payload)
            if command == COMMAND_SHUTDOWN_SUPERVISOR:
                self.shutdown()
                return {"ok": True, "result": "supervisor_stopping"}
            return {"ok": False, "error": f"unknown_command:{command}"}
        except Exception as exc:
            logger.exception("Supervisor command failed: %s", command)
            return {"ok": False, "error": str(exc)}

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            now_s = time.time()
            runtime_payload = current_runtime_metadata()
            service_payloads = [
                item.to_payload() for item in self._build_services_locked(now_s=now_s)
            ]
            services_by_kind = self._services_by_kind_payloads_locked(service_payloads)
            acq_alive = bool(self._acq_process and self._acq_process.is_alive())
            heartbeat_age_s = (
                (now_s - self._acq_last_heartbeat_s)
                if self._acq_last_heartbeat_s is not None
                else None
            )
            progress_age_s = (
                (now_s - self._acq_last_progress_s)
                if self._acq_last_progress_s is not None
                else None
            )
            hb = self._acq_last_heartbeat or {}
            recorder_alive = bool(self._recorder_process and self._recorder_process.is_alive())
            recorder_heartbeat_age_s = (
                (now_s - self._recorder_last_heartbeat_s)
                if self._recorder_last_heartbeat_s is not None
                else None
            )
            live_plot_services = self._live_plot_snapshots_locked(now_s=now_s)
            run_payload = self._run_payload_locked(now_s=now_s)
            ui_payload = self._ui_payload_locked(now_s=now_s)
            observability_payload = {
                "endpoint": self._observability_endpoint,
                "ingest_endpoint": self._observability_ingest_endpoint,
                "watchdog_endpoint": self._watchdog_endpoint,
                "control_endpoint": self._control_endpoint,
                "metrics_csv_path": str(self._metrics_writer.path) if self._metrics_writer else None,
                "events_jsonl_path": str(self._event_writer.path) if self._event_writer else None,
            }
            legacy_payload = {
                "acq_state": self._acq_state,
                "acq_alive": acq_alive,
                "acq_pid": self._acq_process.pid if self._acq_process else None,
                "acq_failure_reason": self._acq_failure_reason,
                "run_id": run_payload["run_id"],
                "session_id": run_payload["session_id"],
                "restart_attempt": run_payload["restart_attempt"],
                "config_path": run_payload["config_path"],
                "run_uptime_s": run_payload["run_uptime_s"],
                "acq_last_heartbeat_age_s": heartbeat_age_s,
                "acq_last_progress_age_s": progress_age_s,
                "acq_watchdog_armed": self._acq_watchdog_armed,
                "acq_startup_age_s": (
                    (now_s - self._acq_launch_started_s)
                    if self._acq_launch_started_s is not None
                    else None
                ),
                "acq_startup_grace_s": ACQ_STARTUP_HEARTBEAT_GRACE_S,
                "acq_bus_published": hb.get("bus_published"),
                "acq_bus_reliable_published": hb.get("bus_reliable_published"),
                "acq_bus_enqueued": hb.get("bus_enqueued"),
                "acq_bus_dropped": hb.get("bus_dropped"),
                "acq_bus_subscribers": hb.get("bus_subscribers"),
                "acq_bus_subscriber_summary": dict(hb.get("bus_subscriber_summary") or {}),
                "acq_bus_subscribers_detail": list(hb.get("bus_subscribers_detail") or []),
                "acq_heartbeat_drop_count": self._acq_heartbeat_drop_count,
                "acq_publishers": list(hb.get("publishers") or []),
                "acq_plugin_workers_summary": dict(hb.get("plugin_workers_summary") or {}),
                "acq_plugin_workers": list(hb.get("plugin_workers") or []),
                "acq_device_health_summary": dict(self._acq_device_health_summary),
                "acq_device_health": dict(self._acq_device_health),
                "watchdog_heartbeat_timeout_s": self._watchdog_thresholds.heartbeat_timeout_s,
                "watchdog_progress_timeout_s": self._watchdog_thresholds.progress_timeout_s,
                "ui_state": ui_payload["state"],
                "ui_lease_enabled": ui_payload["lease_enabled"],
                "ui_pid": ui_payload["pid"],
                "ui_last_lease_age_s": ui_payload["last_lease_age_s"],
                "ui_restart_attempts_window": len(self._ui_restart_budget.attempts),
                "acq_restart_attempts_window": len(self._acq_restart_budget.attempts),
                "acq_restart_cooldown_remaining_s": (
                    max(0.0, self._acq_next_restart_allowed_s - now_s)
                    if self._acq_next_restart_allowed_s > 0
                    else 0.0
                ),
                "recorder_state": self._recorder_state,
                "recorder_alive": recorder_alive,
                "recorder_pid": self._recorder_process.pid if self._recorder_process else None,
                "recorder_failure_reason": self._recorder_failure_reason,
                "recorder_last_heartbeat_age_s": recorder_heartbeat_age_s,
                "recorder_heartbeat_drop_count": self._recorder_heartbeat_drop_count,
                "recorder_output_path": self._recorder_output_path,
                "recorder_writer": dict((self._recorder_last_heartbeat or {}).get("writer") or {}),
                "live_plot_services": live_plot_services,
                "psu_state": self._psu_state,
                "psu_failure_reason": self._psu_failure_reason,
                "psu_last_heartbeat_age_s": (
                    (now_s - self._psu_last_heartbeat_s)
                    if self._psu_last_heartbeat_s is not None
                    else None
                ),
                "service_observability_endpoint": observability_payload["endpoint"],
                "metrics_csv_path": observability_payload["metrics_csv_path"],
                "events_jsonl_path": observability_payload["events_jsonl_path"],
            }
            return {
                "schema_version": SUPERVISOR_STATUS_SCHEMA_VERSION,
                "runtime": runtime_payload,
                "run": run_payload,
                "ui": ui_payload,
                "observability": observability_payload,
                "services": service_payloads,
                "services_by_kind": services_by_kind,
                "legacy": legacy_payload,
            }

    def _services_by_kind_payloads_locked(
        self,
        payloads: list[dict[str, Any]],
    ) -> dict[str, list[dict[str, Any]]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for payload in payloads:
            identity = payload.get("identity")
            if not isinstance(identity, dict):
                continue
            kind = str(identity.get("kind") or "").strip()
            if not kind:
                continue
            grouped.setdefault(kind, []).append(payload)
        return grouped

    def _run_payload_locked(self, *, now_s: float) -> dict[str, Any]:
        return {
            "run_id": self._run_context.run_id if self._run_context else None,
            "session_id": self._run_context.session_id if self._run_context else None,
            "restart_attempt": self._run_context.restart_attempt if self._run_context else None,
            "config_path": self._config_path,
            "run_uptime_s": (now_s - self._run_started_at) if self._run_started_at else None,
            "active": bool(self._acq_process and self._acq_process.is_alive()),
        }

    def _ui_payload_locked(self, *, now_s: float) -> dict[str, Any]:
        return {
            "state": self._ui_state,
            "lease_enabled": self._ui_lease_enabled,
            "pid": self._ui_pid,
            "last_lease_age_s": (
                (now_s - self._ui_last_lease_s) if self._ui_last_lease_s is not None else None
            ),
            "restart_attempts_window": len(self._ui_restart_budget.attempts),
        }

    def _live_plot_snapshots_locked(self, *, now_s: float) -> list[dict[str, Any]]:
        return [
            {
                "group_id": item.get("group_id"),
                "name": item.get("name"),
                "pid": item.get("process").pid if item.get("process") else None,
                "alive": bool(item.get("process") is not None and item.get("process").is_alive()),
                "state": str(item.get("state") or "starting"),
                "heartbeat_age_s": (
                    (now_s - item.get("last_heartbeat_s"))
                    if item.get("last_heartbeat_s") is not None
                    else None
                ),
                "failure_reason": item.get("failure_reason"),
            }
            for item in self._live_plot_processes
        ]

    def _build_services_locked(self, *, now_s: float) -> list[ServiceHeartbeat]:
        run_id = self._run_context.run_id if self._run_context else None
        session_id = self._run_context.session_id if self._run_context else None
        restart_attempt = self._run_context.restart_attempt if self._run_context else None
        services: list[ServiceHeartbeat] = []
        notification_stats = {
            "enabled": False,
            "queue_size": 0,
            "queued_total": 0,
            "deduped_total": 0,
            "dropped_total": 0,
            "sent_total": 0,
            "failed_total": 0,
            "last_error": None,
        }
        if self._notification_manager is not None and hasattr(self._notification_manager, "stats"):
            try:
                notification_stats = self._notification_manager.stats().as_dict()
            except Exception:
                logger.debug("Failed collecting notification stats", exc_info=True)

        services.append(
            ServiceHeartbeat(
                identity=ServiceIdentity(
                    kind=ServiceKind.SUPERVISOR,
                    instance_id="supervisor-main",
                    display_name="Supervisor",
                    run_scoped=False,
                ),
                state=ServiceState.RUNNING if not self._shutdown.is_set() else ServiceState.STOPPING,
                timestamp_s=now_s,
                uptime_s=max(0.0, now_s - self._started_at),
                run_id=run_id,
                session_id=session_id,
                restart_attempt=restart_attempt,
                pid=os.getpid(),
                ready=True,
                status={
                    "ui_state": self._ui_state,
                    "config_path": self._config_path,
                },
                metrics={
                    "metrics_csv_path": str(self._metrics_writer.path) if self._metrics_writer else None,
                    "events_jsonl_path": str(self._event_writer.path) if self._event_writer else None,
                    "notifications": notification_stats,
                },
            )
        )

        acq_uptime_s = 0.0
        if self._acq_last_heartbeat is not None:
            try:
                acq_uptime_s = float(self._acq_last_heartbeat.get("uptime_s") or 0.0)
            except (TypeError, ValueError):
                acq_uptime_s = 0.0
        services.append(
            ServiceHeartbeat(
                identity=ServiceIdentity(
                    kind=ServiceKind.ACQUISITION,
                    instance_id="acquisition-main",
                    display_name="Acquisition",
                ),
                state=_to_service_state(self._acq_state, default=ServiceState.IDLE),
                timestamp_s=float((self._acq_last_heartbeat or {}).get("timestamp_s") or now_s),
                uptime_s=acq_uptime_s,
                run_id=run_id,
                session_id=session_id,
                restart_attempt=restart_attempt,
                pid=self._acq_process.pid if self._acq_process else None,
                ready=bool((self._acq_last_heartbeat or {}).get("ready")),
                heartbeat_drop_count=int(self._acq_heartbeat_drop_count),
                status={
                    "config_path": self._config_path,
                    "failure_reason": self._acq_failure_reason,
                    "watchdog_armed": self._acq_watchdog_armed,
                    "heartbeat_age_s": (
                        (now_s - self._acq_last_heartbeat_s)
                        if self._acq_last_heartbeat_s is not None
                        else None
                    ),
                    "progress_age_s": (
                        (now_s - self._acq_last_progress_s)
                        if self._acq_last_progress_s is not None
                        else None
                    ),
                    "restart_cooldown_remaining_s": (
                        max(0.0, self._acq_next_restart_allowed_s - now_s)
                        if self._acq_next_restart_allowed_s > 0
                        else 0.0
                    ),
                    "device_health_summary": dict(self._acq_device_health_summary),
                    "device_health": dict(self._acq_device_health),
                },
                metrics={
                    "bus_published": (self._acq_last_heartbeat or {}).get("bus_published"),
                    "bus_reliable_published": (self._acq_last_heartbeat or {}).get(
                        "bus_reliable_published"
                    ),
                    "bus_enqueued": (self._acq_last_heartbeat or {}).get("bus_enqueued"),
                    "bus_dropped": (self._acq_last_heartbeat or {}).get("bus_dropped"),
                    "bus_subscribers": (self._acq_last_heartbeat or {}).get("bus_subscribers"),
                    "bus_subscriber_summary": dict(
                        (self._acq_last_heartbeat or {}).get("bus_subscriber_summary") or {}
                    ),
                    "bus_subscribers_detail": list(
                        (self._acq_last_heartbeat or {}).get("bus_subscribers_detail") or []
                    ),
                    "publishers": list((self._acq_last_heartbeat or {}).get("publishers") or []),
                    "plugin_workers": list(
                        (self._acq_last_heartbeat or {}).get("plugin_workers") or []
                    ),
                    "plugin_workers_summary": dict(
                        (self._acq_last_heartbeat or {}).get("plugin_workers_summary") or {}
                    ),
                    "devices_total": self._acq_device_health_summary.get("devices_total"),
                    "devices_degraded": self._acq_device_health_summary.get("devices_degraded"),
                },
                reason=self._acq_failure_reason,
            )
        )

        services.append(
            ServiceHeartbeat(
                identity=ServiceIdentity(
                    kind=ServiceKind.RECORDER,
                    instance_id="recorder-main",
                    display_name="Recorder",
                ),
                state=_to_service_state(self._recorder_state, default=ServiceState.DISABLED),
                timestamp_s=float((self._recorder_last_heartbeat or {}).get("timestamp_s") or now_s),
                uptime_s=float((self._recorder_last_heartbeat or {}).get("uptime_s") or 0.0),
                run_id=run_id,
                session_id=session_id,
                restart_attempt=restart_attempt,
                pid=self._recorder_process.pid if self._recorder_process else None,
                ready=bool(self._recorder_process and self._recorder_process.is_alive()),
                heartbeat_drop_count=int(self._recorder_heartbeat_drop_count),
                status={
                    "config_path": self._config_path,
                    "failure_reason": self._recorder_failure_reason,
                    "output_path": self._recorder_output_path,
                    "heartbeat_age_s": (
                        (now_s - self._recorder_last_heartbeat_s)
                        if self._recorder_last_heartbeat_s is not None
                        else None
                    ),
                },
                metrics=dict((self._recorder_last_heartbeat or {}).get("writer") or {}),
                reason=self._recorder_failure_reason,
            )
        )

        for item in self._live_plot_processes:
            proc = item.get("process")
            heartbeat = item.get("heartbeat")
            alive = bool(proc is not None and proc.is_alive())
            state = ServiceState.RUNNING if alive else ServiceState.FAILED
            uptime_s = 0.0
            heartbeat_drop_count = 0
            metrics: dict[str, Any] = {}
            reason = str(item.get("failure_reason") or "") or None
            status = {"group_id": str(item.get("group_id") or "default")}
            ready = False
            if isinstance(heartbeat, ServiceHeartbeat):
                state = heartbeat.state
                uptime_s = heartbeat.uptime_s
                heartbeat_drop_count = heartbeat.heartbeat_drop_count
                metrics = dict(heartbeat.metrics)
                reason = heartbeat.reason or reason
                status = dict(heartbeat.status or status)
                ready = bool(heartbeat.ready)
            services.append(
                ServiceHeartbeat(
                    identity=ServiceIdentity(
                        kind=ServiceKind.LIVE_PLOT,
                        instance_id="live-plot",
                        display_name=str(item.get("name") or item.get("group_id") or "Live Plot"),
                        group_id=str(item.get("group_id") or "default"),
                    ),
                    state=state,
                    timestamp_s=heartbeat.timestamp_s if isinstance(heartbeat, ServiceHeartbeat) else now_s,
                    uptime_s=uptime_s,
                    run_id=run_id,
                    session_id=session_id,
                    restart_attempt=restart_attempt,
                    pid=proc.pid if proc is not None else None,
                    ready=ready,
                    heartbeat_drop_count=heartbeat_drop_count,
                    status=status,
                    metrics=metrics,
                    reason=reason if reason is not None else ("live_plot_process_not_running" if not alive else None),
                )
            )
        psu_status = dict((self._psu_last_heartbeat or {}).get("status") or {})
        psu_metrics = dict((self._psu_last_heartbeat or {}).get("metrics") or {})
        psu_timestamp_s = float((self._psu_last_heartbeat or {}).get("timestamp_s") or now_s)
        psu_uptime_s = float((self._psu_last_heartbeat or {}).get("uptime_s") or 0.0)
        services.append(
            ServiceHeartbeat(
                identity=ServiceIdentity(
                    kind=ServiceKind.PSU,
                    instance_id="psu-main",
                    display_name="PSU",
                ),
                state=_to_service_state(self._psu_state, default=ServiceState.DISABLED),
                timestamp_s=psu_timestamp_s,
                uptime_s=psu_uptime_s,
                run_id=run_id,
                session_id=session_id,
                restart_attempt=restart_attempt,
                pid=self._psu_process.pid if self._psu_process else None,
                ready=bool((self._psu_last_heartbeat or {}).get("ready")),
                heartbeat_drop_count=int(self._psu_heartbeat_drop_count),
                status={
                    "failure_reason": self._psu_failure_reason,
                    "heartbeat_age_s": (
                        (now_s - self._psu_last_heartbeat_s)
                        if self._psu_last_heartbeat_s is not None
                        else None
                    ),
                    **psu_status,
                },
                metrics=psu_metrics,
                reason=self._psu_failure_reason or (self._psu_last_heartbeat or {}).get("reason"),
            )
        )
        return services

    def _handle_start_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        started_s = time.perf_counter()
        config_path = str(payload.get("config_path", "")).strip()
        if not config_path:
            return {"ok": False, "error": "missing_config_path"}
        if not Path(config_path).exists():
            return {"ok": False, "error": f"config_not_found:{config_path}"}

        with self._lock:
            if self._acq_process and self._acq_process.is_alive():
                return {"ok": False, "error": "run_already_active"}

        ui_pid = payload.get("ui_pid")
        track_ui_lease = bool(payload.get("track_ui_lease", ui_pid is not None))
        ui_command = payload.get("ui_command")
        if isinstance(ui_command, list) and ui_command:
            parsed_ui_command = [str(x) for x in ui_command]
        else:
            parsed_ui_command = build_labdaq_command("gui")
        notification_secrets_raw = payload.get("notification_secrets")
        notification_secrets = (
            {str(k): v for k, v in notification_secrets_raw.items()}
            if isinstance(notification_secrets_raw, dict)
            else {}
        )

        requires_visa = False
        metrics_base_dir: Path | None = None
        cfg = None
        try:
            cfg = load_system_config(Path(config_path))
            metrics_base_dir = resolve_metrics_dir(cfg.csv_sink.directory)
            topology_error = _stream_topology_error(cfg)
            if topology_error is not None:
                return {"ok": False, "error": topology_error}
            requires_visa = any(
                device_uses_visa(
                    resource_name=device.resource,
                    backend=device.session_backend,
                    driver_hint=device.driver_hint,
                )
                for device in cfg.devices
            )
        except Exception as exc:
            logger.debug(
                "Skipping NI-VISA requirement detection due to config load failure: %s", exc
            )
        if cfg is None:
            return {"ok": False, "error": "config_load_failed"}

        if requires_visa:
            visa_started_s = time.perf_counter()
            visa_ok, visa_msg = check_ni_visa_available()
            visa_elapsed_ms = (time.perf_counter() - visa_started_s) * 1000.0
            if not visa_ok:
                logger.error("NI-VISA preflight failed in %.1f ms: %s", visa_elapsed_ms, visa_msg)
                return {"ok": False, "error": visa_msg}
            logger.info("NI-VISA preflight passed in %.1f ms (%s)", visa_elapsed_ms, visa_msg)
        else:
            logger.info(
                "Skipping NI-VISA preflight (all configured sessions resolve to non-VISA backends)"
            )

        if STARTUP_PREFLIGHT_ENABLED:
            startup_preflight_started_s = time.perf_counter()
            startup_preflight = run_startup_preflight(config_path)
            startup_preflight_elapsed_ms = (
                time.perf_counter() - startup_preflight_started_s
            ) * 1000.0
            if not startup_preflight.passed:
                issue_count = len(startup_preflight.issues)
                logger.error(
                    "Startup preflight failed in %.1f ms: %s",
                    startup_preflight_elapsed_ms,
                    startup_preflight.summary,
                )
                return {
                    "ok": False,
                    "error": "preflight_failed",
                    "message": startup_preflight.summary,
                    "preflight": startup_preflight.as_dict(),
                    "issue_count": issue_count,
                }
            logger.info(
                "Startup preflight passed in %.1f ms",
                startup_preflight_elapsed_ms,
            )

        with self._lock:
            if self._acq_process and self._acq_process.is_alive():
                return {"ok": False, "error": "run_already_active"}

            self._run_context = RunContext.create(prefix="acq-svc")
            self._config_path = config_path
            self._metrics_base_dir = metrics_base_dir
            self._run_started_at = time.time()
            self._acq_failure_reason = None
            self._ui_pid = int(ui_pid) if ui_pid is not None else None
            self._ui_command = parsed_ui_command
            self._ui_lease_enabled = track_ui_lease
            if track_ui_lease:
                self._ui_last_lease_s = time.time()
                self._ui_state = "connected" if self._ui_pid is not None else "awaiting_lease"
            else:
                self._ui_last_lease_s = None
                self._ui_state = "detached"

            # Restart budgets are scoped per active run.
            self._acq_restart_budget = RestartBudget.create(ACQ_RESTART_MAX, ACQ_RESTART_WINDOW_S)
            self._ui_restart_budget = RestartBudget.create(UI_RESTART_MAX, UI_RESTART_WINDOW_S)
            self._ui_consecutive_restart_failures = 0
            self._ui_next_restart_allowed_s = 0.0
            self._acq_state = "starting"
            self._acq_consecutive_restart_failures = 0
            self._acq_next_restart_allowed_s = 0.0
            self._acq_last_heartbeat = None
            self._acq_last_heartbeat_s = None
            self._acq_last_progress_s = None
            self._acq_last_progress_value = None
            self._acq_heartbeat_drop_count = 0
            self._acq_device_health_summary = {}
            self._acq_device_health = {}
            self._acq_device_state_cache = {}
            self._acq_watchdog_armed = False
            self._acq_launch_started_s = time.time()
            self._recorder_state = "disabled"
            self._recorder_failure_reason = None
            self._recorder_last_heartbeat = None
            self._recorder_last_heartbeat_s = None
            self._recorder_heartbeat_drop_count = 0
            self._recorder_output_path = None
            self._live_plot_specs = _build_live_plot_specs(config_path, cfg)
            self._live_plot_processes = []
            self._open_metrics_writer_locked()
            self._configure_notifications_locked(
                getattr(cfg, "notifications", None),
                runtime_secrets=notification_secrets,
            )
            try:
                if cfg.csv_sink.enabled:
                    self._start_recorder_process_locked()
                process = self._start_acquisition_process_locked()
                self._start_live_plot_processes_locked()
                self._wait_for_acquisition_ready_locked(timeout_s=ACQ_START_READY_TIMEOUT_S)
            except Exception as exc:
                self._stop_live_plot_processes_locked()
                if self._acq_stop_event is not None:
                    self._acq_stop_event.set()
                if self._acq_process is not None and self._acq_process.is_alive():
                    self._acq_process.join(timeout=5.0)
                    if self._acq_process.is_alive():
                        self._acq_process.terminate()
                        self._acq_process.join(timeout=2.0)
                self._stop_recorder_locked()
                self._close_metrics_writer_locked()
                self._close_notifications_locked()
                self._acq_process = None
                self._acq_stop_event = None
                self._acq_state = "idle"
                self._acq_failure_reason = f"start_failed:{exc}"
                self._run_context = None
                self._run_started_at = None
                self._config_path = None
                self._metrics_base_dir = None
                self._ui_pid = None
                self._ui_lease_enabled = False
                self._ui_last_lease_s = None
                self._ui_state = "idle"
                self._acq_watchdog_armed = False
                self._acq_launch_started_s = None
                self._recorder_state = "disabled"
                self._recorder_failure_reason = None
                self._recorder_last_heartbeat = None
                self._recorder_last_heartbeat_s = None
                self._recorder_heartbeat_drop_count = 0
                self._recorder_output_path = None
                self._live_plot_specs = []
                logger.exception("Failed to start acquisition process: %s", exc)
                return {"ok": False, "error": f"start_failed:{exc}"}

        total_elapsed_ms = (time.perf_counter() - started_s) * 1000.0
        logger.info(
            "Started acquisition service pid=%s config=%s total_start_ms=%.1f",
            process.pid,
            config_path,
            total_elapsed_ms,
        )
        with self._lock:
            self._record_event_locked(
                "run_started",
                {
                    "acq_pid": process.pid,
                    "recorder_pid": self._recorder_process.pid if self._recorder_process else None,
                    "config_path": config_path,
                    "ui_pid": self._ui_pid,
                },
            )
        return {"ok": True, "status": self.status_snapshot()}

    def _handle_stop_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        reason = str(payload.get("reason", "operator_stop"))
        with self._lock:
            self._record_event_locked("run_stop_requested", {"reason": reason})
            self._stop_acquisition_locked(reason=reason)
        return {"ok": True, "status": self.status_snapshot()}

    def _handle_start_psu(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._psu_process is not None and self._psu_process.is_alive():
                return {"ok": False, "error": "psu_already_active", "status": self.status_snapshot()}
            try:
                session_request = PsuSessionRequest.from_payload(dict(payload or {}))
            except (TypeError, ValueError) as exc:
                return {"ok": False, "error": f"invalid_psu_request:{exc}", "status": self.status_snapshot()}
            input_signal_id = session_request.input_signal_id
            if input_signal_id != PSU_SIMULATED_SIGNAL_ID:
                if self._acq_process is None or not self._acq_process.is_alive() or self._config_path is None:
                    return {"ok": False, "error": "psu_requires_active_acquisition", "status": self.status_snapshot()}
                try:
                    cfg = load_system_config(Path(self._config_path))
                except Exception as exc:
                    return {"ok": False, "error": f"psu_config_load_failed:{exc}", "status": self.status_snapshot()}
                signal_ids = {str(sig.id) for sig in getattr(cfg, "signals", [])}
                for plugin_cfg in getattr(getattr(cfg, "plugins", None), "global_plugins", []) or []:
                    for output in getattr(plugin_cfg, "outputs", []) or []:
                        output_id = getattr(output, "id", None)
                        if output_id:
                            signal_ids.add(str(output_id))
                if input_signal_id not in signal_ids:
                    return {"ok": False, "error": f"unknown_psu_signal:{input_signal_id}", "status": self.status_snapshot()}
            probe = probe_psu_devices(session_request.devices)
            if not probe.get("ok"):
                return {
                    "ok": False,
                    "error": f"psu_connection_failed:{probe.get('message')}",
                    "device_status": probe,
                    "status": self.status_snapshot(),
                }
            self._psu_failure_reason = None
            self._psu_state = "starting"
            self._psu_last_heartbeat = None
            self._psu_last_heartbeat_s = None
            self._psu_heartbeat_drop_count = 0
            self._psu_session_request = session_request.to_payload()
            try:
                process = self._start_psu_process_locked()
                self._wait_for_psu_ready_locked(timeout_s=5.0)
            except Exception as exc:
                self._stop_psu_locked(reason=f"start_failed:{exc}")
                self._psu_state = "failed"
                self._psu_failure_reason = f"start_failed:{exc}"
                logger.exception("Failed to start PSU service: %s", exc)
                return {"ok": False, "error": f"psu_start_failed:{exc}", "status": self.status_snapshot()}
            self._record_event_locked(
                "psu_started",
                {
                    "pid": process.pid,
                    "input_signal_id": input_signal_id,
                    "device_type": session_request.device_type,
                },
            )
            return {"ok": True, "status": self.status_snapshot()}

    def _handle_stop_psu(self, payload: dict[str, Any]) -> dict[str, Any]:
        reason = str(payload.get("reason", "operator_stop"))
        with self._lock:
            self._stop_psu_locked(reason=reason)
        return {"ok": True, "status": self.status_snapshot()}

    def _handle_psu_control(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._psu_process is None or not self._psu_process.is_alive() or self._psu_command_queue is None:
                return {"ok": False, "error": "psu_not_running", "status": self.status_snapshot()}
            try:
                command = PsuControlCommand.from_payload(dict(payload or {}))
            except (TypeError, ValueError) as exc:
                return {"ok": False, "error": f"invalid_psu_command:{exc}", "status": self.status_snapshot()}
            self._psu_command_queue.put(command.to_payload())
            return {"ok": True, "status": self.status_snapshot()}

    def _handle_test_psu_connection(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            devices = normalize_psu_devices_payload(dict(payload or {}))
        except (TypeError, ValueError) as exc:
            return {"ok": False, "error": f"invalid_psu_request:{exc}", "status": self.status_snapshot()}
        try:
            probe = probe_psu_devices(devices)
        except Exception as exc:
            return {
                "ok": False,
                "error": f"psu_connection_failed:{exc}",
                "status": self.status_snapshot(),
            }
        if not probe.get("ok"):
            return {
                "ok": False,
                "error": f"psu_connection_failed:{probe.get('message')}",
                "device_status": probe,
                "status": self.status_snapshot(),
            }
        return {
            "ok": True,
            "result": "connected",
            "device_status": probe,
            "status": self.status_snapshot(),
        }

    def _handle_ui_lease(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._ui_lease_enabled = True
            if payload.get("ui_pid") is not None:
                self._ui_pid = int(payload["ui_pid"])
            self._ui_last_lease_s = time.time()
            self._ui_state = "connected"
            self._ui_consecutive_restart_failures = 0
            self._ui_next_restart_allowed_s = 0.0
        return {"ok": True}

    def _handle_restart_ui(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            ok, message = self._attempt_ui_restart_locked(reason="manual")
        if ok:
            return {"ok": True, "result": message, "status": self.status_snapshot()}
        return {"ok": False, "error": message, "status": self.status_snapshot()}

    def _start_acquisition_process_locked(self) -> mp.Process:
        if self._config_path is None or self._run_context is None:
            raise RuntimeError("Cannot start acquisition process without run context/config")

        self._acq_stop_event = mp.Event()
        process = mp.Process(
            name="labdaq-acquisition-service",
            target=run_acquisition_service,
            kwargs={
                "config_path": self._config_path,
                "stop_event": self._acq_stop_event,
                "run_context_fields": self._run_context.as_log_fields(),
                "watchdog_endpoint": self._watchdog_endpoint,
                "observability_endpoint": self._observability_ingest_endpoint,
                "heartbeat_interval_s": 1.0,
            },
            daemon=False,
        )
        process.start()
        self._acq_process = process
        self._acq_state = "starting"
        self._acq_watchdog_armed = False
        self._acq_launch_started_s = time.time()
        self._drain_observability_events_locked()
        return process

    def _wait_for_acquisition_ready_locked(self, *, timeout_s: float) -> None:
        deadline = time.time() + max(0.5, float(timeout_s))
        while time.time() < deadline:
            self._drain_observability_events_locked()
            if self._acq_state == ServiceState.RUNNING.value and bool(
                (self._acq_last_heartbeat or {}).get("ready")
            ):
                return
            if self._acq_state == ServiceState.FAILED.value:
                raise RuntimeError(self._acq_failure_reason or "acquisition_failed")
            if self._acq_process is not None and not self._acq_process.is_alive():
                raise RuntimeError(f"acquisition_process_exit:{self._acq_process.exitcode}")
            self._lock.release()
            try:
                time.sleep(0.05)
            finally:
                self._lock.acquire()
        raise RuntimeError("acquisition_ready_timeout")

    def _start_recorder_process_locked(self) -> mp.Process:
        if self._config_path is None or self._run_context is None:
            raise RuntimeError("Cannot start recorder process without run context/config")

        self._recorder_stop_event = mp.Event()
        process = mp.Process(
            name="labdaq-recorder-service",
            target=run_recorder_service,
            kwargs={
                "config_path": self._config_path,
                "stop_event": self._recorder_stop_event,
                "run_context_fields": self._run_context.as_log_fields(),
                "watchdog_endpoint": self._watchdog_endpoint,
                "observability_endpoint": self._observability_ingest_endpoint,
                "heartbeat_interval_s": 1.0,
            },
            daemon=False,
        )
        process.start()
        self._recorder_process = process
        self._recorder_state = "starting"
        self._wait_for_recorder_ready_locked(timeout_s=5.0)
        return process

    def _start_psu_process_locked(self) -> mp.Process:
        if self._psu_session_request is None:
            raise RuntimeError("Cannot start PSU without session request")
        if self._run_context is None:
            self._run_context = RunContext.create(prefix="psu-svc")
        crash_report_path = (
            Path("data")
            / "metrics"
            / f"{self._run_context.run_id}_psu_crash.txt"
        )
        self._psu_crash_report_path = str(crash_report_path)
        try:
            crash_report_path.unlink(missing_ok=True)
        except Exception:
            logger.debug("Failed removing stale PSU crash report %s", crash_report_path, exc_info=True)
        self._psu_stop_event = mp.Event()
        self._psu_command_queue = mp.Queue()
        process = mp.Process(
            name="labdaq-psu-service",
            target=_run_psu_service_entry,
            kwargs={
                "crash_report_path": self._psu_crash_report_path,
                "config_path": self._config_path,
                "stop_event": self._psu_stop_event,
                "command_queue": self._psu_command_queue,
                "session_request": self._psu_session_request,
                "run_context_fields": self._run_context.as_log_fields(),
                "watchdog_endpoint": self._watchdog_endpoint,
                "observability_endpoint": self._observability_ingest_endpoint,
                "heartbeat_interval_s": 0.25,
            },
            daemon=False,
        )
        process.start()
        self._psu_process = process
        self._psu_state = "starting"
        return process

    def _psu_crash_summary_locked(self) -> str | None:
        if not self._psu_crash_report_path:
            return None
        try:
            report_text = Path(self._psu_crash_report_path).read_text(encoding="utf-8").strip()
        except Exception:
            return None
        if not report_text:
            return None
        lines = [line.strip() for line in report_text.splitlines() if line.strip()]
        if not lines:
            return None
        summary = lines[-1]
        return summary[:400]

    def _wait_for_psu_ready_locked(self, *, timeout_s: float) -> None:
        deadline = time.time() + max(0.5, float(timeout_s))
        while time.time() < deadline:
            self._drain_observability_events_locked()
            if self._psu_state == ServiceState.RUNNING.value and bool(
                (self._psu_last_heartbeat or {}).get("ready")
            ):
                return
            if self._psu_state == ServiceState.FAILED.value:
                raise RuntimeError(self._psu_failure_reason or "psu_failed")
            if self._psu_process is not None and not self._psu_process.is_alive():
                exitcode = self._psu_process.exitcode
                crash_summary = self._psu_crash_summary_locked()
                if crash_summary:
                    raise RuntimeError(f"psu_process_exit:{exitcode}:{crash_summary}")
                raise RuntimeError(f"psu_process_exit:{exitcode}")
            self._lock.release()
            try:
                time.sleep(0.05)
            finally:
                self._lock.acquire()
        raise RuntimeError("psu_ready_timeout")

    def _wait_for_recorder_ready_locked(self, *, timeout_s: float) -> None:
        deadline = time.time() + max(0.5, float(timeout_s))
        while time.time() < deadline:
            self._drain_observability_events_locked()
            if self._recorder_state == "running":
                return
            if self._recorder_process is not None and not self._recorder_process.is_alive():
                raise RuntimeError(
                    f"recorder_process_exit:{self._recorder_process.exitcode}"
                )
            self._lock.release()
            try:
                time.sleep(0.05)
            finally:
                self._lock.acquire()
        raise RuntimeError("recorder_start_timeout")

    def _handle_watchdog_heartbeat(self, raw: dict[str, Any]) -> None:
        service_heartbeat = _parse_service_heartbeat(raw)
        if service_heartbeat is None:
            return
        with self._lock:
            now_s = time.time()
            if service_heartbeat.identity.kind is ServiceKind.ACQUISITION:
                self._apply_acq_heartbeat_locked(service_heartbeat, now_s=now_s)
            elif service_heartbeat.identity.kind is ServiceKind.RECORDER:
                self._apply_recorder_heartbeat_locked(service_heartbeat, now_s=now_s)
            elif service_heartbeat.identity.kind is ServiceKind.LIVE_PLOT:
                self._apply_live_plot_heartbeat_locked(service_heartbeat, now_s=now_s)
            elif service_heartbeat.identity.kind is ServiceKind.PSU:
                self._apply_psu_heartbeat_locked(service_heartbeat, now_s=now_s)

    def _apply_recorder_heartbeat_locked(
        self,
        service_heartbeat: ServiceHeartbeat,
        *,
        now_s: float,
    ) -> None:
        process = self._recorder_process
        if process is None and self._recorder_state in {"disabled", "stopped", "failed"}:
            return
        if (
            process is not None
            and service_heartbeat.pid is not None
            and process.pid != service_heartbeat.pid
        ):
            logger.debug(
                "Ignoring stale recorder heartbeat pid=%s current_pid=%s",
                service_heartbeat.pid,
                process.pid,
            )
            return
        recorder_status = dict(service_heartbeat.status or {})
        recorder_metrics = dict(service_heartbeat.metrics or {})
        self._recorder_last_heartbeat = {
            "timestamp_s": service_heartbeat.timestamp_s,
            "uptime_s": service_heartbeat.uptime_s,
            "ready": service_heartbeat.ready,
            "heartbeat_drop_count": service_heartbeat.heartbeat_drop_count,
            "output_path": recorder_status.get("output_path"),
            "writer": dict(recorder_metrics.get("writer") or {}),
            "identity": service_heartbeat.identity.to_payload(),
            "state": service_heartbeat.state.value,
            "status": recorder_status,
            "metrics": recorder_metrics,
            "reason": service_heartbeat.reason,
        }
        self._recorder_state = service_heartbeat.state.value
        self._recorder_last_heartbeat_s = now_s
        output_path = self._recorder_last_heartbeat.get("output_path")
        if output_path:
            self._recorder_output_path = str(output_path)
        hb_drop_raw = self._recorder_last_heartbeat.get("heartbeat_drop_count")
        try:
            hb_drop_count = max(0, int(hb_drop_raw))
        except (TypeError, ValueError):
            hb_drop_count = 0
        self._recorder_heartbeat_drop_count = hb_drop_count

    def _apply_acq_heartbeat_locked(
        self,
        service_heartbeat: ServiceHeartbeat,
        *,
        now_s: float,
    ) -> None:
        process = self._acq_process
        if process is None and self._acq_state in {"idle", "stopped", "failed"}:
            return
        if (
            process is not None
            and service_heartbeat.pid is not None
            and process.pid != service_heartbeat.pid
        ):
            logger.debug(
                "Ignoring stale acquisition heartbeat pid=%s current_pid=%s",
                service_heartbeat.pid,
                process.pid,
            )
            return
        acq_status = dict(service_heartbeat.status or {})
        acq_metrics = dict(service_heartbeat.metrics or {})
        self._acq_last_heartbeat = {
            "timestamp_s": service_heartbeat.timestamp_s,
            "uptime_s": service_heartbeat.uptime_s,
            "ready": service_heartbeat.ready,
            "heartbeat_drop_count": service_heartbeat.heartbeat_drop_count,
            "progress_counter": acq_metrics.get("progress_counter"),
            "bus_published": acq_metrics.get("bus_published"),
            "bus_reliable_published": acq_metrics.get("bus_reliable_published"),
            "bus_enqueued": acq_metrics.get("bus_enqueued"),
            "bus_dropped": acq_metrics.get("bus_dropped"),
            "bus_subscribers": acq_metrics.get("bus_subscribers"),
            "bus_subscriber_summary": dict(acq_metrics.get("bus_subscriber_summary") or {}),
            "bus_subscribers_detail": list(acq_metrics.get("bus_subscribers_detail") or []),
            "publishers": list(acq_metrics.get("publishers") or []),
            "plugin_workers": list(acq_metrics.get("plugin_workers") or []),
            "plugin_workers_summary": dict(acq_metrics.get("plugin_workers_summary") or {}),
            "device_health_summary": dict(acq_status.get("device_health_summary") or {}),
            "device_health": dict(acq_status.get("device_health") or {}),
            "identity": service_heartbeat.identity.to_payload(),
            "state": service_heartbeat.state.value,
            "status": acq_status,
            "metrics": acq_metrics,
            "reason": service_heartbeat.reason,
        }
        self._acq_state = service_heartbeat.state.value
        self._acq_last_heartbeat_s = now_s
        self._acq_watchdog_armed = True
        self._acq_launch_started_s = None
        hb_drop_raw = self._acq_last_heartbeat.get("heartbeat_drop_count")
        try:
            hb_drop_count = max(0, int(hb_drop_raw))
        except (TypeError, ValueError):
            hb_drop_count = 0
        if hb_drop_count > self._acq_heartbeat_drop_count:
            delta = hb_drop_count - self._acq_heartbeat_drop_count
            logger.warning(
                "Acquisition watchdog heartbeat drops increased total=%d delta=%d",
                hb_drop_count,
                delta,
            )
            self._record_event_locked(
                "acquisition_heartbeat_drop_count_increased",
                {
                    "total_drop_count": hb_drop_count,
                    "delta": delta,
                },
            )
        self._acq_heartbeat_drop_count = hb_drop_count
        summary_raw = self._acq_last_heartbeat.get("device_health_summary")
        if isinstance(summary_raw, dict):
            self._acq_device_health_summary = {
                str(k): int(v) for k, v in summary_raw.items() if isinstance(v, (int, float))
            }
        device_health_raw = self._acq_last_heartbeat.get("device_health")
        if isinstance(device_health_raw, dict):
            parsed_health: dict[str, dict[str, Any]] = {}
            for device_id, payload in device_health_raw.items():
                if not isinstance(payload, dict):
                    continue
                parsed_health[str(device_id)] = dict(payload)
            self._log_device_health_transitions(parsed_health)
            self._acq_device_health = parsed_health
        progress_raw = self._acq_last_heartbeat.get("progress_counter")
        try:
            progress_value = int(progress_raw)
        except (TypeError, ValueError):
            progress_value = None
        if progress_value is None:
            return
        if self._acq_last_progress_value is None or progress_value > self._acq_last_progress_value:
            self._acq_last_progress_value = progress_value
            self._acq_last_progress_s = now_s

    def _apply_live_plot_heartbeat_locked(
        self,
        service_heartbeat: ServiceHeartbeat,
        *,
        now_s: float,
    ) -> None:
        group_id = service_heartbeat.identity.group_id or service_heartbeat.identity.instance_id
        for item in self._live_plot_processes:
            if str(item.get("group_id") or item.get("name") or "") != str(group_id):
                continue
            process = item.get("process")
            if process is None and str(item.get("state") or "") in {"failed", "stopped"}:
                return
            if (
                process is not None
                and service_heartbeat.pid is not None
                and getattr(process, "pid", None) != service_heartbeat.pid
            ):
                logger.debug(
                    "Ignoring stale live plot heartbeat group=%s pid=%s current_pid=%s",
                    group_id,
                    service_heartbeat.pid,
                    getattr(process, "pid", None),
                )
                return
            item["heartbeat"] = service_heartbeat
            item["last_heartbeat_s"] = now_s
            item["state"] = service_heartbeat.state.value
            item["failure_reason"] = service_heartbeat.reason
            return

    def _apply_psu_heartbeat_locked(
        self,
        service_heartbeat: ServiceHeartbeat,
        *,
        now_s: float,
    ) -> None:
        process = self._psu_process
        if process is None and self._psu_state in {"disabled", "stopped", "failed"}:
            return
        if (
            process is not None
            and service_heartbeat.pid is not None
            and process.pid != service_heartbeat.pid
        ):
            logger.debug(
                "Ignoring stale PSU heartbeat pid=%s current_pid=%s",
                service_heartbeat.pid,
                process.pid,
            )
            return
        psu_status = dict(service_heartbeat.status or {})
        psu_metrics = dict(service_heartbeat.metrics or {})
        self._psu_last_heartbeat = {
            "timestamp_s": service_heartbeat.timestamp_s,
            "uptime_s": service_heartbeat.uptime_s,
            "ready": service_heartbeat.ready,
            "heartbeat_drop_count": service_heartbeat.heartbeat_drop_count,
            "identity": service_heartbeat.identity.to_payload(),
            "state": service_heartbeat.state.value,
            "status": psu_status,
            "metrics": psu_metrics,
            "reason": service_heartbeat.reason,
        }
        self._psu_state = service_heartbeat.state.value
        self._psu_last_heartbeat_s = now_s
        try:
            self._psu_heartbeat_drop_count = max(0, int(service_heartbeat.heartbeat_drop_count))
        except (TypeError, ValueError):
            self._psu_heartbeat_drop_count = 0

    def _drain_observability_events_locked(self) -> None:
        subscriber = self._observability_subscriber
        while True:
            try:
                message = subscriber.message_queue.get_nowait()
            except Exception:
                break
            if message.kind != "event" or not isinstance(message.payload, ServiceEvent):
                continue
            service_event = message.payload
            if service_event.identity.kind is ServiceKind.SUPERVISOR:
                continue
            if service_event.identity.kind is ServiceKind.ACQUISITION:
                if service_event.event == "service_failed":
                    self._acq_failure_reason = str(
                        service_event.payload.get("error") or service_event.event
                    )
            elif service_event.identity.kind is ServiceKind.RECORDER:
                if service_event.event == "service_failed":
                    self._recorder_failure_reason = str(
                        service_event.payload.get("error") or service_event.event
                    )
            elif service_event.identity.kind is ServiceKind.LIVE_PLOT:
                for item in self._live_plot_processes:
                    group_id = service_event.identity.group_id or "default"
                    if str(item.get("group_id") or "") != str(group_id):
                        continue
                    if service_event.event == "service_failed":
                        item["failure_reason"] = str(
                            service_event.payload.get("error") or service_event.event
                        )
                        item["state"] = ServiceState.FAILED.value
                    break
            elif service_event.identity.kind is ServiceKind.PSU:
                if service_event.event == "service_failed":
                    self._psu_failure_reason = str(
                        service_event.payload.get("error") or service_event.event
                    )
                    self._psu_state = ServiceState.FAILED.value
            self._record_observed_service_event_locked(service_event)

    def _start_live_plot_processes_locked(self) -> None:
        self._stop_live_plot_processes_locked()
        for spec in self._live_plot_specs:
            item = self._create_live_plot_item(spec)
            self._live_plot_processes.append(item)
            self._launch_live_plot_process_locked(item)

    def _create_live_plot_item(self, spec: dict[str, Any]) -> dict[str, Any]:
        return {
            **dict(spec),
            "process": None,
            "stop_event": None,
            "heartbeat": None,
            "last_heartbeat_s": None,
            "launch_started_s": None,
            "state": ServiceState.STARTING.value,
            "failure_reason": None,
            "restart_budget": RestartBudget.create(
                LIVE_PLOT_RESTART_MAX,
                LIVE_PLOT_RESTART_WINDOW_S,
            ),
            "restart_scheduled_s": 0.0,
            "consecutive_restart_failures": 0,
        }

    def _launch_live_plot_process_locked(self, item: dict[str, Any]) -> bool:
        if self._config_path is None or self._run_context is None:
            raise RuntimeError("Cannot start live plot process without run context/config")
        group_id = str(item.get("group_id") or "default")
        try:
            stop_event = mp.Event()
            proc = mp.Process(
                name=f"labdaq-live-plot-{group_id}",
                target=run_live_plot_service,
                kwargs={
                    "config_path": Path(self._config_path),
                    "group_id": item.get("group_arg"),
                    "stop_event": stop_event,
                    "run_context_fields": self._run_context.as_log_fields(),
                    "watchdog_endpoint": self._watchdog_endpoint,
                    "observability_endpoint": self._observability_ingest_endpoint,
                    "heartbeat_interval_s": 1.0,
                },
                daemon=False,
            )
            proc.start()
        except Exception as exc:
            reason = f"live_plot_start_failed:{exc}"
            logger.warning(
                "Failed starting live plot service group=%s error=%s",
                group_id,
                exc,
            )
            self._record_event_locked(
                "live_plot_start_failed",
                {
                    "group_id": group_id,
                    "error": str(exc),
                },
            )
            item["process"] = None
            item["stop_event"] = None
            item["heartbeat"] = None
            item["last_heartbeat_s"] = None
            item["launch_started_s"] = None
            item["state"] = ServiceState.FAILED.value
            item["failure_reason"] = reason
            self._schedule_live_plot_restart_locked(item, reason=reason, now_s=time.time())
            return False
        item["process"] = proc
        item["stop_event"] = stop_event
        item["heartbeat"] = None
        item["last_heartbeat_s"] = None
        item["launch_started_s"] = time.time()
        item["state"] = ServiceState.STARTING.value
        item["failure_reason"] = None
        item["restart_scheduled_s"] = 0.0
        item["consecutive_restart_failures"] = 0
        self._record_event_locked(
            "live_plot_started",
            {
                "group_id": group_id,
                "pid": proc.pid,
            },
        )
        return True

    def _schedule_live_plot_restart_locked(
        self,
        item: dict[str, Any],
        *,
        reason: str,
        now_s: float,
    ) -> None:
        budget = item.get("restart_budget")
        if not isinstance(budget, RestartBudget):
            budget = RestartBudget.create(LIVE_PLOT_RESTART_MAX, LIVE_PLOT_RESTART_WINDOW_S)
            item["restart_budget"] = budget
        if not budget.can_attempt(now_s):
            item["restart_scheduled_s"] = 0.0
            item["state"] = ServiceState.FAILED.value
            item["failure_reason"] = f"{reason}:restart_budget_exhausted"
            self._record_event_locked(
                "live_plot_restart_budget_exhausted",
                {
                    "group_id": item.get("group_id"),
                    "reason": reason,
                    "restart_attempts_window": len(budget.attempts),
                },
            )
            return
        budget.record(now_s)
        item["process"] = None
        item["stop_event"] = None
        item["heartbeat"] = None
        item["last_heartbeat_s"] = None
        item["launch_started_s"] = None
        item["state"] = ServiceState.FAILED.value
        item["failure_reason"] = reason
        item["consecutive_restart_failures"] = int(item.get("consecutive_restart_failures") or 0) + 1
        delay_s = _live_plot_restart_delay_s(int(item["consecutive_restart_failures"]))
        item["restart_scheduled_s"] = now_s + delay_s
        self._record_event_locked(
            "live_plot_restart_scheduled",
            {
                "group_id": item.get("group_id"),
                "reason": reason,
                "delay_s": delay_s,
            },
        )

    def _stop_live_plot_processes_locked(self) -> None:
        for item in self._live_plot_processes:
            proc = item.get("process")
            stop_event = item.get("stop_event")
            if stop_event is not None:
                stop_event.set()
            if proc is None or not proc.is_alive():
                continue
            try:
                proc.join(timeout=3.0)
            except Exception:
                logger.debug("Failed joining live plot process", exc_info=True)
            if proc.is_alive():
                try:
                    proc.terminate()
                    proc.join(timeout=2.0)
                except Exception:
                    pass
        self._live_plot_processes = []

    def _stop_recorder_locked(self) -> None:
        process = self._recorder_process
        stop_event = self._recorder_stop_event
        if stop_event is not None:
            stop_event.set()
        if process is not None and process.is_alive():
            process.join(timeout=5.0)
            if process.is_alive():
                process.terminate()
                process.join(timeout=2.0)
        self._recorder_process = None
        self._recorder_stop_event = None

    def _monitor_loop(self) -> None:
        while not self._shutdown.is_set():
            with self._lock:
                now_s = time.time()
                self._drain_observability_events_locked()
                self._monitor_recorder_locked(now_s=now_s)
                self._monitor_acquisition_locked(now_s=now_s)
                self._monitor_live_plot_processes_locked(now_s=now_s)
                self._monitor_psu_locked(now_s=now_s)
                self._monitor_ui_lease_locked()
                self._write_metrics_locked(now_s=now_s)
                self._publish_supervisor_status_locked(now_s=now_s)
            self._shutdown.wait(1.0)

    def _publish_supervisor_status_locked(self, *, now_s: float) -> None:
        services = self._build_services_locked(now_s=now_s)
        supervisor = next(
            (heartbeat for heartbeat in services if heartbeat.identity.kind is ServiceKind.SUPERVISOR),
            None,
        )
        if supervisor is not None:
            self._observability_publisher.publish_heartbeat(supervisor)

    def _monitor_recorder_locked(self, *, now_s: float) -> None:
        process = self._recorder_process
        if process is None:
            return
        if process.is_alive():
            return
        exitcode = process.exitcode
        self._recorder_process = None
        self._recorder_stop_event = None
        if self._recorder_state in {"disabled", "stopped"}:
            return
        self._recorder_state = "failed"
        self._recorder_failure_reason = f"recorder_process_exit:{exitcode}"
        logger.error("Recorder process exited unexpectedly (exitcode=%s)", exitcode)
        self._record_event_locked(
            "recorder_process_exit",
            {"exitcode": exitcode, "reason": self._recorder_failure_reason},
        )
        if self._acq_process is not None:
            recorder_reason = self._recorder_failure_reason
            self._stop_acquisition_locked(reason="recorder_failed")
            self._acq_state = "failed"
            self._acq_failure_reason = recorder_reason
            self._recorder_state = "failed"
            self._recorder_failure_reason = recorder_reason

    def _monitor_live_plot_processes_locked(self, *, now_s: float) -> None:
        if self._acq_state not in {"starting", "running", "restarting"}:
            return
        for item in list(self._live_plot_processes):
            proc = item.get("process")
            scheduled_s = float(item.get("restart_scheduled_s") or 0.0)
            if proc is None:
                if scheduled_s > 0 and now_s >= scheduled_s:
                    restarted = self._launch_live_plot_process_locked(item)
                    if restarted:
                        self._record_event_locked(
                            "live_plot_restarted",
                            {
                                "group_id": item.get("group_id"),
                                "pid": item.get("process").pid if item.get("process") else None,
                            },
                        )
                continue
            if proc.is_alive():
                continue
            group_id = item.get("group_id")
            logger.warning(
                "Live plot service exited unexpectedly group=%s exitcode=%s",
                group_id,
                proc.exitcode,
            )
            self._record_event_locked(
                "live_plot_exited",
                {
                    "group_id": group_id,
                    "exitcode": proc.exitcode,
                },
            )
            self._schedule_live_plot_restart_locked(
                item,
                reason=f"live_plot_process_exit:{proc.exitcode}",
                now_s=now_s,
            )

    def _monitor_psu_locked(self, *, now_s: float) -> None:
        _ = now_s
        process = self._psu_process
        if process is None:
            return
        if process.is_alive():
            return
        exitcode = process.exitcode
        self._psu_process = None
        self._psu_stop_event = None
        self._psu_command_queue = None
        if self._psu_state in {"disabled", "stopped"}:
            return
        self._psu_state = "failed"
        crash_summary = self._psu_crash_summary_locked()
        self._psu_failure_reason = (
            f"psu_process_exit:{exitcode}:{crash_summary}"
            if crash_summary
            else f"psu_process_exit:{exitcode}"
        )
        self._record_event_locked(
            "psu_process_exit",
            {"exitcode": exitcode, "reason": self._psu_failure_reason},
        )

    def _monitor_acquisition_locked(self, *, now_s: float) -> None:
        if self._acq_state == "restarting":
            if self._acq_next_restart_allowed_s > 0 and now_s >= self._acq_next_restart_allowed_s:
                self._attempt_acq_restart_locked(
                    reason=self._acq_failure_reason or "scheduled_restart",
                    now_s=now_s,
                )
            return

        process = self._acq_process
        if process is None:
            return
        if process.is_alive():
            if not self._acq_watchdog_armed:
                launch_started_s = self._acq_launch_started_s
                startup_age_s = now_s - launch_started_s if launch_started_s is not None else None
                if startup_age_s is None or startup_age_s <= ACQ_STARTUP_HEARTBEAT_GRACE_S:
                    return
                reason = "watchdog:startup_heartbeat_timeout"
                logger.error(
                    "Watchdog restart requested (%s startup_age=%.3f grace_s=%.3f)",
                    reason,
                    startup_age_s,
                    ACQ_STARTUP_HEARTBEAT_GRACE_S,
                )
                self._attempt_acq_restart_locked(reason=reason, now_s=now_s)
                return
            decision = evaluate_health(
                now_s,
                last_heartbeat_s=self._acq_last_heartbeat_s,
                last_progress_s=self._acq_last_progress_s,
                hard_failure=False,
                thresholds=self._watchdog_thresholds,
            )
            if decision.restart_recommended:
                reason = f"watchdog:{decision.reason}"
                logger.error(
                    "Watchdog restart requested (%s heartbeat_age=%.3f progress_age=%.3f)",
                    reason,
                    decision.heartbeat_age_s or -1.0,
                    decision.progress_age_s or -1.0,
                )
                self._attempt_acq_restart_locked(reason=reason, now_s=now_s)
            return

        exitcode = process.exitcode
        self._acq_process = None
        self._acq_stop_event = None
        if self._acq_state in {"stopped", "idle"}:
            return

        self._acq_failure_reason = f"acquisition_process_exit:{exitcode}"
        logger.error("Acquisition process exited unexpectedly (exitcode=%s)", exitcode)
        self._record_event_locked(
            "acquisition_process_exit",
            {"exitcode": exitcode, "reason": self._acq_failure_reason},
        )
        self._attempt_acq_restart_locked(reason=self._acq_failure_reason, now_s=now_s)

    def _attempt_acq_restart_locked(self, *, reason: str, now_s: float) -> None:
        if now_s < self._acq_next_restart_allowed_s:
            return
        if self._run_context is None or self._config_path is None:
            self._acq_state = "failed"
            self._acq_failure_reason = f"{reason}:missing_run_context"
            return
        if not self._acq_restart_budget.can_attempt(now_s):
            self._acq_state = "failed"
            self._acq_failure_reason = f"{reason}:restart_budget_exhausted"
            logger.error("Acquisition restart budget exhausted")
            self._record_event_locked(
                "acquisition_restart_budget_exhausted",
                {
                    "reason": reason,
                    "restart_attempts_window": len(self._acq_restart_budget.attempts),
                },
            )
            self._notify_event_locked(
                event=EVENT_ACQUISITION_HALTED,
                dedupe_key=f"acquisition_halted:{reason}",
                subject="Acquisition halted",
                lines=[
                    "LabDAQ acquisition entered a terminal failed state.",
                    f"Reason: {self._acq_failure_reason}",
                    f"Restart attempts in active window: {len(self._acq_restart_budget.attempts)}",
                ],
            )
            if self._acq_process is not None and self._acq_process.is_alive():
                if self._acq_stop_event is not None:
                    self._acq_stop_event.set()
                self._acq_process.join(timeout=2.0)
                if self._acq_process.is_alive():
                    self._acq_process.terminate()
                    self._acq_process.join(timeout=1.0)
            self._acq_process = None
            self._acq_stop_event = None
            self._acq_last_heartbeat = None
            self._acq_last_heartbeat_s = None
            self._acq_last_progress_s = None
            self._acq_last_progress_value = None
            self._acq_watchdog_armed = False
            self._close_metrics_writer_locked()
            return

        if self._acq_next_restart_allowed_s <= 0:
            next_attempt = len(self._acq_restart_budget.attempts) + 1
            delay_s = _acq_restart_delay_s(next_attempt)
            self._acq_state = "restarting"
            self._acq_failure_reason = reason
            self._acq_next_restart_allowed_s = now_s + delay_s
            logger.warning(
                "Acquisition restart scheduled in %.1fs reason=%s next_attempt=%d",
                delay_s,
                reason,
                next_attempt,
            )
            self._record_event_locked(
                "acquisition_restart_scheduled",
                {
                    "reason": reason,
                    "next_attempt": next_attempt,
                    "delay_s": delay_s,
                },
            )
            self._notify_event_locked(
                event=EVENT_ACQUISITION_ERROR,
                dedupe_key=f"acquisition_error:{reason}",
                subject="Acquisition error detected",
                lines=[
                    "Supervisor scheduled an acquisition restart.",
                    f"Reason: {reason}",
                    f"Next restart attempt: {next_attempt}",
                    f"Restart delay: {delay_s:.1f} s",
                ],
            )
            return

        self._acq_restart_budget.record(now_s)
        self._acq_next_restart_allowed_s = 0.0
        self._acq_state = "restarting"
        self._run_context = self._run_context.with_restart_attempt(
            self._run_context.restart_attempt + 1
        )

        try:
            if self._acq_process and self._acq_process.is_alive():
                if self._acq_stop_event is not None:
                    self._acq_stop_event.set()
                self._acq_process.join(timeout=2.0)
                if self._acq_process.is_alive():
                    self._acq_process.terminate()
                    self._acq_process.join(timeout=1.0)
            self._acq_process = None
            self._acq_stop_event = None

            self._acq_last_heartbeat = None
            self._acq_last_heartbeat_s = None
            self._acq_last_progress_s = None
            self._acq_last_progress_value = None
            self._acq_heartbeat_drop_count = 0
            self._acq_device_health_summary = {}
            self._acq_device_health = {}
            self._acq_device_state_cache = {}
            self._acq_watchdog_armed = False
            self._acq_launch_started_s = now_s

            process = self._start_acquisition_process_locked()
        except Exception as exc:
            self._acq_consecutive_restart_failures += 1
            next_attempt = len(self._acq_restart_budget.attempts) + 1
            delay_s = _acq_restart_delay_s(next_attempt)
            self._acq_next_restart_allowed_s = now_s + delay_s
            self._acq_state = "restarting"
            self._acq_failure_reason = f"{reason}:restart_launch_failed:{exc}"
            logger.exception("Failed to restart acquisition process: %s", exc)
            self._record_event_locked(
                "acquisition_restart_failed",
                {
                    "reason": reason,
                    "next_attempt": next_attempt,
                    "delay_s": delay_s,
                    "error": str(exc),
                },
            )
            return

        self._acq_failure_reason = reason
        self._acq_consecutive_restart_failures = 0
        self._acq_next_restart_allowed_s = 0.0
        logger.warning(
            "Restarted acquisition process pid=%s reason=%s restart_attempt=%s",
            process.pid,
            reason,
            self._run_context.restart_attempt,
        )
        self._record_event_locked(
            "acquisition_restarted",
            {
                "reason": reason,
                "acq_pid": process.pid,
                "restart_attempt": self._run_context.restart_attempt,
            },
        )

    def _monitor_ui_lease_locked(self) -> None:
        if self._acq_state != "running":
            return
        if not self._ui_lease_enabled:
            return
        if self._ui_last_lease_s is None:
            return
        now_s = time.time()
        if (now_s - self._ui_last_lease_s) <= UI_LEASE_TIMEOUT_S:
            return

        self._ui_state = "recovering"
        if now_s < self._ui_next_restart_allowed_s:
            return
        self._attempt_ui_restart_locked(reason="lease_timeout")

    def _attempt_ui_restart_locked(self, reason: str) -> tuple[bool, str]:
        now_s = time.time()
        if not self._ui_restart_budget.can_attempt(now_s):
            self._ui_state = "unavailable"
            self._record_event_locked(
                "ui_restart_budget_exhausted",
                {
                    "reason": reason,
                    "restart_attempts_window": len(self._ui_restart_budget.attempts),
                },
            )
            return False, "ui_restart_budget_exhausted"

        cmd = list(self._ui_command or build_labdaq_command("gui"))
        try:
            proc = spawn_detached_command(cmd)
        except Exception as exc:
            self._ui_consecutive_restart_failures += 1
            delay_s = min(
                RESTART_BACKOFF_CAP_S,
                float(2 ** max(0, self._ui_consecutive_restart_failures - 1)),
            )
            self._ui_next_restart_allowed_s = now_s + delay_s
            self._ui_restart_budget.record(now_s)
            self._ui_state = "recovering"
            self._record_event_locked(
                "ui_restart_failed",
                {"reason": reason, "error": str(exc), "next_retry_s": delay_s},
            )
            return False, f"ui_restart_failed:{exc}"

        self._ui_restart_budget.record(now_s)
        self._ui_pid = proc.pid
        self._ui_consecutive_restart_failures += 1
        delay_s = min(
            RESTART_BACKOFF_CAP_S,
            float(2 ** max(0, self._ui_consecutive_restart_failures - 1)),
        )
        self._ui_next_restart_allowed_s = now_s + delay_s
        self._ui_state = "recovering"
        logger.warning("Restarted UI pid=%s reason=%s", proc.pid, reason)
        self._record_event_locked(
            "ui_restarted",
            {"reason": reason, "ui_pid": proc.pid, "next_retry_s": delay_s},
        )
        return True, "ui_restart_triggered"

    def _open_metrics_writer_locked(self) -> None:
        self._close_metrics_writer_locked()
        if self._run_context is None:
            return
        try:
            self._metrics_writer = RunMetricsCsvWriter(
                run_id=self._run_context.run_id,
                base_dir=self._metrics_base_dir,
            )
            self._event_writer = RunEventJsonlWriter(
                run_id=self._run_context.run_id,
                base_dir=self._metrics_base_dir,
            )
            self._last_metrics_write_s = 0.0
        except Exception as exc:
            logger.warning("Failed opening supervisor metrics CSV: %s", exc)
            self._metrics_writer = None
            self._event_writer = None

    def _close_metrics_writer_locked(self) -> None:
        if self._metrics_writer is not None:
            self._metrics_writer.close()
            self._metrics_writer = None
        if self._event_writer is not None:
            self._event_writer.close()
            self._event_writer = None

    def _configure_notifications_locked(
        self,
        config: Any,
        *,
        runtime_secrets: dict[str, Any] | None = None,
    ) -> None:
        self._close_notifications_locked()
        runtime_secrets = runtime_secrets or {}
        smtp_password = runtime_secrets.get("smtp_password")
        if smtp_password is not None:
            smtp_password = str(smtp_password)
        self._notification_manager = build_notification_manager(
            config,
            smtp_password=smtp_password,
        )
        self._device_fault_alert_open.clear()

    def _close_notifications_locked(self) -> None:
        manager = self._notification_manager
        self._notification_manager = None
        self._device_fault_alert_open.clear()
        if manager is None:
            return
        try:
            manager.close()
        except Exception as exc:
            logger.debug("Failed closing notification manager: %s", exc)

    def _notify_event_locked(
        self,
        *,
        event: str,
        dedupe_key: str,
        subject: str,
        lines: list[str],
    ) -> None:
        if self._notification_manager is None:
            return
        body = self._build_notification_body_locked(lines)
        try:
            self._notification_manager.submit(
                event=event,
                subject=subject,
                body=body,
                dedupe_key=dedupe_key,
            )
        except Exception as exc:
            logger.debug("Failed queueing notification event=%s error=%s", event, exc)

    def _build_notification_body_locked(self, lines: list[str]) -> str:
        base_lines = [
            f"Host: {socket.gethostname()}",
            f"Run ID: {self._run_context.run_id if self._run_context else '-'}",
            f"Session ID: {self._run_context.session_id if self._run_context else '-'}",
            f"Restart Attempt: {self._run_context.restart_attempt if self._run_context else '-'}",
            f"Config Path: {self._config_path or '-'}",
            f"Acquisition State: {self._acq_state}",
            f"UI State: {self._ui_state}",
            f"Metrics CSV: {self._metrics_writer.path if self._metrics_writer else '-'}",
            f"Events JSONL: {self._event_writer.path if self._event_writer else '-'}",
            "",
        ]
        return "\n".join(base_lines + [str(line) for line in lines if str(line).strip()])

    def _sample_cpu_rss_mb(
        self,
        pid: int | None,
        *,
        supervisor: bool = False,
    ) -> tuple[float | None, float | None]:
        if pid is None or psutil is None:
            return None, None
        try:
            process = self._ps_supervisor if supervisor else psutil.Process(pid)
            if process is None:
                return None, None
            cpu_pct = float(process.cpu_percent(interval=None))
            rss_mb = float(process.memory_info().rss) / (1024.0 * 1024.0)
            return cpu_pct, rss_mb
        except Exception:
            return None, None

    def _write_metrics_locked(self, *, now_s: float) -> None:
        if self._metrics_writer is None or self._run_context is None:
            return
        if now_s - self._last_metrics_write_s < METRICS_SAMPLING_INTERVAL_S:
            return

        acq_pid = self._acq_process.pid if self._acq_process else None
        acq_alive = bool(self._acq_process and self._acq_process.is_alive())
        hb = self._acq_last_heartbeat or {}
        recorder_hb = self._recorder_last_heartbeat or {}
        heartbeat_age_s = (
            (now_s - self._acq_last_heartbeat_s) if self._acq_last_heartbeat_s is not None else None
        )
        progress_age_s = (
            (now_s - self._acq_last_progress_s) if self._acq_last_progress_s is not None else None
        )

        sup_cpu, sup_rss = self._sample_cpu_rss_mb(os.getpid(), supervisor=True)
        acq_cpu, acq_rss = self._sample_cpu_rss_mb(acq_pid)
        ui_cpu, ui_rss = self._sample_cpu_rss_mb(self._ui_pid)

        row = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "run_id": self._run_context.run_id,
            "restart_attempt": self._run_context.restart_attempt,
            "acq_state": self._acq_state,
            "acq_alive": acq_alive,
            "acq_pid": acq_pid,
            "acq_failure_reason": self._acq_failure_reason,
            "acq_watchdog_heartbeat_age_s": heartbeat_age_s,
            "acq_watchdog_progress_age_s": progress_age_s,
            "acq_bus_published": hb.get("bus_published"),
            "acq_bus_reliable_published": hb.get("bus_reliable_published"),
            "acq_bus_enqueued": hb.get("bus_enqueued"),
            "acq_bus_dropped": hb.get("bus_dropped"),
            "acq_bus_subscribers": hb.get("bus_subscribers"),
            "acq_bus_hot_subscriber": (hb.get("bus_subscriber_summary") or {}).get(
                "hot_subscriber"
            ),
            "acq_bus_hot_queue_fill_pct": (hb.get("bus_subscriber_summary") or {}).get(
                "hot_queue_fill_pct"
            ),
            "acq_bus_best_effort_dropped_total": (hb.get("bus_subscriber_summary") or {}).get(
                "best_effort_dropped_total"
            ),
            "acq_bus_reliable_blocked_puts_total": (hb.get("bus_subscriber_summary") or {}).get(
                "reliable_blocked_puts_total"
            ),
            "acq_heartbeat_drop_count": self._acq_heartbeat_drop_count,
            "acq_plugin_workers": (hb.get("plugin_workers_summary") or {}).get("workers"),
            "acq_plugin_buffered_batches": (hb.get("plugin_workers_summary") or {}).get(
                "buffered_batches"
            ),
            "acq_plugin_blocked_puts": (hb.get("plugin_workers_summary") or {}).get("blocked_puts"),
            "acq_plugin_total_processed": (hb.get("plugin_workers_summary") or {}).get(
                "total_processed"
            ),
            "acq_plugin_total_dropped": (hb.get("plugin_workers_summary") or {}).get(
                "total_dropped"
            ),
            "acq_devices_total": self._acq_device_health_summary.get("devices_total"),
            "acq_devices_healthy": self._acq_device_health_summary.get("devices_healthy"),
            "acq_devices_degraded": self._acq_device_health_summary.get("devices_degraded"),
            "acq_devices_restarting": self._acq_device_health_summary.get("devices_restarting"),
            "acq_devices_unavailable": self._acq_device_health_summary.get("devices_unavailable"),
            "acq_restart_cooldown_remaining_s": (
                max(0.0, self._acq_next_restart_allowed_s - now_s)
                if self._acq_next_restart_allowed_s > 0
                else 0.0
            ),
            "recorder_rows_written": (recorder_hb.get("writer") or {}).get("rows_written"),
            "recorder_buffered_batches": (recorder_hb.get("writer") or {}).get("buffered_batches"),
            "recorder_last_flush_age_s": (recorder_hb.get("writer") or {}).get("last_flush_age_s"),
            "recorder_flush_count": (recorder_hb.get("writer") or {}).get("flush_count"),
            "recorder_fsync_count": (recorder_hb.get("writer") or {}).get("fsync_count"),
            "recorder_write_errors": (recorder_hb.get("writer") or {}).get("write_errors"),
            "supervisor_cpu_pct": sup_cpu,
            "supervisor_rss_mb": sup_rss,
            "acq_cpu_pct": acq_cpu,
            "acq_rss_mb": acq_rss,
            "ui_cpu_pct": ui_cpu,
            "ui_rss_mb": ui_rss,
            "ui_state": self._ui_state,
            "ui_pid": self._ui_pid,
        }
        try:
            self._metrics_writer.write_row(row)
            self._last_metrics_write_s = now_s
        except Exception as exc:
            logger.warning("Failed writing supervisor metrics row: %s", exc)

    def _stop_acquisition_locked(self, reason: str) -> None:
        self._stop_live_plot_processes_locked()
        process = self._acq_process
        stop_event = self._acq_stop_event
        if stop_event is not None:
            stop_event.set()

        if process and process.is_alive():
            process.join(timeout=8.0)
            if process.is_alive():
                process.terminate()
                process.join(timeout=3.0)

        self._acq_process = None
        self._acq_stop_event = None
        self._stop_psu_locked(reason=f"run_stopped:{reason}")
        self._stop_recorder_locked()
        self._acq_state = "stopped"
        self._acq_failure_reason = reason
        self._acq_consecutive_restart_failures = 0
        self._acq_next_restart_allowed_s = 0.0
        self._acq_last_heartbeat = None
        self._acq_last_heartbeat_s = None
        self._acq_last_progress_s = None
        self._acq_last_progress_value = None
        self._acq_heartbeat_drop_count = 0
        self._acq_device_health_summary = {}
        self._acq_device_health = {}
        self._acq_device_state_cache = {}
        self._acq_watchdog_armed = False
        self._acq_launch_started_s = None
        self._recorder_state = "disabled"
        self._recorder_failure_reason = None
        self._recorder_last_heartbeat = None
        self._recorder_last_heartbeat_s = None
        self._recorder_heartbeat_drop_count = 0
        self._recorder_output_path = None
        self._live_plot_specs = []
        self._live_plot_processes = []
        self._psu_state = "disabled"
        self._psu_failure_reason = None
        self._psu_last_heartbeat = None
        self._psu_last_heartbeat_s = None
        self._psu_heartbeat_drop_count = 0
        self._psu_session_request = None
        self._psu_crash_report_path = None
        self._run_started_at = None
        self._run_context = None
        self._config_path = None
        self._metrics_base_dir = None
        self._ui_lease_enabled = False
        self._ui_last_lease_s = None
        self._ui_state = "idle"
        self._record_event_locked("run_stopped", {"reason": reason})
        self._close_metrics_writer_locked()
        self._close_notifications_locked()
        logger.info("Acquisition stopped reason=%s", reason)

    def _stop_psu_locked(self, *, reason: str) -> None:
        process = self._psu_process
        stop_event = self._psu_stop_event
        if stop_event is not None:
            stop_event.set()
        if process is not None and process.is_alive():
            process.join(timeout=5.0)
            if process.is_alive():
                process.terminate()
                process.join(timeout=2.0)
        self._psu_process = None
        self._psu_stop_event = None
        self._psu_command_queue = None
        self._psu_state = "stopped" if self._psu_session_request is not None else "disabled"
        self._psu_failure_reason = None if reason == "operator_stop" else reason
        self._psu_last_heartbeat = None
        self._psu_last_heartbeat_s = None
        self._psu_heartbeat_drop_count = 0
        self._psu_session_request = None
        self._psu_crash_report_path = None

    def _log_device_health_transitions(self, device_health: dict[str, dict[str, Any]]) -> None:
        for device_id, payload in device_health.items():
            state = str(payload.get("state") or "").strip().lower()
            if not state:
                continue
            prev_state = self._acq_device_state_cache.get(device_id)
            if prev_state == state:
                continue
            self._acq_device_state_cache[device_id] = state
            reason = payload.get("last_error_kind") or payload.get("last_restart_reason") or "-"
            consecutive_errors = payload.get("consecutive_errors")
            restart_attempt = payload.get("restart_attempt")
            if state == "healthy":
                self._device_fault_alert_open.discard(device_id)
                logger.info(
                    "Device health transition device=%s state=%s prev_state=%s errors=%s restart_attempt=%s reason=%s",
                    device_id,
                    state,
                    prev_state or "-",
                    consecutive_errors,
                    restart_attempt,
                    reason,
                )
            elif state in {"degraded", "restarting"}:
                logger.warning(
                    "Device health transition device=%s state=%s prev_state=%s errors=%s restart_attempt=%s reason=%s",
                    device_id,
                    state,
                    prev_state or "-",
                    consecutive_errors,
                    restart_attempt,
                    reason,
                )
                if (
                    prev_state in {None, "healthy"}
                    and device_id not in self._device_fault_alert_open
                ):
                    self._notify_event_locked(
                        event=EVENT_DEVICE_STOPPED_RESPONDING,
                        dedupe_key=f"device_fault:{device_id}",
                        subject=f"Device issue detected: {device_id}",
                        lines=[
                            "A device transitioned out of healthy state during acquisition.",
                            f"Device: {device_id}",
                            f"New state: {state}",
                            f"Previous state: {prev_state or '-'}",
                            f"Reason: {reason}",
                            f"Consecutive errors: {consecutive_errors}",
                            f"Restart attempt: {restart_attempt}",
                        ],
                    )
                    self._device_fault_alert_open.add(device_id)
            else:
                logger.error(
                    "Device health transition device=%s state=%s prev_state=%s errors=%s restart_attempt=%s reason=%s",
                    device_id,
                    state,
                    prev_state or "-",
                    consecutive_errors,
                    restart_attempt,
                    reason,
                )
                self._notify_event_locked(
                    event=EVENT_DEVICE_UNABLE_TO_RESTART,
                    dedupe_key=f"device_unavailable:{device_id}:{reason}",
                    subject=f"Device unavailable: {device_id}",
                    lines=[
                        "A device could not be recovered and is now unavailable.",
                        f"Device: {device_id}",
                        f"Previous state: {prev_state or '-'}",
                        f"Reason: {reason}",
                        f"Consecutive errors: {consecutive_errors}",
                        f"Restart attempt: {restart_attempt}",
                    ],
                )
                self._device_fault_alert_open.add(device_id)
            self._record_event_locked(
                "device_health_transition",
                {
                    "device_id": device_id,
                    "state": state,
                    "prev_state": prev_state,
                    "consecutive_errors": consecutive_errors,
                    "restart_attempt": restart_attempt,
                    "reason": reason,
                },
            )

    def _publish_service_event_locked(self, service_event: ServiceEvent) -> None:
        self._observability_publisher.publish_event(service_event)
        self._write_service_event_locked(service_event)

    def _record_observed_service_event_locked(self, service_event: ServiceEvent) -> None:
        self._write_service_event_locked(service_event)

    def _write_service_event_locked(self, service_event: ServiceEvent) -> None:
        if self._event_writer is None:
            return
        event_payload = dict(service_event.payload)
        event_payload.update(
            {
                "service_kind": service_event.identity.kind.value,
                "service_instance_id": service_event.identity.instance_id,
                "service_group_id": service_event.identity.group_id,
                "severity": service_event.severity,
            }
        )
        try:
            self._event_writer.write_event(service_event.event, event_payload)
        except Exception as exc:
            logger.debug("Failed writing event '%s': %s", service_event.event, exc)

    def _record_event_locked(self, event: str, payload: dict[str, Any]) -> None:
        service_event = ServiceEvent(
            identity=ServiceIdentity(
                kind=ServiceKind.SUPERVISOR,
                instance_id="supervisor-main",
                display_name="Supervisor",
                run_scoped=False,
            ),
            event=str(event),
            timestamp_s=time.time(),
            severity="warning" if "failed" in event or "error" in event else "info",
            run_id=self._run_context.run_id if self._run_context else None,
            session_id=self._run_context.session_id if self._run_context else None,
            restart_attempt=self._run_context.restart_attempt if self._run_context else None,
            payload=dict(payload),
        )
        self._publish_service_event_locked(service_event)


def run_supervisor_server(endpoint: str = CONTROL_ENDPOINT) -> None:
    runtime = SupervisorRuntime(control_endpoint=endpoint)
    runtime.start()
    try:
        import zmq  # type: ignore
    except Exception as exc:  # pragma: no cover
        runtime.shutdown()
        raise RuntimeError("pyzmq is required for supervisor control server") from exc
    context = zmq.Context()
    socket = context.socket(zmq.REP)
    try:
        if hasattr(zmq, "LINGER"):
            socket.setsockopt(zmq.LINGER, 0)
        if hasattr(zmq, "RCVTIMEO"):
            socket.setsockopt(zmq.RCVTIMEO, 250)
        socket.bind(endpoint)
        logger.info("Supervisor listening on %s", endpoint)
        while not runtime._shutdown.is_set():  # type: ignore[attr-defined]
            try:
                raw = socket.recv()
            except Exception as exc:
                again_exc = getattr(zmq, "Again", None)
                if again_exc is not None and isinstance(exc, again_exc):
                    continue
                if runtime._shutdown.is_set():  # type: ignore[attr-defined]
                    break
                logger.warning("Supervisor control receive failed: %s", exc)
                continue
            command = ""
            try:
                message = json.loads(raw.decode("utf-8"))
                command = str(message.get("command", ""))
                payload = message.get("payload", {})
                if not isinstance(payload, dict):
                    payload = {}
            except Exception:
                response = {"ok": False, "error": "invalid_request"}
            else:
                response = runtime.handle_command(command, payload)
            socket.send(json.dumps(response, separators=(",", ":")).encode("utf-8"))
            if command == COMMAND_SHUTDOWN_SUPERVISOR and response.get("ok"):
                break
    finally:
        try:
            socket.close()
        except Exception:
            pass
        try:
            context.term()
        except Exception:
            pass
        runtime.shutdown()
