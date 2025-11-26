from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pyvisa
import yaml

from src.core.config.models import DeviceConfig


class DeviceScanner:
    def __init__(self) -> None:
        self._rm = pyvisa.ResourceManager()

    def list_resources(self) -> List[str]:
        return list(self._rm.list_resources())

    def identify(self, resource: str) -> Dict[str, Any]:
        from src.drivers.session.visa_session import VisaSession

        session = VisaSession(resource, rm=self._rm)
        try:
            idn = session.query("*IDN?")
        except Exception as exc:  # pragma: no cover - depends on hardware
            session.close()
            raise RuntimeError(f"Failed to query {resource}: {exc}")
        session.close()
        return {"resource": resource, "idn": idn.strip()}

    def scaffold_config(self, path: str | Path) -> None:
        resources = self.list_resources()
        devices: List[DeviceConfig] = []
        for idx, resource in enumerate(resources, start=1):
            try:
                info = self.identify(resource)
            except Exception:
                continue
            devices.append(DeviceConfig(id=f"dev{idx}", resource=resource, driver_hint=None))

        config = {
            "devices": [d.model_dump() for d in devices],
            "signals": [],
            "csv_sink": {"enabled": True, "directory": "data"},
            "ui": {"enabled": False},
            "plugins": {"search_path": []},
        }

        path = Path(path)
        path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
