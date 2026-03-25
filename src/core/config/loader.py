from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .models import SystemConfig


def load_system_config(path: str | Path) -> SystemConfig:
    config_path = Path(path)
    with open(config_path, "r", encoding="utf-8") as fh:
        raw: Any = yaml.safe_load(fh)
    plugins_cfg = raw.get("plugins") if isinstance(raw, dict) else None
    if isinstance(plugins_cfg, dict):
        search_path = plugins_cfg.get("search_path")
        if isinstance(search_path, list):
            plugins_cfg["search_path"] = [
                str((config_path.parent / str(item)).resolve())
                if str(item).strip() and not Path(str(item)).expanduser().is_absolute()
                else str(Path(str(item)).expanduser())
                for item in search_path
                if str(item).strip()
            ]
    return SystemConfig.model_validate(raw)
