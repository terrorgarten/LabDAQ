"""Command-line interface for LabDAQ."""

from __future__ import annotations

import argparse
import json
import logging
import multiprocessing
import sys
import time
from pathlib import Path

from src.core.logging_config import (
    clear_runtime_log_context,
    set_runtime_log_context,
    setup_colored_logging,
)
from src.core.services.acquisition import run_bench
from src.core.services.acquisition.runtime import DeviceScanner
from src.core.services.common.protocol import (
    COMMAND_RESTART_UI,
    COMMAND_SHUTDOWN_SUPERVISOR,
    COMMAND_START_RUN,
    COMMAND_STATUS,
    COMMAND_STOP_RUN,
    SupervisorClientError,
    build_labdaq_command,
    ensure_supervisor_running,
    send_supervisor_command,
)
from src.core.services.common.status_snapshot import (
    run_context,
    service_ready,
    service_reason,
    service_state,
)
from src.core.services.supervisor.service import run_supervisor_server
from src.core.utilities.csv_verticalize import verticalize_csv_output

logger = logging.getLogger(__name__)
setup_colored_logging(level=logging.INFO)
START_RUN_TIMEOUT_S = 45.0


def run_acquisition(config_path: Path) -> None:
    config_path = config_path.expanduser().resolve()
    if not config_path.exists():
        logger.error("Configuration file not found: %s", config_path)
        sys.exit(1)

    started = False
    try:
        ensure_supervisor_running()
        response = send_supervisor_command(
            COMMAND_START_RUN,
            payload={
                "config_path": str(config_path),
                "ui_pid": None,
                "track_ui_lease": False,
            },
            timeout_s=START_RUN_TIMEOUT_S,
        )
        if not response.get("ok"):
            error_code = str(response.get("error", "unknown_error"))
            if error_code == "preflight_failed":
                summary = str(response.get("message") or "Startup preflight failed.")
                logger.error("%s", summary)
                preflight = response.get("preflight")
                if isinstance(preflight, dict):
                    issues = preflight.get("issues")
                    if isinstance(issues, list):
                        for issue in issues:
                            if not isinstance(issue, dict):
                                continue
                            stage = str(issue.get("stage") or "preflight")
                            code = str(issue.get("code") or "unknown_issue")
                            message = str(issue.get("message") or "")
                            logger.error("[%s/%s] %s", stage, code, message)
            else:
                logger.error("Failed to start acquisition: %s", error_code)
            sys.exit(2)

        status = response.get("status", {})
        if isinstance(status, dict):
            context = run_context(status)
            run_id = context.get("run_id")
            session_id = context.get("session_id")
            restart_attempt = context.get("restart_attempt")
            try:
                restart_attempt_int = int(restart_attempt)
            except (TypeError, ValueError):
                restart_attempt_int = None
            if run_id and session_id and restart_attempt_int is not None:
                set_runtime_log_context(
                    run_id=str(run_id),
                    session_id=str(session_id),
                    restart_attempt=restart_attempt_int,
                )
        started = True
        logger.info("Acquisition started via supervisor. Press Ctrl+C to stop.")

        while True:
            try:
                time.sleep(1.0)
                status_resp = send_supervisor_command(COMMAND_STATUS, timeout_s=2.0)
                if not status_resp.get("ok"):
                    continue
                current = status_resp.get("status", {})
                if not isinstance(current, dict):
                    continue
                acq_state = service_state(current, "acquisition", default="unknown")
                is_running = bool(
                    service_ready(current, "acquisition") and acq_state == "running"
                )
                if is_running:
                    continue
                reason = service_reason(current, "acquisition") or acq_state
                logger.error("Acquisition stopped unexpectedly: %s", reason)
                sys.exit(2)
            except KeyboardInterrupt:
                logger.info("Stopping acquisition (Ctrl+C)...")
                break
    except SupervisorClientError as exc:
        logger.error("%s", exc)
        sys.exit(1)
    except Exception as exc:
        logger.exception("Acquisition failed unexpectedly: %s", exc)
        sys.exit(1)
    finally:
        if started:
            try:
                stop_response = send_supervisor_command(
                    COMMAND_STOP_RUN,
                    payload={"reason": "cli_ctrl_c"},
                    timeout_s=5.0,
                )
                if not stop_response.get("ok"):
                    logger.error(
                        "Stop request failed: %s",
                        stop_response.get("error", "unknown_error"),
                    )
            except SupervisorClientError as exc:
                logger.error("Failed to send stop request: %s", exc)
        clear_runtime_log_context()


def scan_resources(output_path: Path) -> None:
    scanner = DeviceScanner()
    resources = scanner.list_resources()
    if not resources:
        logging.info("No VISA resources found; nothing to scaffold.")
        return
    scanner.scaffold_config(output_path)
    logging.info("Device scaffold written to %s", output_path)


def run_supervisor() -> None:
    run_supervisor_server()


def run_csv_verticalize(input_path: Path, *, output_path: Path | None = None) -> None:
    output = verticalize_csv_output(input_path, output_path)
    logger.info("Verticalized CSV written to %s", output)


def run_ctl(action: str, *, config: Path | None = None) -> None:
    if action == "ensure-supervisor":
        try:
            ensure_supervisor_running()
        except SupervisorClientError as exc:
            logger.error("%s", exc)
            sys.exit(1)
        logger.info("Supervisor is running")
        return

    try:
        if action == "status":
            try:
                response = send_supervisor_command(COMMAND_STATUS)
            except SupervisorClientError:
                response = {"ok": False, "error": "supervisor_not_running"}
        elif action == "stop":
            response = send_supervisor_command(COMMAND_STOP_RUN, payload={"reason": "cli_stop"})
        elif action == "restart-ui":
            response = send_supervisor_command(COMMAND_RESTART_UI)
        elif action == "shutdown-supervisor":
            response = send_supervisor_command(COMMAND_SHUTDOWN_SUPERVISOR)
        elif action == "start-run":
            ensure_supervisor_running()
            if config is None:
                logger.error("ctl start-run requires --config")
                sys.exit(1)
            response = send_supervisor_command(
                COMMAND_START_RUN,
                payload={
                    "config_path": str(config),
                    "ui_pid": None,
                    "track_ui_lease": False,
                    "ui_command": build_labdaq_command("gui"),
                },
                timeout_s=START_RUN_TIMEOUT_S,
            )
        else:
            logger.error("Unknown ctl action: %s", action)
            sys.exit(1)
    except SupervisorClientError as exc:
        logger.error("%s", exc)
        sys.exit(1)

    print(json.dumps(response, indent=2, sort_keys=True))
    if not response.get("ok", False):
        sys.exit(2)


def main() -> None:
    # Required for PyInstaller multiprocessing support on Windows
    multiprocessing.freeze_support()

    parser = argparse.ArgumentParser(description="LabDAQ CLI")

    # For GUI executable, default no-arg launch to GUI.
    # For console CLI executable, keep no-arg behavior as help output.
    if len(sys.argv) == 1:
        exe_name = Path(sys.argv[0]).stem.lower()
        if "labdaq-cli" not in exe_name:
            sys.argv.append("gui")

    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run acquisition")
    run_parser.add_argument("config", type=Path, help="Path to system config YAML")

    scan_parser = subparsers.add_parser("scan", help="Scaffold config from connected devices")
    scan_parser.add_argument(
        "output",
        type=Path,
        nargs="?",
        default=Path("system.scaffold.yaml"),
        help="Output YAML path",
    )

    bench_parser = subparsers.add_parser(
        "bench",
        help="Run a timed bench/stress test and record metrics",
    )
    bench_parser.add_argument("config", type=Path, help="Path to system config YAML")
    bench_parser.add_argument("--duration", type=float, default=60.0, help="Duration in seconds")
    bench_parser.add_argument(
        "--interval",
        type=float,
        default=1.0,
        help="Metrics sampling interval in seconds",
    )
    bench_parser.add_argument(
        "--out",
        type=Path,
        default=Path("data") / "benchmarks",
        help="Output directory for benchmark results",
    )
    bench_parser.add_argument(
        "--tracemalloc",
        action="store_true",
        help="Enable tracemalloc memory tracking (adds overhead)",
    )

    verticalize_parser = subparsers.add_parser(
        "csv-verticalize",
        help="Convert a flat LabDAQ CSV into per-signal timestamp/value columns",
    )
    verticalize_parser.add_argument("input", type=Path, help="Input LabDAQ CSV path")
    verticalize_parser.add_argument(
        "--output",
        type=Path,
        help="Optional output CSV path (defaults to <input>_vertical.csv)",
    )

    subparsers.add_parser("gui", help="Launch the graphical user interface")
    subparsers.add_parser("supervisor", help="Run supervisor service")
    recorder_parser = subparsers.add_parser(
        "recorder",
        help="Run a standalone recorder service subscribed to the ZMQ data stream",
    )
    recorder_parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Path to run config snapshot",
    )
    live_plot_parser = subparsers.add_parser(
        "live-plot",
        help="Run a standalone live plot consumer service",
    )
    live_plot_parser.add_argument("--config", type=Path, required=True, help="Path to run config snapshot")
    live_plot_parser.add_argument(
        "--group",
        type=str,
        default=None,
        help="Plot group id to launch when ui.groups are configured",
    )

    ctl_parser = subparsers.add_parser("ctl", help="Control/query supervisor")
    ctl_subparsers = ctl_parser.add_subparsers(dest="ctl_action", required=True)
    ctl_subparsers.add_parser("status", help="Get supervisor status")
    ctl_subparsers.add_parser("stop", help="Stop active acquisition run")
    ctl_subparsers.add_parser("restart-ui", help="Request UI restart through supervisor")
    ctl_subparsers.add_parser("shutdown-supervisor", help="Shut down supervisor service")
    ctl_subparsers.add_parser("ensure-supervisor", help="Ensure supervisor process is running")
    ctl_start = ctl_subparsers.add_parser("start-run", help="Start acquisition run via supervisor")
    ctl_start.add_argument("--config", type=Path, required=True, help="Path to run config snapshot")

    args = parser.parse_args()

    if args.command == "run":
        run_acquisition(args.config)
    elif args.command == "scan":
        scan_resources(args.output)
    elif args.command == "bench":
        run_bench(
            args.config,
            duration_s=float(args.duration),
            interval_s=float(args.interval),
            out_dir=args.out,
            enable_tracemalloc=bool(args.tracemalloc),
        )
    elif args.command == "csv-verticalize":
        run_csv_verticalize(args.input, output_path=args.output)
    elif args.command == "gui":
        try:
            from src.ui.main_window import main as gui_main

            gui_main()
        except ImportError as exc:
            logger.error("Failed to launch GUI. Ensure 'ui' dependencies are installed: %s", exc)
            sys.exit(1)
    elif args.command == "live-plot":
        try:
            from src.core.services.live_plot.service import run_live_plot_service

            run_live_plot_service(args.config, group_id=args.group)
        except ImportError as exc:
            logger.error(
                "Failed to launch live plot service. Ensure 'ui' dependencies are installed: %s",
                exc,
            )
            sys.exit(1)
    elif args.command == "recorder":
        try:
            from src.core.runtime_context import RunContext
            from src.core.services.recorder.service import run_recorder_service

            run_context = RunContext.create(prefix="recorder-cli")
            stop_event = multiprocessing.Event()
            run_recorder_service(
                config_path=str(args.config),
                stop_event=stop_event,
                run_context_fields=run_context.as_log_fields(),
                watchdog_endpoint=None,
                observability_endpoint=None,
                heartbeat_interval_s=1.0,
            )
        except ImportError as exc:
            logger.error("Failed to launch recorder service: %s", exc)
            sys.exit(1)
    elif args.command == "supervisor":
        run_supervisor()
    elif args.command == "ctl":
        run_ctl(args.ctl_action, config=getattr(args, "config", None))


if __name__ == "__main__":
    main()
