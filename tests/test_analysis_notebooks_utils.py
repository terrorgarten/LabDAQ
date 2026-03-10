from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
NOTEBOOKS_DIR = REPO_ROOT / "notebooks"
if str(NOTEBOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(NOTEBOOKS_DIR))

import analysis_utils as au  # noqa: E402

RUN_ROOT = REPO_ROOT / "data" / "buggy8.16"


def test_discover_run_buggy816_artifacts() -> None:
    artifacts = au.discover_run(RUN_ROOT)

    assert artifacts.config_path is not None
    assert artifacts.csv_path is not None
    assert artifacts.metrics_path is not None
    assert artifacts.events_path is not None
    assert artifacts.log_path is not None
    assert len(artifacts.ui_metric_paths) == 3


def test_analysis_utils_smoke_on_buggy816() -> None:
    artifacts = au.discover_run(RUN_ROOT)
    config = au.load_config(artifacts.config_path)
    signal_catalog = au.build_signal_catalog(config)
    csv_summary = au.summarize_measurements(artifacts.csv_path, signal_catalog, chunk_rows=100_000)
    metrics = au.load_supervisor_metrics(artifacts.metrics_path)
    ui_metrics = au.load_ui_metrics(artifacts.ui_metric_paths)
    log_events = au.load_log_events(artifacts.log_path)
    issues = au.build_issue_log(metrics, ui_metrics, csv_summary.signal_audit, log_events)
    plugin_audit = au.build_plugin_audit(csv_summary.signal_audit, config)
    catalog = au.build_run_catalog(REPO_ROOT / "data", chunk_rows=100_000)

    assert len(signal_catalog) == 59
    assert csv_summary.run_summary["total_rows"] == 4507
    assert not csv_summary.signal_audit.empty
    assert {"coverage_pct", "gap_factor", "observed_rate_hz"} <= set(
        csv_summary.signal_audit.columns
    )
    assert not metrics.empty
    assert not ui_metrics.empty
    assert not log_events.empty
    assert not issues.empty
    assert len(plugin_audit) == 11
    assert not catalog.empty
    assert np.isfinite(catalog["health_score"]).all()


def test_discover_run_flat_layout_and_match_config() -> None:
    flat_run_root = REPO_ROOT / "data" / "data_sharp"
    artifacts = au.discover_run(flat_run_root)
    matched = au.find_matching_config(
        artifacts.csv_path,
        (REPO_ROOT / "data").glob("*/run_configs/*.yaml"),
        chunk_rows=100_000,
    )

    assert artifacts.csv_path is not None
    assert len(artifacts.ui_metric_paths) == 3
    assert artifacts.metrics_path is None
    assert artifacts.config_path is None
    assert matched is not None
    assert matched.name == "run_snapshot_20260309-134206.yaml"
