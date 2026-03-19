from __future__ import annotations

from pathlib import Path

from src.core.output_paths import (
    DEFAULT_OUTPUT_ROOT,
    extract_csv_output_directory,
    resolve_metrics_dir,
    resolve_output_root,
    resolve_run_configs_dir,
)


def test_output_path_helpers_default_to_data_root() -> None:
    assert resolve_output_root(None) == DEFAULT_OUTPUT_ROOT
    assert resolve_output_root("") == DEFAULT_OUTPUT_ROOT
    assert resolve_metrics_dir(None) == Path("data") / "metrics"
    assert resolve_run_configs_dir(None) == Path("data") / "run_configs"


def test_output_path_helpers_follow_csv_directory() -> None:
    config = {"csv_sink": {"directory": "data_sharp"}}
    assert extract_csv_output_directory(config) == "data_sharp"
    assert resolve_output_root("data_sharp") == Path("data_sharp")
    assert resolve_metrics_dir("data_sharp") == Path("data_sharp") / "metrics"
    assert resolve_run_configs_dir("data_sharp") == Path("data_sharp") / "run_configs"
