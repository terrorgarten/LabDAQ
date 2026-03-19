from __future__ import annotations

import logging
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pyvisa
import yaml

from src.core.config.models import DeviceConfig
from src.drivers.registry import create_driver_for_session
from src.drivers.session.exceptions import SessionError
from src.drivers.session.factory import create_session

logger = logging.getLogger(__name__)


@dataclass
class ScannedDevice:
    resource: str
    driver_name: Optional[str]
    driver_hint: Optional[str]
    channels: List[str]


class DeviceScanner:
    def __init__(self) -> None:
        # Keep the scanner stateless between scans so hot-plugged device changes
        # are reflected on every rescan.
        logger.debug("DeviceScanner initialized in lazy mode; VISA resource manager will be created on demand")

    @staticmethod
    def _create_resource_manager() -> pyvisa.ResourceManager:
        return pyvisa.ResourceManager()

    def list_resources(self, *, rm: pyvisa.ResourceManager | None = None) -> List[str]:
        owns_rm = rm is None
        manager = rm or self._create_resource_manager()
        try:
            resources = list(manager.list_resources())
        except (pyvisa.errors.Error, OSError) as exc:
            logger.error("Failed to list VISA resources: %s", exc)
            return []
        finally:
            if owns_rm:
                with suppress(Exception):
                    manager.close()
        return resources

    def identify(self, resource: str) -> Dict[str, Any]:
        try:
            rm = self._create_resource_manager()
        except Exception as exc:
            logger.error("Failed to create VISA resource manager: %s", exc)
            raise RuntimeError(f"Failed to create VISA resource manager: {exc}") from exc

        try:
            session = create_session(resource, backend="visa", rm=rm, timeout_ms=2000)
        except SessionError as exc:
            with suppress(Exception):
                rm.close()
            logger.error("Failed to connect to %s: %s", resource, exc)
            raise RuntimeError(f"Failed to connect to {resource}: {exc}") from exc

        try:
            idn = session.query("*IDN?")
        except SessionError as exc:
            logger.error("Failed to query %s: %s", resource, exc)
            raise RuntimeError(f"Failed to query {resource}: {exc}") from exc
        finally:
            session.close()
            with suppress(Exception):
                rm.close()
        return {"resource": resource, "idn": idn.strip()}

    def scan_snapshot(self) -> tuple[List[ScannedDevice], List[str]]:
        """Scan all VISA resources using a fresh resource manager snapshot."""
        devices: List[ScannedDevice] = []
        try:
            rm = self._create_resource_manager()
        except Exception as exc:
            logger.error("Failed to create VISA resource manager: %s", exc)
            return devices, []

        try:
            resources = self.list_resources(rm=rm)
            for resource in resources:
                try:
                    session = create_session(resource, backend="visa", rm=rm, timeout_ms=2000)
                except SessionError as exc:
                    logger.warning("Unable to open session for %s: %s", resource, exc)
                    continue

                try:
                    driver = create_driver_for_session(device_id=resource, session=session)
                    if driver is None:
                        try:
                            idn = session.query("*IDN?").strip()
                        except SessionError:
                            idn = "unknown ID"
                        logger.error("No driver matched %s (%s)", resource, idn)
                        session.close()
                        continue
                    channels = driver.list_channels()
                    devices.append(
                        ScannedDevice(
                            resource=resource,
                            driver_name=driver.__class__.__name__,
                            driver_hint=driver.__class__.__name__.lower(),
                            channels=channels,
                        )
                    )
                except (SessionError, ValueError, TypeError, KeyError) as exc:
                    logger.warning("Failed to scan %s: %s", resource, exc)
                except Exception:
                    logger.exception("Unexpected error scanning %s", resource)
                finally:
                    session.close()
        finally:
            with suppress(Exception):
                rm.close()
        return devices, resources

    def scan(self) -> List[ScannedDevice]:
        """Scan all VISA resources and identify compatible devices."""
        devices, _resources = self.scan_snapshot()
        return devices

    def scaffold_config(self, path: str | Path) -> List[ScannedDevice]:
        scanned = self.scan()
        devices_cfg: List[DeviceConfig] = []
        signals_cfg: List[Dict[str, Any]] = []
        for idx, device in enumerate(scanned, start=1):
            dev_id = f"dev{idx}"
            devices_cfg.append(
                DeviceConfig(
                    id=dev_id,
                    resource=device.resource,
                    driver_hint=device.driver_hint,
                )
            )
            for channel in device.channels:
                signals_cfg.append(
                    {
                        "id": f"{dev_id}_{channel}",
                        "device": dev_id,
                        "channel": channel,
                        "unit": "",
                        "read": {
                            "mode": "single",
                            "rate_hz": 1.0,
                            "batch_size": 1,
                            "options": {},
                        },
                        "plugins": [],
                    }
                )

        config = {
            "devices": [d.model_dump() for d in devices_cfg],
            "signals": signals_cfg,
            "csv_sink": {
                "enabled": True,
                "directory": "data",
                "filename": "labdaq.csv",
                "flush_every": 100,
                "topic_prefix": "data.",
            },
            "ui": {"enabled": False},
            "plugins": {"search_path": []},
        }

        path = Path(path)
        if scanned:
            path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
            logger.info("Scaffold written to %s with %d devices", path, len(scanned))
        else:
            logger.info("No devices discovered; scaffold not written")
        return scanned
