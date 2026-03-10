from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping


DEFAULT_OUTPUT_ROOT = Path("data")


def resolve_output_root(directory: str | Path | None) -> Path:
    """Resolve the root directory for run-scoped artifacts."""
    if directory is None:
        return DEFAULT_OUTPUT_ROOT
    text = str(directory).strip()
    if not text:
        return DEFAULT_OUTPUT_ROOT
    return Path(text)


def resolve_metrics_dir(directory: str | Path | None) -> Path:
    return resolve_output_root(directory) / "metrics"


def resolve_run_configs_dir(directory: str | Path | None) -> Path:
    return resolve_output_root(directory) / "run_configs"


def extract_csv_output_directory(config_dict: Mapping[str, Any]) -> str | None:
    csv_cfg = config_dict.get("csv_sink")
    if not isinstance(csv_cfg, Mapping):
        return None
    raw = csv_cfg.get("directory")
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None
