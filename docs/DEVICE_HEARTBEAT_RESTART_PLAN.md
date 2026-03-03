# Device Heartbeats and Device-Level Recovery Plan

## Context
- Incident run: `acq-svc-20260227T173258660242Z-4260`.
- Failure timeline:
  - acquisition stalled first (`watchdog:progress_timeout`)
  - then repeated restart attempts hit `watchdog:heartbeat_timeout`
  - restart budget exhausted -> full run failure.
- Existing architecture (README + `docs/ACQ_SUPERVISOR_ZMQ_PLAN.md`) is supervisor-owned process lifecycle with only acquisition-level heartbeat/progress.

## What Likely Failed First
- The first failure was a **global publish stall** (no bus progress for > `PROGRESS_TIMEOUT_S`).
- Current code allows many driver read paths to return `{}` repeatedly on error/empty buffer; this can stall progress without immediate process crash.
- There is no per-device liveness model in supervisor telemetry, so root cause is hidden behind one aggregate counter (`bus_published`).
- Recovery then failed because process-level watchdog retries were too aggressive for long startup/reinit conditions.

## Target Outcome
- A single temporary/permanent device failure must not kill the whole run.
- Device failures should be visible and recoverable independently.
- Debug monitor must show device heartbeat/health state in real time.
- Acquisition process restarts should be reserved for global/system failures, not single-device faults.

## Scope
- Add device heartbeat and device restart policy inside acquisition service.
- Extend acquisition heartbeat payload to include device-health summary.
- Surface device-health diagnostics in debug monitor UI.
- Keep current supervisor/acquisition ownership boundaries (no UI-owned workers).

## Design

### 1) Device Health Model
Add a typed per-device health snapshot (new module, e.g. `src/core/health/device_health.py`):
- `device_id`
- `state`: `healthy | degraded | restarting | unavailable`
- `last_success_s`
- `last_error_s`
- `consecutive_errors`
- `restart_attempt`
- `last_error_kind`
- `last_error_message`
- `read_rtt_ms`
- `published_samples_total`

### 2) Worker Instrumentation
In `DeviceWorker`:
- Track last successful publish timestamp and counters.
- Record timeout/session/other errors in local health state.
- Emit health updates to an acquisition-local registry (`DeviceHealthRegistry`) at 1 Hz max.
- Distinguish:
  - transient read error (recovering)
  - no-progress stale condition
  - restart in progress
  - unavailable after budget exhaustion.

### 3) Device-Level Restart Policy
Inside acquisition service/orchestrator (not supervisor):
- Soft recovery:
  - trigger when per-device `no_success_age > device_progress_timeout_s` (e.g. 30s).
  - call `driver.stop_acquisition()` then `driver.start_acquisition()` for that device worker.
- Hard recovery:
  - after `N` soft failures, recreate session/driver for that device and reconfigure channels.
- Device budget:
  - e.g. `5 attempts / 10 min` per device.
  - on exhaustion: mark device `unavailable`, continue run with remaining devices.
- Escalate to acquisition-process restart only if:
  - all required devices unavailable, or
  - global bus heartbeat/loop failure indicates process-level fault.

### 4) Acquisition Heartbeat Extension
Extend payload in `run_acquisition_service()`:
- keep existing global fields.
- add summary fields:
  - `devices_total`
  - `devices_healthy`
  - `devices_degraded`
  - `devices_restarting`
  - `devices_unavailable`
- add compact per-device map:
  - `device_health`: `{device_id: {...minimal status...}}`.

### 5) Supervisor Surface
Supervisor stores latest device snapshot from acquisition heartbeat:
- expose in `status_snapshot()`.
- write summary counters to supervisor metrics CSV.
- write structured reliability events (including device transitions and restart actions) to run-scoped JSONL:
  - `data/metrics/<timestamp>_<run_id>_supervisor_events.jsonl`.

### 6) Debug Monitor Integration
Add a new **Devices** section in `DebugMonitorWindow`:
- table columns: `Device`, `State`, `Last OK (s)`, `Errors`, `Restart #`, `Last Error`.
- color coding:
  - green: healthy
  - yellow: degraded/restarting
  - red: unavailable.
- keep current queue/lag charts; add device summary badges:
  - `H/D/R/U` counts.

Data path for this window:
- use existing `metrics_queue` payload from backend (`PyQtGraphSink._start_metrics`).
- include `device_health_summary` and small `device_health_rows`.

## Configuration Additions
Add config fields (global defaults + per-device overrides):
- `reliability.device.heartbeat_interval_s` (default 1)
- `reliability.device.progress_timeout_s` (default 30)
- `reliability.device.max_consecutive_errors_before_restart` (default 5)
- `reliability.device.restart_max_attempts` (default 5)
- `reliability.device.restart_window_s` (default 600)
- `reliability.device.restart_delay_schedule_s` (default `[10, 20, 30, 45, 60]`)
- `devices[].critical` (default `true`)

## Implementation Phases
1. Phase A: Instrumentation only
   - device health model + worker tracking + heartbeat summary + debug table.
2. Phase B: Soft device restart
   - stop/start device acquisition within worker/orchestrator.
3. Phase C: Hard device restart
   - session/driver recreation with budgeting.
4. Phase D: Escalation policy
   - only restart full acquisition process when required-device quorum is lost.

## Validation Matrix
- transient device timeout recovers without acquisition-process restart.
- permanently disconnected device becomes `unavailable`; other devices keep logging.
- debug monitor shows device transitions in <=2s.
- no global run failure unless required-device policy says so.
- 72h soak with one injected device failure does not terminate acquisition.
