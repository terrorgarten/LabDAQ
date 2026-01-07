"""Command-line interface for LabDAQ."""
from __future__ import annotations

import multiprocessing
import argparse
import logging
import sys
import time
from pathlib import Path

import yaml
from pydantic import ValidationError

from src.core.acquisition.discovery import DeviceDiscoveryError
from src.core.acquisition.orchestrator import AcquisitionOrchestrator
from src.core.acquisition.scanner import DeviceScanner
from src.core.bus.local_bus import LocalBus
from src.core.bench import run_bench
from src.core.config.loader import load_system_config
from src.core.logging_config import setup_colored_logging

logger = logging.getLogger(__name__)
setup_colored_logging(level=logging.INFO)


def run_acquisition(config_path: Path) -> None:
    stop_requested = False
    try:
        cfg = load_system_config(config_path)
    except FileNotFoundError:
        logger.error("Configuration file not found: %s", config_path)
        sys.exit(1)
    except (IsADirectoryError, PermissionError, OSError) as exc:
        logger.error("Unable to read configuration file %s: %s", config_path, exc)
        sys.exit(1)
    except yaml.YAMLError as exc:
        logger.error("Invalid YAML in configuration file %s: %s", config_path, exc)
        sys.exit(1)
    except ValidationError as exc:
        logger.error("Configuration validation failed for %s: %s", config_path, exc)
        sys.exit(1)
    except (TypeError, ValueError) as exc:
        logger.error("Invalid configuration content in %s: %s", config_path, exc)
        sys.exit(1)

    bus = LocalBus()
    orchestrator = AcquisitionOrchestrator(cfg, bus)

    try:
        orchestrator.start()
        logger.info("Acquisition started. Press Ctrl+C to stop.")
        while True:
            try:
                time.sleep(0.5)
            except KeyboardInterrupt:
                stop_requested = True
                logger.info("Stopping acquisition (Ctrl+C)...")
                break
    except DeviceDiscoveryError as exc:
        logger.error("Device discovery failed: %s", exc)
        sys.exit(1)
    except ValueError as exc:
        logger.error("Invalid configuration: %s", exc)
        sys.exit(1)
    except Exception as exc:
        logger.exception("Acquisition failed unexpectedly: %s", exc)
        sys.exit(1)
    finally:
        try:
            orchestrator.stop()
        except Exception as exc:
            logger.exception("Error during shutdown: %s", exc)
        try:
            bus.close()
        except Exception as exc:
            logger.exception("Error closing bus: %s", exc)
        if stop_requested:
            sys.exit(0)


def scan_resources(output_path: Path) -> None:
    scanner = DeviceScanner()
    resources = scanner.list_resources()
    if not resources:
        logging.info("No VISA resources found; nothing to scaffold.")
        return
    scanner.scaffold_config(output_path)
    logging.info("Device scaffold written to %s", output_path)


def main() -> None:
    # Required for PyInstaller multiprocessing support on Windows
    multiprocessing.freeze_support()

    parser = argparse.ArgumentParser(description="LabDAQ CLI")
    
    # Default to GUI if no arguments provided (for double-click execution)
    if len(sys.argv) == 1:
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

    bench_parser = subparsers.add_parser("bench", help="Run a timed bench/stress test and record metrics")
    bench_parser.add_argument("config", type=Path, help="Path to system config YAML")
    bench_parser.add_argument("--duration", type=float, default=60.0, help="Duration in seconds")
    bench_parser.add_argument("--interval", type=float, default=1.0, help="Metrics sampling interval in seconds")
    bench_parser.add_argument(
        "--out",
        type=Path,
        default=Path("data") / "bench-metrics.csv",
        help="Output CSV path for metrics",
    )
    bench_parser.add_argument(
        "--tracemalloc",
        action="store_true",
        help="Enable tracemalloc memory tracking (adds overhead)",
    )

    gui_parser = subparsers.add_parser("gui", help="Launch the graphical user interface")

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
            out_csv=args.out,
            enable_tracemalloc=bool(args.tracemalloc),
        )
    elif args.command == "gui":
        try:
            from src.ui.main_window import main as gui_main
            gui_main()
        except ImportError as exc:
            logger.error("Failed to launch GUI. Ensure 'ui' dependencies are installed: %s", exc)
            sys.exit(1)


if __name__ == "__main__":
    main()
