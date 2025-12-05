from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .models import SystemConfig


def load_system_config(path: str | Path) -> SystemConfig:
    with open(path, "r", encoding="utf-8") as fh:
        raw: Any = yaml.safe_load(fh)
    return SystemConfig.model_validate(raw)

