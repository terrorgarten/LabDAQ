from __future__ import annotations

import argparse
import importlib
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

if TYPE_CHECKING:
    from src.core.services.supervisor.service import SupervisorRuntime
    from tests.integration.support import SupervisorIntegrationHarness

supervisor_service = importlib.import_module("src.core.services.supervisor.service")
_status_snapshot = importlib.import_module("src.core.services.common.status_snapshot")
_integration_support = importlib.import_module("tests.integration.support")

first_service_payload = _status_snapshot.first_service_payload
service_state = _status_snapshot.service_state
SupervisorRuntime = supervisor_service.SupervisorRuntime
SupervisorIntegrationHarness = _integration_support.SupervisorIntegrationHarness
build_mock_system_config = _integration_support.build_mock_system_config
reserve_tcp_endpoint = _integration_support.reserve_tcp_endpoint
write_config = _integration_support.write_config


def _build_harness(work_dir: Path) -> SupervisorIntegrationHarness:
    output_dir = work_dir / "data"
    output_dir.mkdir(parents=True, exist_ok=True)
    config_path = work_dir / "integration.system.yaml"
    config = build_mock_system_config(
        output_dir=output_dir,
        stream_endpoint=reserve_tcp_endpoint(),
    )
    write_config(config_path, config)
    return SupervisorIntegrationHarness(
        runtime=SupervisorRuntime(),
        config_path=config_path,
        output_dir=output_dir,
    )


def _assert_running_services(status: dict) -> None:
    if service_state(status, "acquisition") != "running":
        raise RuntimeError(f"acquisition not running: {status}")
    if service_state(status, "recorder") != "running":
        raise RuntimeError(f"recorder not running: {status}")


def _run_restart_check(harness: SupervisorIntegrationHarness, timeout_s: float) -> None:
    initial_status = harness.status()
    first_acq = first_service_payload(initial_status, "acquisition")
    first_recorder = first_service_payload(initial_status, "recorder")
    if not isinstance(first_acq, dict) or not isinstance(first_recorder, dict):
        raise RuntimeError(f"missing supervised service payloads: {initial_status}")
    first_acq_pid = int(first_acq["pid"])
    first_recorder_pid = int(first_recorder["pid"])
    rows_before_restart = harness.recorder_row_count()

    proc = harness.runtime._acq_process  # type: ignore[attr-defined]
    if proc is None:
        raise RuntimeError("acquisition process handle missing during restart check")
    proc.terminate()
    proc.join(timeout=3.0)

    harness.wait_for(
        lambda: (
            service_state(harness.runtime.status_snapshot(), "acquisition") == "running"
            and int(first_service_payload(harness.runtime.status_snapshot(), "acquisition")["pid"])
            != first_acq_pid
        ),
        timeout_s=timeout_s,
        interval_s=0.1,
    )

    restarted_status = harness.status()
    restarted_acq = first_service_payload(restarted_status, "acquisition")
    restarted_recorder = first_service_payload(restarted_status, "recorder")
    if not isinstance(restarted_acq, dict) or not isinstance(restarted_recorder, dict):
        raise RuntimeError(f"missing restarted service payloads: {restarted_status}")
    if int(restarted_acq["pid"]) == first_acq_pid:
        raise RuntimeError("acquisition pid did not change after forced restart")
    if int(restarted_recorder["pid"]) != first_recorder_pid:
        raise RuntimeError("recorder pid changed during acquisition-only restart")

    harness.wait_for(
        lambda: harness.recorder_row_count() > rows_before_restart,
        timeout_s=timeout_s,
        interval_s=0.1,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a real supervisor integration smoke check.")
    parser.add_argument(
        "--work-dir",
        default=None,
        help="Directory for generated config and recorder output. Defaults to .integration_tmp/<timestamp>.",
    )
    parser.add_argument(
        "--min-rows",
        type=int,
        default=5,
        help="Minimum recorder rows required for the smoke check.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Timeout in seconds for each wait step.",
    )
    parser.add_argument(
        "--restart-check",
        action="store_true",
        help="Force an acquisition crash and verify supervised restart.",
    )
    args = parser.parse_args()

    if args.work_dir:
        work_dir = Path(args.work_dir)
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        work_dir = Path(".integration_tmp") / f"smoke_{stamp}"
    work_dir.mkdir(parents=True, exist_ok=True)

    original_restart_schedule = supervisor_service.ACQ_RESTART_DELAY_SCHEDULE
    if args.restart_check:
        supervisor_service.ACQ_RESTART_DELAY_SCHEDULE = (0.2, 0.2, 0.2, 0.2, 0.2)

    harness = _build_harness(work_dir)
    try:
        response = harness.start_run()
        status = response["status"]
        _assert_running_services(status)
        output_path = harness.wait_for_recorder_rows(
            min_rows=max(1, int(args.min_rows)),
            timeout_s=max(1.0, float(args.timeout)),
        )
        print(f"Recorder output: {output_path}")
        print(f"Recorder rows: {harness.recorder_row_count()}")
        metrics_dir = harness.output_dir / "metrics"
        print(f"Metrics dir: {metrics_dir}")
        if args.restart_check:
            _run_restart_check(harness, timeout_s=max(1.0, float(args.timeout)))
            print("Restart check: passed")
        stopped = harness.stop_run(reason="integration_smoke_completed")
        if stopped.get("ok") is not True:
            raise RuntimeError(f"stop_run failed: {stopped}")
        final_status = harness.status()
        print(f"Final acquisition state: {service_state(final_status, 'acquisition')}")
        print("Smoke check: passed")
        return 0
    finally:
        supervisor_service.ACQ_RESTART_DELAY_SCHEDULE = original_restart_schedule
        harness.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
