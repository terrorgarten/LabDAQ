# Reliability Phase 0 Baseline

## Goal
Establish a deterministic reliability baseline before supervisor/ZMQ rollout:
- explicit health states and transition rules
- runtime identity fields in logs (`run_id`, `session_id`, `restart_attempt`)
- repeatable failure-injection procedure
- clear pass/fail checklist

## Platform Assumptions
- Windows-only deployment.
- NI-VISA runtime is mandatory for acquisition runs.
- Single-host operation (lab PC).

## Implemented Phase 0 Artifacts
- Health model and watchdog rules:
  - `src/core/watchdog_policy.py`
- Runtime identity model:
  - `src/core/runtime_context.py`
- Runtime log context injection:
  - `src/core/logging_config.py`
- Run-context integration:
  - `src/cli.py`
  - `src/core/bench.py`
  - `src/ui/main_window.py`

## Health State Definitions
- `HEALTHY`: heartbeat and progress are within configured thresholds.
- `STALLED`: heartbeat exists but data progress is missing or stale.
- `FAILED`: heartbeat missing/expired or hard failure flag asserted.

## Transition Rules (Phase 0)
Input fields:
- `last_heartbeat_s`
- `last_progress_s`
- `hard_failure`
- thresholds:
  - `heartbeat_timeout_s`
  - `progress_timeout_s`

Rule order:
1. `hard_failure=True` -> `FAILED` (restart recommended).
2. Missing heartbeat -> `FAILED` (restart recommended).
3. `now - last_heartbeat_s > heartbeat_timeout_s` -> `FAILED` (restart recommended).
4. Missing progress with fresh heartbeat -> `STALLED` (no immediate restart).
5. `now - last_progress_s > progress_timeout_s` -> `STALLED` (restart recommended).
6. Otherwise -> `HEALTHY`.

Current defaults (Phase 0 baseline module values):
- `heartbeat_timeout_s = 10`
- `progress_timeout_s = 15`

Supervisor/UI lease specific policy values are defined in:
- `docs/ACQ_SUPERVISOR_ZMQ_PLAN.md`

## Logging Identity Contract
Every log line includes:
- `run_id`
- `session_id`
- `restart_attempt`

Default values when no run is active:
- `run_id=-`
- `session_id=-`
- `restart_attempt=-`

During run startup these are explicitly set using `RunContext`.

## Acceptance Checklist (Phase 0)
1. Health model and rules exist in code with tests.
2. Run/session/restart identity fields exist in logs for:
   - CLI run
   - benchmark run
   - Main UI run start
3. Log output remains readable and backward compatible.
4. Failure injection steps are executable on a Windows lab machine.
5. Test suite includes unit coverage for:
   - health-state transitions
   - runtime identity stability across attempts

## Reproducible Failure Injection (Windows)
Use a known configuration file (replace `<CFG>`):

### 1) Baseline run
```powershell
python -m src.cli run <CFG>
```
Expected:
- run starts
- logs include `[run=... sess=... att=0]`

### 2) Simulate hard process failure
Start run, then terminate process from another shell:
```powershell
Get-Process | Where-Object { $_.ProcessName -like '*python*' } | Select-Object Id,ProcessName
taskkill /PID <PID> /F
```
Expected:
- process exits immediately
- logs before exit contain runtime identity fields

### 3) Simulate NI-VISA dependency failure
Temporarily use an invalid VISA resource in config and start:
```powershell
python -m src.cli run <CFG_WITH_BAD_RESOURCE>
```
Expected:
- startup fails with explicit error
- logs contain runtime identity fields for the failed session

### 4) Benchmark identity verification
```powershell
python -m src.cli bench <CFG> --duration 15
```
Expected:
- benchmark logs include runtime identity fields
- run ends cleanly

## Notes
- This phase does not yet add supervisor-managed restart execution.
- Watchdog policies are codified now so supervisor implementation can reuse them directly in Phase 1/2.
