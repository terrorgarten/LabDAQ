# Reliability Implementation Summary (2026-03-03)

## Scope Completed

This document summarizes reliability and observability work implemented after the acquisition failure incident where:
- acquisition stalled first (`watchdog:progress_timeout`)
- repeated restart attempts then failed (`watchdog:heartbeat_timeout`)
- restart budget exhausted, run failed.

Implemented goals:
- Add device-level health heartbeat and restart behavior.
- Improve supervisor restart strategy for slow acquisition startup.
- Improve postmortem observability (structured events + richer metrics).
- Surface device health in UI Debug Monitor.
- Normalize reliability logging/events and status fields.

---

## Incident-Driven Root Cause Hypothesis

From provided logs:
- The first visible failure was a **progress stall** while process remained alive.
- Process-level watchdog restarts were attempted too aggressively relative to startup/recovery duration.
- Lack of per-device health in supervisor telemetry obscured whether one device caused global no-progress.

Mitigation implemented:
- staged acquisition restart cooldowns (`20,30,40,50,60s`)
- device-level health and restart signals
- structured supervisor reliability events
- status/metrics fields exposing cooldown and device states.

---

## Implemented Changes

### 1) Supervisor Acquisition Restart Timing

File: `src/core/services/supervisor.py`

- Added staged cooldown schedule:
  - `ACQ_RESTART_DELAY_SCHEDULE = (20.0, 30.0, 40.0, 50.0, 60.0)`
- Added helper:
  - `_acq_restart_delay_s(next_attempt_number)`
- Restart flow now:
  - schedules restart first with delay and reason
  - retries only when cooldown expires
  - keeps run in `restarting` until attempt is performed.
- Added `acq_restart_cooldown_remaining_s` to:
  - `status_snapshot()`
  - supervisor metrics CSV row.

### 2) Structured Reliability Event Stream (JSONL)

File: `src/core/services/supervisor.py`

- Added `RunEventJsonlWriter`.
- New run-scoped event log file:
  - `data/metrics/<timestamp>_<run_id>_supervisor_events.jsonl`
- Events emitted for:
  - run lifecycle (`run_started`, `run_stop_requested`, `run_stopped`)
  - acquisition exits/restarts (`acquisition_process_exit`, `acquisition_restart_scheduled`, `acquisition_restart_failed`, `acquisition_restarted`, `acquisition_restart_budget_exhausted`)
  - UI restart lifecycle (`ui_restart_failed`, `ui_restarted`, `ui_restart_budget_exhausted`)
  - device state transitions (`device_health_transition`)
  - heartbeat queue pressure (`acquisition_heartbeat_drop_count_increased`).

### 3) Device Health Domain Model

Files:
- `src/core/health/device_health.py`
- `src/core/health/__init__.py`

- Added device health state enum:
  - `healthy`, `degraded`, `restarting`, `unavailable`
- Added `DeviceHealthSnapshot` with:
  - heartbeat/success/error ages
  - consecutive errors
  - restart attempts/budget usage
  - last error kind/message
  - publish and RTT counters.
- Added `DeviceHealthRegistry` with thread-safe update APIs:
  - `ensure_device`, `mark_heartbeat`, `mark_started`, `mark_success`, `mark_error`, `mark_restart_scheduled`, `mark_unavailable`, `snapshot`, `summary`.
- Added staleness-derived effective state:
  - `heartbeat_stale_s`
  - `success_stale_s`
  - stale healthy devices are surfaced as `degraded`.

### 4) Reliability Config in System Model

File: `src/core/config/models.py`

- Added:
  - `DeviceReliabilityConfig`
  - `ReliabilityConfig`
  - `SystemConfig.reliability`
- Added fields:
  - `heartbeat_interval_s`
  - `progress_timeout_s`
  - `max_consecutive_errors_before_restart`
  - `restart_max_attempts`
  - `restart_window_s`
  - `restart_delay_schedule_s` (validated > 0, non-empty)
- Added `devices[].critical` flag (default `true`) for future quorum/escalation policy.

### 5) Device Worker Reliability Behavior

File: `src/core/acquisition/worker.py`

- Added device-level restart policy with budget window and delay schedule.
- Worker now:
  - emits periodic heartbeat to health registry
  - marks success/error/restart/unavailable transitions
  - detects progress stalls and schedules device restart
  - attempts restart via `stop_acquisition()` + `start_acquisition()`
  - marks device unavailable on restart budget exhaustion.
- `_publish()` now returns counters used for health metrics.

Important regression fix:
- Error-streak-triggered restart is now enabled only when explicitly configured via `max_consecutive_errors_before_restart`.
- Default/legacy behavior continues retrying without forced restart.

Timing correctness fix:
- Once restart is scheduled, worker bypasses long fault-backoff sleep and returns quickly to restart loop.

### 6) Orchestrator Integration

File: `src/core/acquisition/orchestrator.py`

- Creates `DeviceHealthRegistry` with thresholds derived from reliability config.
- Ensures each discovered device is registered in health registry.
- Passes reliability config and health registry into each `DeviceWorker`.
- Exposes:
  - `device_health_snapshot()`
  - `device_health_summary()`
- Binds device health provider to UI sink via duck typing (`set_device_health_provider`).

### 7) Acquisition Heartbeat Payload Extension

File: `src/core/services/acquisition_service.py`

- Heartbeat now includes:
  - `device_health_summary`
  - `device_health`
  - `heartbeat_drop_count`
- Continues to include bus progress and counters.

### 8) Supervisor Status + Metrics Surface

File: `src/core/services/supervisor.py`

- `status_snapshot()` now includes:
  - `acq_device_health_summary`
  - `acq_device_health`
  - `acq_restart_cooldown_remaining_s`
  - `acq_heartbeat_drop_count`
  - `events_jsonl_path`
- Supervisor CSV metrics fields expanded with:
  - `acq_heartbeat_drop_count`
  - `acq_devices_total`
  - `acq_devices_healthy`
  - `acq_devices_degraded`
  - `acq_devices_restarting`
  - `acq_devices_unavailable`
  - `acq_restart_cooldown_remaining_s`
- Device transition logs normalized to key/value style with consistent event naming.

### 9) Debug Monitor Device Observability

Files:
- `src/core/sinks/ui/sink.py`
- `src/core/sinks/ui/view.py`

- Added backend provider hook:
  - `set_device_health_provider(...)`
- Metrics payload now includes:
  - `device_health_summary`
  - `device_health_rows`
  - flattened device counts.
- Debug Monitor now has a `Device Heartbeats` section:
  - columns: `Device`, `State`, `Last OK (s)`, `Errors`, `Restart #`, `Last Error`
  - state color coding:
    - green: healthy
    - yellow: degraded/restarting
    - red: unavailable.
- Debug metrics CSV now always writes device counters (not only when debug window is open).

---

## Documentation Updated

- `README.md`
  - added reliability config section and output artifacts.
- `docs/MONITORING.md`
  - added reliability postmortem data guidance.
- `docs/ACQ_SUPERVISOR_ZMQ_PLAN.md`
  - updated heartbeat model, staged restart behavior, and event telemetry.
- `docs/DEVICE_HEARTBEAT_RESTART_PLAN.md`
  - aligned config names and implemented observability architecture.

---

## Validation and Testing

### Passed

- `py_compile` on all modified modules.
- `tests/core/test_device_worker_faults.py`
- `tests/core/test_device_health_registry.py`
- Additional scripted sanity checks executed for:
  - supervisor staged restart scheduling and execution
  - heartbeat payload surface into supervisor status
  - simulated device-offline progression to `unavailable`.

### Environment Limitation

- `tests/core/test_supervisor_budget.py` could not be run end-to-end in this environment due Windows ACL permission errors from pytest temp-dir cleanup (`WinError 5`).
- Functional supervisor restart semantics were validated through direct scripted checks instead.

---

## Current Operational Expectations

When manually shutting down/unplugging a device during a run:
- Device should transition:
  - `healthy -> degraded -> restarting -> unavailable` (if restart budget exhausted)
- Other devices should continue if healthy.
- Supervisor process should remain running unless process-level watchdog conditions are met.
- Debug Monitor should show device state changes in near-real time.

Postmortem artifacts per run:
- `*_supervisor_metrics.csv`
- `*_supervisor_events.jsonl`
- `ui_debug_metrics*.csv` (if enabled)

---

## Remaining Gaps / Next Phase

1. Enforce `devices[].critical` escalation policy:
   - process-level failure only when required-device quorum is lost.
2. Add dedicated tests around orchestrator + supervisor integration for device criticality policy.
3. Run long soak test with scripted/manual device shutdown scenarios and validate event/metric consistency over multi-day runtime.

---

## Notes

- `docs/BUGFIXES.md` was explicitly excluded from this implementation pass per operator request.
