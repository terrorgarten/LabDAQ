from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pyvisa
import yaml

from src.core.config.models import DeviceConfig
from src.drivers.registry import create_driver_for_session
from src.drivers.session.exceptions import SessionError
from src.drivers.session.visa_session import VisaSession

logger = logging.getLogger(__name__)


@dataclass
class ScannedDevice:
    resource: str
    driver_name: Optional[str]
    driver_hint: Optional[str]
    channels: List[str]


class DeviceScanner:
    def __init__(self) -> None:
        self._rm = pyvisa.ResourceManager()

    def list_resources(self) -> List[str]:
        try:
            resources = list(self._rm.list_resources())
        except Exception as exc:
            logger.error("Failed to list VISA resources: %s", exc)
            return []
        return resources

    def identify(self, resource: str) -> Dict[str, Any]:
        try:
            session = VisaSession(resource, rm=self._rm)
        except SessionError as exc:
            logger.error("Failed to connect to %s: %s", resource, exc)
            raise RuntimeError(f"Failed to connect to {resource}: {exc}") from exc

        try:
            idn = session.query("*IDN?")
        except SessionError as exc:
            logger.error("Failed to query %s: %s", resource, exc)
            raise RuntimeError(f"Failed to query {resource}: {exc}") from exc
        except Exception as exc:
            logger.error("Unexpected error querying %s: %s", resource, exc)
            raise RuntimeError(f"Failed to query {resource}: {exc}") from exc
        finally:
            session.close()
        return {"resource": resource, "idn": idn.strip()}

    def scan(self) -> List[ScannedDevice]:
        devices: List[ScannedDevice] = []
        resources = self.list_resources()
        for resource in resources:
            try:
                session = VisaSession(resource, rm=self._rm)
            except SessionError as exc:
                logger.warning("Unable to open session for %s: %s", resource, exc)
                continue
            except Exception as exc:
                logger.warning("Unexpected error opening session for %s: %s", resource, exc)
                continue

            try:
                driver = create_driver_for_session(device_id=resource, session=session)
                if driver is None:
                    try:
                        idn = session.query("*IDN?").strip()
                    except SessionError:
                        idn = "unknown ID"
                    except Exception:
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
            except Exception as exc:
                logger.warning("Failed to scan %s: %s", resource, exc)
            finally:
                session.close()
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
