"""Command-line interface for LabDAQ."""
from __future__ import annotations

import multiprocessing
import argparse
import logging
import sys
import time
from pathlib import Path

from src.core.acquisition.discovery import DeviceDiscoveryError
from src.core.acquisition.orchestrator import AcquisitionOrchestrator
from src.core.acquisition.scanner import DeviceScanner
from src.core.bus.local_bus import LocalBus
from src.core.config.loader import load_system_config

logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s.%(msecs)03d [%(levelname)s] %(name)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)


def run_acquisition(config_path: Path) -> None:
    stop_requested = False
    try:
        cfg = load_system_config(config_path)
    except FileNotFoundError:
        logger.error("Configuration file not found: %s", config_path)
        sys.exit(1)
    except Exception as exc:
        logger.error("Failed to load configuration: %s", exc)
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
    except Exception as exc:
        logger.error("Acquisition failed: %s", exc)
        logger.debug("Full traceback:", exc_info=True)
        sys.exit(1)
    finally:
        try:
            orchestrator.stop()
        except Exception as exc:
            logger.error("Error during shutdown: %s", exc)
        try:
            bus.close()
        except Exception as exc:
            logger.error("Error closing bus: %s", exc)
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

    args = parser.parse_args()

    if args.command == "run":
        run_acquisition(args.config)
    elif args.command == "scan":
        scan_resources(args.output)


if __name__ == "__main__":
    main()
