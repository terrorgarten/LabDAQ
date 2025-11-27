from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from src.core.acquisition.orchestrator import AcquisitionOrchestrator
from src.core.acquisition.scanner import DeviceScanner
from src.core.bus.local_bus import LocalBus
from src.core.config.loader import load_system_config
from src.core.sinks.log_sink import LogSink

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


def run_acquisition(config_path: Path) -> None:
    cfg = load_system_config(config_path)
    bus = LocalBus()
    sinks = [LogSink()]
    orchestrator = AcquisitionOrchestrator(cfg, bus, sinks=sinks)
    try:
        orchestrator.start()
        logging.info("Acquisition started. Press Ctrl+C to stop.")
        while True:
            pass
    except KeyboardInterrupt:
        logging.info("Stopping acquisition...")
    except Exception as exc:
        logger.exception("Acquisition failed: %s", exc)
    finally:
        orchestrator.stop()
        bus.close()


def scan_resources(output_path: Path) -> None:
    scanner = DeviceScanner()
    resources = scanner.list_resources()
    if not resources:
        logging.info("No VISA resources found; nothing to scaffold.")
        return
    scanner.scaffold_config(output_path)
    logging.info("Device scaffold written to %s", output_path)


def main() -> None:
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
