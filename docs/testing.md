# Testing

## Levels

- `.\.venv\Scripts\python.exe scripts/run_pytest.py -q -m unit`
  Runs the unit and component suite with repo-local temp/cache directories.
- `.\.venv\Scripts\python.exe scripts/run_pytest.py -m integration -q`
  Runs real-process integration coverage for the supervisor, acquisition service, recorder, and ZMQ stream path.
- `.\.venv\Scripts\python.exe scripts/run_integration_smoke.py --restart-check`
  Runs a deterministic supervisor smoke check outside pytest. Use this before packaging or deployment when you want a quick real-process validation pass with recorder output and restart verification.

## Integration Harness

The integration tests live under `tests/integration/` and are designed to exercise the modular-monolith boundaries without depending on real hardware.

They use:

- a temporary system config written at test time
- the `mock_dmm6500` driver with the `mock` session backend
- a temporary output directory for recorder and supervisor artifacts
- a dynamically allocated TCP ZMQ endpoint for the acquisition publisher / recorder subscriber path
- a real `SupervisorRuntime` with real child processes for acquisition and recorder

The current harness validates:

- supervised start/stop of a full run
- recorder output creation and sample persistence
- supervisor metrics/events artifact creation
- acquisition crash detection and supervised restart
- continued recorder operation across acquisition restart
- recorder crash propagation to terminal run failure
- acquisition restart-budget exhaustion under repeated crash injection
- clean rollback when the acquisition publisher cannot bind its configured endpoint

## Notes

- `scripts/run_pytest.py` pins pytest temp/cache directories into `.tmp_pytest_runtime/` under the repo so the suite stays runnable in CI, sandboxed shells, and locked-down developer machines without changing global pytest defaults.
- Non-integration tests are tagged automatically as `unit`, so the normal split is `-m unit` and `-m integration` rather than `not integration`.
- The pytest integration fixture performs a small multiprocessing preflight and skips cleanly if the host cannot create the IPC primitives needed for real child-process supervision.
- The integration tests intentionally keep `ui.enabled = false` so they remain headless and stable in CI.
- Restart-delay timings are shortened only inside the restart integration test; runtime behavior is otherwise production-like.
- If `pyzmq` is not installed, the integration tests are skipped automatically.
