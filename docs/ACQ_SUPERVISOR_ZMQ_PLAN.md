# Acquisition Reliability Migration Plan (Supervisor + Watchdog + ZMQ)

## Status
Draft v9. Phase 0 + Phase 1 + Phase 2 implemented. Phase 3 data-plane/service separation implemented, with observability hardening in progress.

## Current Implementation Snapshot (2026-02-24)

### Implemented now
- Acquisition lifecycle is decoupled from Main UI ownership.
- Supervisor service exists and owns acquisition process start/stop/state.
- Control protocol exists on localhost (`127.0.0.1:5555`) with commands:
  - `ping`, `status`, `start_run`, `stop_run`, `ui_lease`, `restart_ui`, `shutdown_supervisor`.
- Main UI starts/stops runs via supervisor and sends UI lease heartbeats while run is active.
- Main UI intentional close flow:
  - warns user
  - requests `stop_run`
  - waits for stop confirmation before exit.
- Unexpected UI lease loss triggers supervisor UI restart attempts with:
  - exponential backoff (cap 60s)
  - restart budget (10 attempts / 5 min).
- Run snapshot mechanism implemented (`data/run_configs/run_snapshot_<timestamp>.yaml`).
- NI-VISA preflight check is executed before `start_run`.
- Runtime context IDs (`run_id`, `session_id`, `restart_attempt`) are propagated into logs.
- Emergency operator control exists via CLI `ctl` commands.
- Distribution build now provides:
  - `labdaq.exe` (GUI)
  - `labdaq-cli.exe` (console control).
- Phase 2 watchdog implementation:
  - acquisition heartbeat channel (service -> supervisor)
  - heartbeat timeout + progress timeout evaluation
  - automatic acquisition restart with staged cooldowns per attempt (`20s, 30s, 40s, 50s, 60s`)
  - acquisition restart budget enforcement (5 attempts / 10 min)
  - explicit FAILED state when restart budget exhausted.
- Minimal postmortem telemetry:
  - supervisor writes run-scoped metrics CSV in `data/metrics/`
  - includes process CPU/RSS (supervisor/acq/UI), watchdog ages, bus counters, restart cooldown, and device health summary counters
  - one row per second while run is active.
- Structured reliability events:
  - supervisor writes run-scoped JSONL (`*_supervisor_events.jsonl`)
  - includes restart scheduling/outcomes, budget exhaustion, acquisition exits, and device health transitions.
- Phase 2 production-hardening updates (2026-02-27):
  - startup rollback path added: if acquisition process spawn fails, supervisor returns explicit `start_failed:*` and restores clean `idle` state.
  - restart budgets are reset per new run start (no carry-over between independent runs).
  - restart-budget exhaustion now performs deterministic acquisition process cleanup (no lingering failed/hung process handle).

### Stabilization fixes already applied
- UI log view bounded (line count + per-message truncation).
- UI stutter fix:
  - supervisor polling/lease calls from UI thread now use short timeouts
  - idle status polling uses backoff when supervisor is unavailable.
- `shutdown_supervisor` now stops both runtime and TCP server loop.
- Frozen/EXE command launching fixed (`sys.executable <subcommand>` in frozen mode).

### Not implemented yet (still planned)
- Complete ZMQ data path migration hardening for live plot transport.
- Week soak validation and hardening matrix.
- PSU/control-device integration.

### Phase 3 progress implemented now
- Acquisition can publish `data.<signal_id>` over ZMQ when `stream.enabled=true`.
- Live plotting has a standalone `live-plot` service entrypoint that consumes only the ZMQ stream.
- Recorder has a standalone `recorder` service entrypoint that subscribes to the ZMQ data stream and writes CSV outside acquisition.
- Supervisor now owns recorder startup and grouped live-plot consumer startup; Main UI no longer launches plot child processes directly.
- Acquisition no longer owns plot windows or the authoritative CSV writer in the main runtime path.
- ZMQ publisher binding now happens before device/plugin workers start so external consumers can attach before first samples are emitted.
- Acquisition and recorder now emit the shared `ServiceHeartbeat` schema through a common managed-service runtime helper.
- Supervisor now owns a dedicated observability PUB endpoint for `status.service.*` and `event.service.*` topics.
- Main UI now consumes service heartbeats/events from the supervisor-owned ZMQ observability stream instead of periodic supervisor status polling.
- The old acquisition-owned UI sink/process path has been removed; supervisor -> standalone live-plot service is now the only plotting architecture.
- Supervisor-published acquisition heartbeats now carry device health details, restart cooldown state, bus subscriber detail, publisher stats, and plugin worker stats for downstream observers.
- Live-plot debug monitor now consumes the same supervisor observability stream and shows:
  - acquisition device health rows
  - service registry and recent service events
  - acquisition bus subscriber queue pressure
  - recent `data.*` traffic and per-topic message/sequence statistics
- Notification service now exposes queue/sent/failure counters through supervisor observability metrics for runtime transparency.

## Scope (Phase Order)
1. Decouple acquisition lifecycle from Main UI ownership (critical first).
2. Add supervisor + heartbeat watchdog for acquisition process.
3. Add ZMQ IPC for acquisition-to-live-plot data path.
4. Prove reliability on acquisition first.
5. PSU/control-device integration comes later (out of this phase).

## Confirmed Requirements
- System runs on a single host (lab PC).
- Deployment target is Windows-only.
- NI-VISA runtime/drivers are mandatory for acquisition startup.
- Main UI launches runs for operator UX.
- Supervisor owns lifecycle while run is active.
- Acquisition restart policy uses staged cooldowns (`20s, 30s, 40s, 50s, 60s`) with cap 60s.
- Restart creates a new CSV file.
- Live plot decimation remains in live plot UI.
- Week-long target: 40 devices @ 1 Hz, 72h plot window, decimation enabled.
- Closing Main UI ends the run (with warning if acquisition is active).
- No background acquisition when Main UI is intentionally closed by user.
- If Main UI crashes unexpectedly, acquisition continues and supervisor attempts UI restart.
- Fixed localhost ports are acceptable.
- If restart budget is exceeded, supervisor enters FAILED and requires manual operator action.
- UI lease timeout default: 15 seconds.
- Restart backoff cap: 60 seconds.
- If Main UI restart budget is exceeded, acquisition continues (`UI_UNAVAILABLE` state).
- Emergency operator control is provided via CLI control commands (`labdaq ctl`).
- UI restart budget default: max 10 attempts in 5 minutes.
- Acquisition restart budget default: max 5 attempts in 10 minutes.

## Remaining Clarifications
- No blocking architecture clarifications remain.

## Architecture Target

### Runtime Topology (single machine)
- `Main UI process`
  - config authoring
  - run commands (`start/stop/status`) to supervisor
  - emits UI session heartbeat/lease while run is active
- `Supervisor process` (single authority)
  - starts/stops acquisition service
  - starts/stops recorder service
  - starts/stops grouped live-plot consumer services
  - monitors acquisition process liveness
  - monitors UI lease and performs UI restart policy
  - restart policy with exponential backoff and restart budget
  - handles UI lease:
    - intentional close -> stop acquisition
    - unexpected lease loss -> keep acquisition running and attempt UI restart
- `Operator CLI control`
  - source/dev mode: `python -m src.cli ctl ...`
  - distributed mode: `labdaq-cli.exe ctl ...`
  - commands: `status`, `stop`, `restart-ui`, `ensure-supervisor`, `start-run`, `shutdown-supervisor`
- `Acquisition service process`
  - owns devices and plugin processing
  - publishes `data.*` over ZMQ
  - does not own plot windows or authoritative CSV persistence
- `Recorder service process`
  - subscribes to `data.*`
  - writes authoritative CSV output
  - reports heartbeat/status to supervisor
- `Live plot process(es)`
  - one process per configured plot group
  - consume only configured `data.<signal_id>` topics over ZMQ
  - local aggregation + decimation + rendering

### Principle
Acquisition execution must be process-isolated from UI for stability. Intentional operator close stops acquisition; unexpected UI crash does not.

### Service Model To Lock In Before PSU
- Each long-lived process is a **managed service** with:
  - service identity (`kind`, `instance_id`, optional `group_id`)
  - lifecycle state (`disabled`, `idle`, `starting`, `running`, `degraded`, `stopping`, `stopped`, `failed`)
  - periodic heartbeat/status payload
  - event/error stream for important transitions and failures
- Managed services in current scope:
  - `supervisor`
  - `acquisition`
  - `recorder`
  - `live_plot` (one instance per group)
  - future `psu`
- The UI must not own service processes directly.
- The supervisor must remain the only authority for:
  - service spawn/stop/restart
  - dependency ordering
  - lifecycle state transitions
  - operator command acknowledgement

### Control Plane And Data Plane
- Keep **control** explicit and synchronous through supervisor:
  - UI/CLI -> supervisor via request/response
  - supervisor -> managed services via explicit local control channels
- Keep **data and observability** asynchronous over ZMQ:
  - `data.*` for experiment signals
  - `status.service.*` for service heartbeats/status
  - `event.service.*` for important service events/errors
- The UI should eventually consume service status/events from ZMQ for live feedback while still using supervisor REQ/REP for commands.
- Supervisor should also continue exposing a `status` snapshot for compatibility and recovery scenarios.

### Configuration Distribution
- UI remains the authoring surface only.
- On run start:
  - UI writes immutable run snapshot
  - UI sends only the snapshot path to supervisor
  - supervisor loads/validates the snapshot once
  - supervisor passes the same snapshot path to each managed service
- This avoids service-to-service config coupling and keeps restart behavior deterministic.
- Future PSU should follow the same rule: no mutable in-memory config handoff from UI.

### Startup Dependency Graph
- Base application startup:
  - GUI EXE starts
  - GUI ensures supervisor is running in background
  - GUI becomes only a control client + status consumer
- Run startup:
  - supervisor validates config and dependency graph
  - supervisor starts recorder first
  - supervisor waits for recorder ready heartbeat
  - supervisor starts acquisition
  - supervisor starts grouped live-plot consumers
  - future: supervisor may start PSU only when its configured dependency policy is satisfied
- Run stop:
  - supervisor stops non-critical consumers first (`live_plot`)
  - supervisor stops acquisition
  - supervisor lets recorder flush/finalize
  - supervisor stops recorder

### Future PSU Dependency Policy
- PSU must be modeled as a managed service, not embedded into acquisition or UI.
- Its dependency on acquisition must be **explicit policy**, not implicit code coupling.
- Expected policy shape:
  - `required_inputs = ["data.shunt_current"]`
  - `startup_requires = ["acquisition_running"]`
  - `loss_of_input_policy = fault|pause|hold_last`
- That lets supervisor decide whether PSU may start before or only after acquisition publishes required feedback signals.

### Current Discrepancies To Resolve Next
- Supervisor status still carries legacy flattened acquisition fields for compatibility alongside the new service-registry view.
- Recorder/service metrics naming still reflects old `csv_sink` terminology in some internal snapshots and should be normalized to service-oriented names.
- Stream observability is now available for debug/testing, but there is still no persistent raw message capture/replay facility; if needed later, add it as a separate observability service rather than coupling it into acquisition.

## Phase Plan

## Phase 0: Baseline + Failure Contract (1-2 days)
### Deliverables
- Define "healthy", "stalled", "failed" states in code/docs.
- Add deterministic run/session IDs and restart attempt IDs in logs.
- Add acceptance test checklist and pass/fail thresholds.

### Acceptance criteria
- Clear transition rules for watchdog (heartbeat timeout + progress timeout).
- Reproducible failure injection procedure documented.

---

## Phase 1: Decouple Acquisition From Main UI (critical) (3-5 days)
### Design
- Main UI no longer constructs `LocalBus + AcquisitionOrchestrator` in its own process.
- Introduce `AcquisitionService` entrypoint/process.
- Main UI sends run request to supervisor with config snapshot path.
- Supervisor tracks UI lease while run is active.

### Implementation tasks
1. Create service modules:
   - `src/core/services/acquisition/service.py`
   - `src/core/services/supervisor/service.py`
   - `src/core/services/common/protocol.py` (typed control/heartbeat messages)
2. Move current run-start ownership:
   - from `src/ui/main_window.py` (`AcquisitionThread`) to supervisor command client.
3. Add run config snapshot mechanism:
   - Main UI saves run config snapshot (immutable for that run).
4. Acquisition service lifecycle:
   - `start(config_path)` -> build `LocalBus` + `AcquisitionOrchestrator`.
   - `stop()` graceful drain + close.
5. Add UI lease channel:
   - Main UI emits heartbeat every 1s while run is active.
   - Supervisor classifies lease loss as:
     - intentional close: stop run
     - crash/unexpected loss: keep run, attempt UI restart.
6. Main UI close behavior:
   - if run active: show warning dialog and stop run before exit.
7. Add UI restart behavior:
   - supervisor attempts Main UI restart on unexpected lease loss.
   - restart attempts follow backoff policy (cap 60s).
8. Add emergency control channel:
   - supervisor control endpoint for status/stop/restart-ui.
   - CLI wrapper in `src/cli.py` (`ctl` subcommands).
9. Add Windows/NI-VISA preflight checks:
   - verify NI-VISA availability before run start.
   - return explicit, operator-readable failure reason in UI and `labdaq ctl status`.

### Guardrails
- No direct device access from Main UI.
- Supervisor is single source of truth for process state.
- No orphan acquisition process after intentional Main UI close.
- UI crash must not terminate acquisition.

### Acceptance criteria
- Closing Main UI while run is active always triggers warning and graceful acquisition stop.
- Unexpected UI death triggers lease-expiry detection and UI restart attempts.
- Acquisition remains alive and continues CSV logging during UI crash/restart window.
- If UI restart budget is exceeded, supervisor enters `UI_UNAVAILABLE` while acquisition continues.
- Operator can stop acquisition and/or restart UI using `labdaq ctl` commands.
- No acquisition process remains alive after intentional Main UI exit path completes.

---

## Phase 2: Watchdog + Heartbeat (acquisition only) (3-4 days)
### Heartbeat model
Heartbeat payload from acquisition (every 1s):
- `run_id`, `session_id`, `restart_attempt`, `timestamp_s`, `uptime_s`
- `progress_counter` (bus-published monotonic counter)
- bus counters: `bus_published`, `bus_enqueued`, `bus_dropped`, `bus_subscribers`
- heartbeat transport counter: `heartbeat_drop_count`
- device health:
  - `device_health_summary` (`devices_total`, `devices_healthy`, `devices_degraded`, `devices_restarting`, `devices_unavailable`)
  - `device_health` map with per-device status/ages/error metadata.

### Watchdog rules
- `Heartbeat timeout`: no heartbeat for `N` seconds.
- `Progress timeout`: heartbeat exists but `samples_total` unchanged for `T` seconds.
- Trigger restart on either condition.
- `UI lease timeout` (`L=15s`): no UI lease heartbeat triggers UI crash handling:
  - attempt UI restart
  - do not stop acquisition unless explicit operator stop/close command is received.

### Restart policy
- Acquisition restart cooldown sequence: `20s, 30s, 40s, 50s, 60s`.
- UI restart still uses exponential backoff, capped at 60s.
- Acquisition restart budget: max `5 restarts / 10 min`.
- UI restart budget: max `10 restarts / 5 min`.
- On each restart, new CSV file created (already required).
- Backoff cap fixed at 60 seconds.

### Implementation tasks
1. Add supervisor state machine (RUNNING, RESTARTING, FAILED, STOPPED).
2. Add acquisition heartbeat emitter thread/process-safe timer.
3. Persist restart history in supervisor log for diagnostics.
4. Add CLI and UI status surface for watchdog state.

### Acceptance criteria
- Forced kill of acquisition process -> supervisor restarts automatically.
- Simulated hang (heartbeat or progress freeze) -> supervisor detects + restarts.
- After restart budget exceeded -> enters FAILED state with clear reason.

---

## Phase 3: ZMQ IPC for Live Plot Path (4-6 days)
### Goal
Replace current acquisition->live-plot multiprocessing queue path with explicit ZMQ stream and keep plot windows outside the acquisition service process.

### Why
- Stronger process isolation boundaries.
- Better resilience when UI/plot processes restart.
- Cleaner path for future multi-consumer diagnostics.

### ZMQ topology (localhost)
- `PUB/SUB` data channel: acquisition publishes `data.<signal_id>` updates.
- `REQ/REP` control channel (optional now, can remain supervisor-local at first).
- Heartbeat remains supervisor-oriented (can be ZeroMQ or local pipe; keep simple initially).

### Data contract
Per data message:
- `topic`: `data.<signal_id>`
- body: `{signal_id, t0, dt, mode, kind, values, rtt_ms, seq, run_id}`

### Backpressure policy
- Live plot stream is lossy/latest-only by design.
- Set low HWM on PUB/SUB to avoid unbounded buffering.
- Do not block acquisition on slow subscribers.

### Implementation tasks
1. Add acquisition stream publisher: `src/core/services/acquisition/stream_publisher.py`.
2. Add live plot client transport: `src/core/services/live_plot/subscriber.py`.
3. Add recorder service subscribed to `data.*` and remove acquisition-owned CSV writing.
4. Run live plot windows as standalone per-group consumer services under supervisor ownership.
5. Keep local decimation in live plot UI as requested.
6. Disable old queue transport path once validated.

### Acceptance criteria
- Closing plot windows does not impact acquisition.
- Reopening plots resubscribes cleanly.
- Memory remains bounded under prolonged run.

---

## Phase 4: Hardening + Week Soak Validation (5-7 days)
### Test matrix
1. Normal week run: 40 devices @ 1Hz, 72h window, decimation on.
2. Chaos tests during run:
   - Close Main UI during active run (warning + stop behavior).
   - Force Main UI crash during active run (lease-expiry + UI restart behavior).
   - Kill plot windows repeatedly.
   - Kill acquisition service process repeatedly.
   - Introduce transient I/O failures.
3. Restart storm test (validate backoff + budget).

### Metrics gates (example)
- No data loss except restart windows.
- Restart recovery < configured threshold.
- Backend memory bounded (no monotonic runaway).
- CSV continuity per run segment verified.

### Deliverables
- Soak report in `docs/` with failure timeline and outcomes.
- Remaining reliability gaps + prioritized fixes.

## Implementation Notes for Robustness

### Keep internal bus consistent (recommended)
- Keep `LocalBus` internal to acquisition service for now.
- Use ZMQ only at process boundary.
- Rationale: minimizes rewrite risk while improving isolation immediately.

### Config ownership
- UI is source of config authoring.
- At run start, UI writes immutable run snapshot.
- Supervisor consumes snapshot; no live mutation in phase 1-3.

### Logging and observability
- Keep operator log bounded in UI (already done).
- Add dedicated supervisor log with restart reasons.
- Add machine-readable status endpoint/message for UI polling.

### Platform constraints (Windows + NI-VISA)
- Use Windows process semantics only (no POSIX-specific signaling assumptions).
- Supervisor stop/restart flows must use explicit control messages and process termination APIs valid on Windows.
- Add NI-VISA availability check at run start and fail fast if missing/misconfigured.
- Keep diagnostics actionable for lab operators (driver/runtime missing, resource open failures, timeout classes).

## Risks and Mitigations
1. Risk: added process complexity.
   - Mitigation: strict state machine + typed protocol + integration tests.
2. Risk: false-positive watchdog restarts.
   - Mitigation: two-signal detection (heartbeat + progress), tuned thresholds.
3. Risk: ZMQ message schema drift.
   - Mitigation: versioned message envelope + compatibility checks.
4. Risk: operator confusion during reconnect/restart.
   - Mitigation: explicit status UX (RUNNING/RESTARTING/FAILED/UI_RECOVERING/UI_UNAVAILABLE/STOPPED_BY_USER_CLOSE) with reason text.
5. Risk: Main UI unavailable while acquisition still running.
   - Mitigation: mandatory emergency CLI control path (`labdaq ctl status|stop|restart-ui`).

## Proposed Milestones
1. M1: UI no longer owns acquisition internals; supervisor starts/stops acquisition.
2. M2: Watchdog with restart policy validated in fault-injection tests.
3. M3: Live plot uses ZMQ stream; old queue path removed.
4. M4: Week-long endurance test passes acceptance criteria.

## Future Extension (PSU/control devices)
- Add `ControlDevice` abstraction separate from read acquisition loop.
- Run PSU service under same supervisor/watchdog framework.
- Reuse protocol, heartbeat, restart policy, and status UX.
- Keep command path explicit and audited (REQ/REP with acknowledgements).

## Immediate Next Actions
1. Implement Phase 3 ZMQ transport behind a feature flag.
2. Keep current local metrics CSV and optionally mirror selected metrics/events over ZMQ for live diagnostics.
3. Add soak-test automation for week-long validation with watchdog and restart scenarios.
4. Start PSU/control-device service design on top of the same supervisor/watchdog primitives.

## Phase 2 Verification Matrix (2026-02-27)

### Verified vectors
- Startup path success:
  - `start_run` returns running status with run/session IDs.
- Startup path failure:
  - process spawn failure returns `ok=false` with `start_failed:*`
  - supervisor state remains clean (`acq_state=idle`, no stale run context).
- Watchdog heartbeat consistency:
  - stale/missing heartbeat triggers restart path.
- Crash/exit restart:
  - unexpected acquisition process exit triggers restart and increments `restart_attempt`.
- Budget behavior:
  - acquisition restart budget enforcement transitions to FAILED with explicit reason.
  - on budget exhaustion, supervisor now cleans acquisition process handles deterministically.
- Budget lifecycle:
  - restart budgets reset for each new run.
- Status/reporting:
  - `status` exposes heartbeat/progress ages, restart-window counters, metrics CSV path, event JSONL path, cooldown remaining, and latest device health summary.

### Out of scope in this verification pass
- Phase 3 ZMQ transport (intentionally deferred).
- Week-long soak acceptance (must be executed on lab hardware as Phase 4 validation).
