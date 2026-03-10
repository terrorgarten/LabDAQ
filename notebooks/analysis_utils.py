from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml

LOG_LINE_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}) "
    r"\[(?P<level>[A-Z]+)\] "
    r"\[run=(?P<run>.*?) sess=(?P<session>.*?) att=(?P<attempt>.*?)\] "
    r"(?P<logger>[^:]+): (?P<message>.*)$"
)

TEXT_COLUMNS = {
    "timestamp_utc",
    "timestamp_dt",
    "run_id",
    "acq_state",
    "acq_failure_reason",
    "ui_state",
    "acq_bus_hot_subscriber",
}


@dataclass(slots=True)
class RunArtifacts:
    run_root: Path
    config_path: Path | None
    csv_path: Path | None
    metrics_path: Path | None
    events_path: Path | None
    ui_metric_paths: list[Path]
    log_path: Path | None


@dataclass(slots=True)
class CsvSummary:
    signal_audit: pd.DataFrame
    bucket_counts: pd.DataFrame
    run_summary: dict[str, Any]


def discover_run(run_root: str | Path) -> RunArtifacts:
    root = Path(run_root).expanduser().resolve()
    nested_data_dir = root / "data"
    data_dir = nested_data_dir if nested_data_dir.is_dir() else root
    metrics_dir = data_dir / "metrics"
    if not metrics_dir.is_dir():
        metrics_dir = root / "metrics"
    run_configs_dir = data_dir / "run_configs"
    if not run_configs_dir.is_dir():
        run_configs_dir = root / "run_configs"

    config_candidates = sorted(run_configs_dir.glob("run_snapshot_*.yaml"))
    if not config_candidates and (root / "big.yaml").exists():
        config_candidates = [root / "big.yaml"]

    csv_candidates = sorted(
        path for path in data_dir.glob("*.csv") if not path.name.startswith("ui_debug_metrics")
    )
    metrics_candidates = sorted(metrics_dir.glob("*_supervisor_metrics.csv"))
    events_candidates = sorted(metrics_dir.glob("*_supervisor_events.jsonl"))
    ui_metric_paths = sorted(data_dir.glob("ui_debug_metrics*.csv"))
    log_candidates = sorted((root / "logs").glob("*.log"))

    return RunArtifacts(
        run_root=root,
        config_path=config_candidates[-1] if config_candidates else None,
        csv_path=csv_candidates[-1] if csv_candidates else None,
        metrics_path=metrics_candidates[-1] if metrics_candidates else None,
        events_path=events_candidates[-1] if events_candidates else None,
        ui_metric_paths=ui_metric_paths,
        log_path=log_candidates[-1] if log_candidates else None,
    )


def discover_run_roots(base_dir: str | Path) -> list[Path]:
    roots: list[Path] = []
    for child in sorted(Path(base_dir).expanduser().resolve().iterdir()):
        if not child.is_dir():
            continue
        artifacts = discover_run(child)
        if any(
            [
                artifacts.config_path is not None,
                artifacts.csv_path is not None,
                artifacts.metrics_path is not None,
                artifacts.ui_metric_paths,
            ]
        ):
            roots.append(child.resolve())
    return roots


def load_config(config_path: str | Path | None) -> dict[str, Any]:
    if config_path is None:
        return {}
    with open(config_path, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def build_signal_catalog(config: dict[str, Any]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    rate_lookup: dict[str, float] = {}

    for signal in config.get("signals", []) or []:
        read_cfg = dict(signal.get("read") or {})
        signal_id = str(signal.get("id", "")).strip()
        rate_hz = read_cfg.get("rate_hz")
        if signal_id and rate_hz is not None:
            rate_lookup[signal_id] = float(rate_hz)
        rows.append(
            {
                "signal_id": signal_id,
                "source_kind": "raw",
                "device_id": signal.get("device"),
                "channel": signal.get("channel"),
                "expected_rate_hz": float(rate_hz) if rate_hz is not None else np.nan,
                "mode": read_cfg.get("mode"),
                "batch_size": read_cfg.get("batch_size"),
                "plugin_id": None,
                "plugin_type": None,
                "plugin_inputs": tuple(),
            }
        )

    for plugin in (config.get("plugins") or {}).get("global_plugins") or []:
        plugin_id = str(plugin.get("id", "")).strip() or None
        plugin_type = plugin.get("type")
        inputs = tuple(str(item) for item in (plugin.get("inputs") or []))
        input_rates = [
            float(rate_lookup[item])
            for item in inputs
            if item in rate_lookup and rate_lookup[item] is not None
        ]
        inferred_rate = min(input_rates) if input_rates else np.nan
        for output in plugin.get("outputs") or []:
            output_id = str((output or {}).get("id", "")).strip()
            if not output_id:
                continue
            if not math.isnan(inferred_rate):
                rate_lookup[output_id] = inferred_rate
            rows.append(
                {
                    "signal_id": output_id,
                    "source_kind": "plugin",
                    "device_id": None,
                    "channel": None,
                    "expected_rate_hz": inferred_rate,
                    "mode": "plugin",
                    "batch_size": None,
                    "plugin_id": plugin_id,
                    "plugin_type": plugin_type,
                    "plugin_inputs": inputs,
                }
            )

    catalog = pd.DataFrame(rows)
    if catalog.empty:
        return pd.DataFrame(
            columns=[
                "signal_id",
                "source_kind",
                "device_id",
                "channel",
                "expected_rate_hz",
                "mode",
                "batch_size",
                "plugin_id",
                "plugin_type",
                "plugin_inputs",
            ]
        )
    return catalog.sort_values(["source_kind", "signal_id"]).reset_index(drop=True)


def build_ui_group_signal_map(
    config: dict[str, Any],
) -> tuple[dict[str, list[str]], dict[str, str]]:
    group_to_signals: dict[str, list[str]] = {}
    signal_to_group: dict[str, str] = {}
    ui_cfg = config.get("ui") or {}
    for group in ui_cfg.get("groups") or []:
        group_id = str(group.get("id", "")).strip()
        if not group_id:
            continue
        signals: list[str] = []
        for plot in group.get("plots") or []:
            for curve in plot.get("curves") or []:
                signal_id = str((curve or {}).get("signal_id", "")).strip()
                if not signal_id:
                    continue
                signals.append(signal_id)
                signal_to_group[signal_id] = group_id
        group_to_signals[group_id] = signals
    return group_to_signals, signal_to_group


def collect_signal_ids(csv_path: str | Path | None, *, chunk_rows: int = 250_000) -> set[str]:
    if csv_path is None:
        return set()
    signal_ids: set[str] = set()
    for chunk in pd.read_csv(csv_path, usecols=["signal_id"], chunksize=chunk_rows):
        signal_ids.update(str(item) for item in chunk["signal_id"].dropna().unique())
    return signal_ids


def find_matching_config(
    csv_path: str | Path | None,
    candidate_paths: Iterable[str | Path],
    *,
    chunk_rows: int = 250_000,
) -> Path | None:
    observed = collect_signal_ids(csv_path, chunk_rows=chunk_rows)
    if not observed:
        return None

    best_path: Path | None = None
    best_extra = None
    for candidate in candidate_paths:
        candidate_path = Path(candidate)
        config = load_config(candidate_path)
        catalog = build_signal_catalog(config)
        if catalog.empty:
            continue
        expected = set(catalog["signal_id"].dropna().astype(str))
        if not observed.issubset(expected):
            continue
        extra_count = len(expected - observed)
        if best_extra is None or extra_count < best_extra:
            best_path = candidate_path.resolve()
            best_extra = extra_count
            if extra_count == 0:
                break
    return best_path


def load_supervisor_metrics(metrics_path: str | Path | None) -> pd.DataFrame:
    if metrics_path is None:
        return pd.DataFrame()
    frame = pd.read_csv(metrics_path)
    if frame.empty:
        return frame

    frame["timestamp_dt"] = pd.to_datetime(frame["timestamp_utc"], utc=True, errors="coerce")
    for column in frame.columns:
        if column in TEXT_COLUMNS or column.endswith("_utc"):
            continue
        converted = pd.to_numeric(frame[column], errors="coerce")
        if converted.notna().any() or frame[column].isna().all():
            frame[column] = converted

    defaults = {
        "acq_bus_hot_subscriber": None,
        "acq_bus_hot_queue_fill_pct": np.nan,
        "acq_bus_best_effort_dropped_total": frame.get("acq_bus_dropped"),
        "acq_bus_reliable_blocked_puts_total": np.nan,
        "acq_csv_rows_written": np.nan,
        "acq_csv_buffered_batches": np.nan,
        "acq_csv_last_flush_age_s": np.nan,
        "acq_csv_flush_count": np.nan,
        "acq_csv_fsync_count": np.nan,
        "acq_csv_write_errors": np.nan,
        "acq_plugin_workers": np.nan,
        "acq_plugin_buffered_batches": np.nan,
        "acq_plugin_blocked_puts": np.nan,
        "acq_plugin_total_processed": np.nan,
        "acq_plugin_total_dropped": np.nan,
    }
    for column, value in defaults.items():
        if column not in frame.columns:
            frame[column] = value

    frame = frame.sort_values("timestamp_dt").reset_index(drop=True)
    frame["elapsed_s"] = (frame["timestamp_dt"] - frame["timestamp_dt"].iloc[0]).dt.total_seconds()
    return frame


def load_supervisor_events(events_path: str | Path | None) -> pd.DataFrame:
    if events_path is None:
        return pd.DataFrame()
    rows: list[dict[str, Any]] = []
    with open(events_path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    frame = pd.DataFrame(rows)
    if "timestamp_utc" in frame.columns:
        frame["timestamp_dt"] = pd.to_datetime(frame["timestamp_utc"], utc=True, errors="coerce")
    return frame


def load_ui_metrics(ui_metric_paths: Iterable[str | Path]) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for path_like in ui_metric_paths:
        path = Path(path_like)
        frame = pd.read_csv(path)
        if frame.empty:
            continue
        group_name = path.stem.replace("ui_debug_metrics_", "")
        frame["ui_group"] = group_name
        frame["timestamp_dt"] = pd.to_datetime(
            frame["timestamp"], unit="s", utc=True, errors="coerce"
        )
        if "source_age_s" in frame.columns:
            if "lag_s" in frame.columns:
                frame["lag_s"] = frame["source_age_s"].fillna(frame["lag_s"])
            else:
                frame["lag_s"] = frame["source_age_s"]
        if "input_idle_s" not in frame.columns and "sample_age_s" in frame.columns:
            frame["input_idle_s"] = frame["sample_age_s"]
        frame["queue_fill_pct"] = np.where(
            frame.get("queue_max", 0).fillna(0) > 0,
            frame.get("queue_size", 0).fillna(0) / frame.get("queue_max", 1).fillna(1) * 100.0,
            np.nan,
        )
        frame = frame.sort_values("timestamp_dt").reset_index(drop=True)
        frame["elapsed_s"] = (
            frame["timestamp_dt"] - frame["timestamp_dt"].iloc[0]
        ).dt.total_seconds()
        frames.append(frame)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True, sort=False)


def load_log_events(log_path: str | Path | None) -> pd.DataFrame:
    if log_path is None:
        return pd.DataFrame()
    rows: list[dict[str, Any]] = []
    with open(log_path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.rstrip("\n")
            match = LOG_LINE_RE.match(line)
            if match is None:
                continue
            rows.append(match.groupdict())
    frame = pd.DataFrame(rows)
    if frame.empty:
        return frame
    frame["timestamp_dt"] = pd.to_datetime(frame["timestamp"], utc=False, errors="coerce")
    frame["timestamp_dt"] = frame["timestamp_dt"].dt.tz_localize("Europe/Berlin", nonexistent="NaT")
    frame["timestamp_dt"] = frame["timestamp_dt"].dt.tz_convert("UTC")
    return frame


def load_measurements(
    csv_path: str | Path | None,
    *,
    signal_ids: Iterable[str] | None = None,
    max_rows: int | None = None,
    chunk_rows: int = 250_000,
) -> pd.DataFrame:
    if csv_path is None:
        return pd.DataFrame()
    signal_filter = set(signal_ids or [])
    use_chunks = bool(signal_filter) or max_rows is not None
    if not use_chunks:
        frame = pd.read_csv(csv_path)
        return _normalize_measurements(frame)

    pieces: list[pd.DataFrame] = []
    remaining = max_rows
    for chunk in pd.read_csv(csv_path, chunksize=chunk_rows):
        if signal_filter:
            chunk = chunk[chunk["signal_id"].isin(signal_filter)]
        if remaining is not None:
            if remaining <= 0:
                break
            chunk = chunk.head(remaining)
            remaining -= len(chunk)
        if not chunk.empty:
            pieces.append(chunk)
        if remaining == 0:
            break
    if not pieces:
        return pd.DataFrame()
    return _normalize_measurements(pd.concat(pieces, ignore_index=True, sort=False))


def summarize_measurements(
    csv_path: str | Path | None,
    signal_catalog: pd.DataFrame | None = None,
    *,
    chunk_rows: int = 250_000,
    bucket: str = "1min",
) -> CsvSummary:
    if csv_path is None:
        empty = pd.DataFrame()
        return CsvSummary(signal_audit=empty, bucket_counts=empty, run_summary={})

    states: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "samples": 0,
            "first_timestamp": np.nan,
            "last_timestamp": np.nan,
            "last_seen_timestamp": np.nan,
            "out_of_order_count": 0,
            "max_gap_s": np.nan,
            "rtt_sum_ms": 0.0,
            "rtt_count": 0,
            "max_rtt_ms": np.nan,
            "non_null_values": 0,
            "non_null_value_x": 0,
            "non_null_value_y": 0,
            "min_value": np.nan,
            "max_value": np.nan,
        }
    )
    bucket_counts: dict[tuple[str, pd.Timestamp], int] = defaultdict(int)
    total_rows = 0
    global_min_ts = np.nan
    global_max_ts = np.nan

    for chunk in pd.read_csv(csv_path, chunksize=chunk_rows):
        chunk = _normalize_measurements(chunk)
        if chunk.empty:
            continue
        total_rows += len(chunk)

        chunk_min = chunk["timestamp"].min()
        chunk_max = chunk["timestamp"].max()
        global_min_ts = chunk_min if np.isnan(global_min_ts) else min(global_min_ts, chunk_min)
        global_max_ts = chunk_max if np.isnan(global_max_ts) else max(global_max_ts, chunk_max)

        for row in chunk.itertuples(index=False):
            signal_id = str(row.signal_id)
            state = states[signal_id]
            state["samples"] += 1

            timestamp = float(row.timestamp)
            if np.isnan(state["first_timestamp"]):
                state["first_timestamp"] = timestamp
            state["last_timestamp"] = timestamp

            last_seen = state["last_seen_timestamp"]
            if not np.isnan(last_seen):
                delta = timestamp - last_seen
                if delta < 0:
                    state["out_of_order_count"] += 1
                elif np.isnan(state["max_gap_s"]):
                    state["max_gap_s"] = delta
                else:
                    state["max_gap_s"] = max(float(state["max_gap_s"]), delta)
            state["last_seen_timestamp"] = timestamp

            if not pd.isna(row.value):
                state["non_null_values"] += 1
                value = float(row.value)
                if np.isnan(state["min_value"]):
                    state["min_value"] = value
                    state["max_value"] = value
                else:
                    state["min_value"] = min(float(state["min_value"]), value)
                    state["max_value"] = max(float(state["max_value"]), value)
            if not pd.isna(row.value_x):
                state["non_null_value_x"] += 1
            if not pd.isna(row.value_y):
                state["non_null_value_y"] += 1
            if not pd.isna(row.rtt_ms):
                rtt = float(row.rtt_ms)
                state["rtt_sum_ms"] += rtt
                state["rtt_count"] += 1
                if np.isnan(state["max_rtt_ms"]):
                    state["max_rtt_ms"] = rtt
                else:
                    state["max_rtt_ms"] = max(float(state["max_rtt_ms"]), rtt)

        chunk_buckets = (
            chunk.assign(bucket_start_dt=chunk["timestamp_dt"].dt.floor(bucket))
            .groupby(["signal_id", "bucket_start_dt"], dropna=True)
            .size()
        )
        for (signal_id, bucket_start), count in chunk_buckets.items():
            bucket_counts[(str(signal_id), bucket_start)] += int(count)

    rows: list[dict[str, Any]] = []
    global_duration_s = (
        float(global_max_ts - global_min_ts)
        if not (np.isnan(global_min_ts) or np.isnan(global_max_ts))
        else 0.0
    )
    for signal_id, state in states.items():
        sample_count = int(state["samples"])
        first_timestamp = float(state["first_timestamp"])
        last_timestamp = float(state["last_timestamp"])
        active_duration_s = max(0.0, last_timestamp - first_timestamp) if sample_count else 0.0
        rows.append(
            {
                "signal_id": signal_id,
                "samples": sample_count,
                "first_timestamp": first_timestamp,
                "last_timestamp": last_timestamp,
                "first_timestamp_dt": pd.to_datetime(first_timestamp, unit="s", utc=True),
                "last_timestamp_dt": pd.to_datetime(last_timestamp, unit="s", utc=True),
                "active_duration_s": active_duration_s,
                "observed_rate_hz": (
                    sample_count / global_duration_s if global_duration_s > 0 else np.nan
                ),
                "active_rate_hz": (
                    sample_count / active_duration_s if active_duration_s > 0 else np.nan
                ),
                "out_of_order_count": int(state["out_of_order_count"]),
                "max_gap_s": state["max_gap_s"],
                "rtt_ms_mean": (
                    float(state["rtt_sum_ms"]) / int(state["rtt_count"])
                    if state["rtt_count"] > 0
                    else np.nan
                ),
                "rtt_ms_max": state["max_rtt_ms"],
                "non_null_values": int(state["non_null_values"]),
                "non_null_value_x": int(state["non_null_value_x"]),
                "non_null_value_y": int(state["non_null_value_y"]),
                "min_value": state["min_value"],
                "max_value": state["max_value"],
            }
        )

    signal_audit = pd.DataFrame(rows)
    if not signal_audit.empty:
        signal_audit = signal_audit.sort_values("signal_id").reset_index(drop=True)
    if signal_catalog is not None and not signal_catalog.empty:
        signal_audit = signal_catalog.merge(signal_audit, how="left", on="signal_id")
        signal_audit["samples"] = signal_audit["samples"].fillna(0).astype(int)
        signal_audit["non_null_values"] = signal_audit["non_null_values"].fillna(0).astype(int)
        signal_audit["non_null_value_x"] = signal_audit["non_null_value_x"].fillna(0).astype(int)
        signal_audit["non_null_value_y"] = signal_audit["non_null_value_y"].fillna(0).astype(int)
        signal_audit["out_of_order_count"] = (
            signal_audit["out_of_order_count"].fillna(0).astype(int)
        )
        expected = signal_audit["expected_rate_hz"].astype(float) * global_duration_s
        signal_audit["expected_samples"] = expected
        signal_audit["coverage_pct"] = np.where(
            expected > 0,
            signal_audit["samples"] / expected * 100.0,
            np.nan,
        )
        signal_audit["gap_factor"] = signal_audit["max_gap_s"] * signal_audit["expected_rate_hz"]
    else:
        signal_audit["expected_samples"] = np.nan
        signal_audit["coverage_pct"] = np.nan
        signal_audit["gap_factor"] = np.nan

    bucket_rows = [
        {
            "signal_id": signal_id,
            "bucket_start_dt": bucket_start,
            "samples": count,
        }
        for (signal_id, bucket_start), count in bucket_counts.items()
    ]
    bucket_frame = pd.DataFrame(bucket_rows)
    if not bucket_frame.empty:
        bucket_frame = bucket_frame.sort_values(["bucket_start_dt", "signal_id"]).reset_index(
            drop=True
        )
        if signal_catalog is not None and not signal_catalog.empty:
            bucket_frame = bucket_frame.merge(signal_catalog, how="left", on="signal_id")

    run_summary = {
        "total_rows": total_rows,
        "run_start_dt": pd.to_datetime(global_min_ts, unit="s", utc=True)
        if not np.isnan(global_min_ts)
        else pd.NaT,
        "run_end_dt": pd.to_datetime(global_max_ts, unit="s", utc=True)
        if not np.isnan(global_max_ts)
        else pd.NaT,
        "run_duration_s": global_duration_s,
        "signals_seen": int(signal_audit["samples"].gt(0).sum())
        if not signal_audit.empty
        else len(states),
    }
    return CsvSummary(
        signal_audit=signal_audit, bucket_counts=bucket_frame, run_summary=run_summary
    )


def build_plugin_audit(signal_audit: pd.DataFrame, config: dict[str, Any]) -> pd.DataFrame:
    if signal_audit.empty:
        return pd.DataFrame()
    sample_lookup = signal_audit.set_index("signal_id")["samples"].to_dict()
    rate_lookup = signal_audit.set_index("signal_id")["observed_rate_hz"].to_dict()

    rows: list[dict[str, Any]] = []
    for plugin in (config.get("plugins") or {}).get("global_plugins") or []:
        plugin_id = plugin.get("id")
        inputs = [str(item) for item in (plugin.get("inputs") or [])]
        input_samples = [sample_lookup.get(item, 0) for item in inputs]
        input_rates = [rate_lookup.get(item, np.nan) for item in inputs]
        min_input_samples = min(input_samples) if input_samples else np.nan
        max_input_samples = max(input_samples) if input_samples else np.nan
        mean_input_rate = np.nanmean(input_rates) if input_rates else np.nan
        for output in plugin.get("outputs") or []:
            output_id = (output or {}).get("id")
            output_samples = sample_lookup.get(output_id, 0)
            rows.append(
                {
                    "plugin_id": plugin_id,
                    "plugin_type": plugin.get("type"),
                    "output_id": output_id,
                    "inputs": tuple(inputs),
                    "input_count": len(inputs),
                    "min_input_samples": min_input_samples,
                    "max_input_samples": max_input_samples,
                    "input_sample_spread": (
                        max_input_samples - min_input_samples
                        if not any(pd.isna([min_input_samples, max_input_samples]))
                        else np.nan
                    ),
                    "output_samples": output_samples,
                    "output_vs_min_input_pct": (
                        output_samples / min_input_samples * 100.0
                        if min_input_samples and min_input_samples > 0
                        else np.nan
                    ),
                    "mean_input_rate_hz": mean_input_rate,
                    "params": dict(plugin.get("params") or {}),
                }
            )
    return pd.DataFrame(rows)


def build_ui_summary(ui_metrics: pd.DataFrame) -> pd.DataFrame:
    if ui_metrics.empty:
        return pd.DataFrame()
    grouped = ui_metrics.groupby("ui_group", dropna=False)
    summary = grouped.agg(
        samples=("timestamp", "size"),
        duration_s=("elapsed_s", "max"),
        max_queue_fill_pct=("queue_fill_pct", "max"),
        mean_queue_fill_pct=("queue_fill_pct", "mean"),
        max_lag_s=("lag_s", "max"),
        mean_lag_s=("lag_s", "mean"),
        max_transport_idle_s=("transport_idle_s", "max"),
        backend_cpu_percent_mean=("backend_cpu_percent", "mean"),
        backend_memory_mb_max=("backend_memory_mb", "max"),
    ).reset_index()
    last_rows = grouped.tail(1)[["ui_group", "updates_sent", "updates_dropped", "bytes_sent"]]
    return summary.merge(last_rows, how="left", on="ui_group").sort_values("ui_group")


def build_run_overview(
    artifacts: RunArtifacts,
    config: dict[str, Any],
    csv_summary: CsvSummary,
    metrics: pd.DataFrame,
    ui_metrics: pd.DataFrame,
    log_events: pd.DataFrame,
) -> pd.DataFrame:
    catalog = build_signal_catalog(config)
    raw_count = int((catalog["source_kind"] == "raw").sum()) if not catalog.empty else 0
    plugin_count = int((catalog["source_kind"] == "plugin").sum()) if not catalog.empty else 0
    expected_raw_rate = (
        float(catalog.loc[catalog["source_kind"] == "raw", "expected_rate_hz"].fillna(0).sum())
        if not catalog.empty
        else 0.0
    )
    ui_summary = build_ui_summary(ui_metrics)
    latest_metrics = metrics.tail(1).iloc[0].to_dict() if not metrics.empty else {}
    log_error_count = (
        int(log_events["level"].isin(["ERROR", "CRITICAL"]).sum()) if not log_events.empty else 0
    )
    log_warning_count = int((log_events["level"] == "WARNING").sum()) if not log_events.empty else 0

    rows = [
        ("run_root", artifacts.run_root.name),
        ("config_path", artifacts.config_path.name if artifacts.config_path else None),
        ("csv_file", artifacts.csv_path.name if artifacts.csv_path else None),
        ("devices", len(config.get("devices", []) or [])),
        ("raw_signals", raw_count),
        ("plugin_outputs", plugin_count),
        ("expected_raw_rate_hz", round(expected_raw_rate, 3)),
        ("csv_rows", csv_summary.run_summary.get("total_rows")),
        ("signals_seen", csv_summary.run_summary.get("signals_seen")),
        ("run_duration_s", round(float(csv_summary.run_summary.get("run_duration_s", 0.0)), 2)),
        ("run_start_utc", csv_summary.run_summary.get("run_start_dt")),
        ("run_end_utc", csv_summary.run_summary.get("run_end_dt")),
        ("ui_groups", int(ui_summary["ui_group"].nunique()) if not ui_summary.empty else 0),
        (
            "ui_updates_dropped_total",
            int(ui_summary["updates_dropped"].fillna(0).sum()) if not ui_summary.empty else 0,
        ),
        ("ui_max_lag_s", float(ui_summary["max_lag_s"].max()) if not ui_summary.empty else np.nan),
        ("bus_dropped_final", latest_metrics.get("acq_bus_dropped")),
        ("bus_reliable_blocked_final", latest_metrics.get("acq_bus_reliable_blocked_puts_total")),
        ("csv_write_errors_final", latest_metrics.get("acq_csv_write_errors")),
        ("plugin_dropped_final", latest_metrics.get("acq_plugin_total_dropped")),
        ("hot_subscriber_final", latest_metrics.get("acq_bus_hot_subscriber")),
        ("log_warnings", log_warning_count),
        ("log_errors", log_error_count),
    ]
    return pd.DataFrame(rows, columns=["metric", "value"])


def build_issue_log(
    metrics: pd.DataFrame,
    ui_metrics: pd.DataFrame,
    signal_audit: pd.DataFrame,
    log_events: pd.DataFrame,
    *,
    ui_queue_warn_pct: float = 80.0,
    ui_lag_warn_s: float = 1.0,
    signal_gap_warn_factor: float = 3.0,
    coverage_warn_pct: float = 90.0,
) -> pd.DataFrame:
    issues: list[dict[str, Any]] = []

    if not ui_metrics.empty:
        flagged_ui = ui_metrics.loc[
            (ui_metrics["queue_fill_pct"] >= ui_queue_warn_pct)
            | (ui_metrics["lag_s"] >= ui_lag_warn_s)
        ]
        for row in flagged_ui.itertuples(index=False):
            issues.append(
                {
                    "timestamp_dt": row.timestamp_dt,
                    "source": "ui",
                    "entity": row.ui_group,
                    "severity": "warning" if row.lag_s < ui_lag_warn_s * 2 else "critical",
                    "metric": "ui_pressure",
                    "value": max(_safe_float(row.queue_fill_pct), _safe_float(row.lag_s)),
                    "detail": (
                        f"queue_fill_pct={_safe_float(row.queue_fill_pct):.1f}, "
                        f"lag_s={_safe_float(row.lag_s):.3f}, "
                        f"updates_dropped={int(getattr(row, 'updates_dropped', 0) or 0)}"
                    ),
                }
            )

    if not metrics.empty:
        metric_rules = [
            ("acq_bus_dropped", "bus", "warning"),
            ("acq_bus_reliable_blocked_puts_total", "bus", "warning"),
            ("acq_csv_write_errors", "csv", "critical"),
            ("acq_plugin_total_dropped", "plugin", "critical"),
        ]
        for column, source, severity in metric_rules:
            if column not in metrics.columns:
                continue
            delta = metrics[column].diff().fillna(metrics[column]).clip(lower=0)
            for idx, row in metrics.loc[delta > 0].iterrows():
                issues.append(
                    {
                        "timestamp_dt": row["timestamp_dt"],
                        "source": source,
                        "entity": column,
                        "severity": severity,
                        "metric": column,
                        "value": _safe_float(row.get(column)),
                        "detail": f"delta={_safe_float(delta.loc[idx])}",
                    }
                )

    if not signal_audit.empty:
        gap_mask = signal_audit["gap_factor"].fillna(0) >= signal_gap_warn_factor
        coverage_mask = signal_audit["coverage_pct"].fillna(100.0) < coverage_warn_pct
        order_mask = signal_audit["out_of_order_count"].fillna(0) > 0
        flagged = signal_audit.loc[gap_mask | coverage_mask | order_mask]
        for row in flagged.itertuples(index=False):
            detail_parts = []
            if not pd.isna(getattr(row, "coverage_pct", np.nan)):
                detail_parts.append(f"coverage_pct={float(row.coverage_pct):.1f}")
            if not pd.isna(getattr(row, "gap_factor", np.nan)):
                detail_parts.append(f"gap_factor={float(row.gap_factor):.2f}")
            if int(getattr(row, "out_of_order_count", 0) or 0) > 0:
                detail_parts.append(f"out_of_order_count={int(row.out_of_order_count)}")
            issues.append(
                {
                    "timestamp_dt": getattr(row, "last_timestamp_dt", pd.NaT),
                    "source": "csv",
                    "entity": row.signal_id,
                    "severity": "warning",
                    "metric": "signal_integrity",
                    "value": _safe_float(getattr(row, "coverage_pct", np.nan), default=np.nan),
                    "detail": ", ".join(detail_parts),
                }
            )

    if not log_events.empty:
        for row in log_events.loc[
            log_events["level"].isin(["WARNING", "ERROR", "CRITICAL"])
        ].itertuples(index=False):
            issues.append(
                {
                    "timestamp_dt": row.timestamp_dt,
                    "source": "log",
                    "entity": row.logger,
                    "severity": str(row.level).lower(),
                    "metric": "log_message",
                    "value": np.nan,
                    "detail": row.message,
                }
            )

    issue_frame = pd.DataFrame(issues)
    if issue_frame.empty:
        return issue_frame
    return issue_frame.sort_values(["timestamp_dt", "source", "entity"]).reset_index(drop=True)


def build_run_catalog(base_dir: str | Path, *, chunk_rows: int = 250_000) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for run_root in discover_run_roots(base_dir):
        artifacts = discover_run(run_root)
        config = load_config(artifacts.config_path)
        signal_catalog = build_signal_catalog(config)
        csv_summary = summarize_measurements(
            artifacts.csv_path, signal_catalog, chunk_rows=chunk_rows
        )
        metrics = load_supervisor_metrics(artifacts.metrics_path)
        ui_metrics = load_ui_metrics(artifacts.ui_metric_paths)
        ui_summary = build_ui_summary(ui_metrics)
        log_events = load_log_events(artifacts.log_path)
        latest_metrics = metrics.tail(1).iloc[0].to_dict() if not metrics.empty else {}

        row = {
            "run_root": run_root.name,
            "devices": len(config.get("devices", []) or []),
            "raw_signals": int((signal_catalog["source_kind"] == "raw").sum())
            if not signal_catalog.empty
            else 0,
            "plugin_outputs": int((signal_catalog["source_kind"] == "plugin").sum())
            if not signal_catalog.empty
            else 0,
            "expected_raw_rate_hz": float(
                signal_catalog.loc[signal_catalog["source_kind"] == "raw", "expected_rate_hz"]
                .fillna(0)
                .sum()
            )
            if not signal_catalog.empty
            else 0.0,
            "csv_rows": int(csv_summary.run_summary.get("total_rows", 0) or 0),
            "run_duration_s": float(csv_summary.run_summary.get("run_duration_s", 0.0) or 0.0),
            "signals_seen": int(csv_summary.run_summary.get("signals_seen", 0) or 0),
            "ui_groups": int(ui_summary["ui_group"].nunique()) if not ui_summary.empty else 0,
            "ui_updates_dropped_total": int(ui_summary["updates_dropped"].fillna(0).sum())
            if not ui_summary.empty
            else 0,
            "ui_max_lag_s": float(ui_summary["max_lag_s"].max())
            if not ui_summary.empty
            else np.nan,
            "ui_max_queue_fill_pct": float(ui_summary["max_queue_fill_pct"].max())
            if not ui_summary.empty
            else np.nan,
            "bus_dropped_final": latest_metrics.get("acq_bus_dropped"),
            "bus_reliable_blocked_final": latest_metrics.get("acq_bus_reliable_blocked_puts_total"),
            "csv_write_errors_final": latest_metrics.get("acq_csv_write_errors"),
            "plugin_dropped_final": latest_metrics.get("acq_plugin_total_dropped"),
            "hot_subscriber_final": latest_metrics.get("acq_bus_hot_subscriber"),
            "log_warning_count": int((log_events["level"] == "WARNING").sum())
            if not log_events.empty
            else 0,
            "log_error_count": int(log_events["level"].isin(["ERROR", "CRITICAL"]).sum())
            if not log_events.empty
            else 0,
            "signal_gap_issues": int(csv_summary.signal_audit["gap_factor"].fillna(0).ge(3.0).sum())
            if not csv_summary.signal_audit.empty
            else 0,
            "signal_coverage_issues": int(
                csv_summary.signal_audit["coverage_pct"].fillna(100.0).lt(90.0).sum()
            )
            if not csv_summary.signal_audit.empty
            else 0,
        }
        row["health_score"] = (
            _safe_float(row["csv_write_errors_final"]) * 1000.0
            + _safe_float(row["plugin_dropped_final"]) * 500.0
            + _safe_float(row["bus_reliable_blocked_final"]) * 0.5
            + _safe_float(row["signal_gap_issues"]) * 20.0
            + _safe_float(row["signal_coverage_issues"]) * 10.0
            + _safe_float(row["ui_updates_dropped_total"]) * 0.01
            + _safe_float(row["log_error_count"]) * 50.0
        )
        rows.append(row)

    catalog = pd.DataFrame(rows)
    if catalog.empty:
        return catalog
    return catalog.sort_values(["health_score", "run_root"], ascending=[False, True]).reset_index(
        drop=True
    )


def plot_run_dashboard(
    csv_summary: CsvSummary,
    metrics: pd.DataFrame,
    ui_metrics: pd.DataFrame,
    events: pd.DataFrame,
    log_events: pd.DataFrame,
    *,
    top_n_signals: int = 12,
) -> plt.Figure:
    figure, axes = plt.subplots(3, 2, figsize=(18, 14))
    axes = axes.ravel()

    if not metrics.empty:
        axes[0].plot(metrics["elapsed_s"], metrics["acq_bus_dropped"], label="Bus dropped")
        if "acq_bus_reliable_blocked_puts_total" in metrics:
            axes[0].plot(
                metrics["elapsed_s"],
                metrics["acq_bus_reliable_blocked_puts_total"],
                label="Reliable blocked puts",
            )
        if "acq_csv_write_errors" in metrics:
            axes[0].plot(
                metrics["elapsed_s"], metrics["acq_csv_write_errors"], label="CSV write errors"
            )
        if "acq_plugin_total_dropped" in metrics:
            axes[0].plot(
                metrics["elapsed_s"],
                metrics["acq_plugin_total_dropped"],
                label="Plugin dropped",
            )
        axes[0].set_title("Supervisor durability counters")
        axes[0].set_xlabel("Elapsed seconds")
        axes[0].set_ylabel("Cumulative count")
        axes[0].grid(True, alpha=0.3)
        axes[0].legend()
    else:
        axes[0].text(0.5, 0.5, "No supervisor metrics", ha="center", va="center")
        axes[0].set_axis_off()

    if not ui_metrics.empty:
        for group_name, group_frame in ui_metrics.groupby("ui_group"):
            axes[1].plot(group_frame["elapsed_s"], group_frame["lag_s"], label=group_name)
        axes[1].axhline(1.0, color="orange", linestyle="--", linewidth=1)
        axes[1].set_title("UI lag by group")
        axes[1].set_xlabel("Elapsed seconds")
        axes[1].set_ylabel("Lag (s)")
        axes[1].grid(True, alpha=0.3)
        axes[1].legend()
    else:
        axes[1].text(0.5, 0.5, "No UI metrics", ha="center", va="center")
        axes[1].set_axis_off()

    if not ui_metrics.empty:
        for group_name, group_frame in ui_metrics.groupby("ui_group"):
            axes[2].plot(
                group_frame["elapsed_s"],
                group_frame["queue_fill_pct"],
                label=f"{group_name} queue fill",
            )
        axes[2].axhline(80.0, color="orange", linestyle="--", linewidth=1)
        axes[2].set_title("UI queue fill")
        axes[2].set_xlabel("Elapsed seconds")
        axes[2].set_ylabel("Queue fill (%)")
        axes[2].grid(True, alpha=0.3)
        axes[2].legend()
    else:
        axes[2].text(0.5, 0.5, "No UI metrics", ha="center", va="center")
        axes[2].set_axis_off()

    if not csv_summary.bucket_counts.empty:
        bucket_totals = (
            csv_summary.bucket_counts.groupby("bucket_start_dt", dropna=True)["samples"]
            .sum()
            .reset_index()
        )
        axes[3].plot(bucket_totals["bucket_start_dt"], bucket_totals["samples"])
        axes[3].set_title("CSV throughput by bucket")
        axes[3].set_xlabel("UTC time")
        axes[3].set_ylabel("Samples per bucket")
        axes[3].grid(True, alpha=0.3)
    else:
        axes[3].text(0.5, 0.5, "No bucketed CSV data", ha="center", va="center")
        axes[3].set_axis_off()

    if not csv_summary.signal_audit.empty:
        worst = csv_summary.signal_audit.sort_values(
            ["coverage_pct", "max_gap_s"], ascending=[True, False], na_position="last"
        ).head(top_n_signals)
        labels = worst["signal_id"].astype(str)
        values = worst["coverage_pct"].fillna(0)
        axes[4].barh(labels, values, color="steelblue")
        axes[4].axvline(90.0, color="orange", linestyle="--", linewidth=1)
        axes[4].set_title(f"Lowest coverage signals (top {top_n_signals})")
        axes[4].set_xlabel("Coverage (%)")
        axes[4].invert_yaxis()
        axes[4].grid(True, alpha=0.3, axis="x")
    else:
        axes[4].text(0.5, 0.5, "No CSV audit", ha="center", va="center")
        axes[4].set_axis_off()

    event_counts = pd.Series(dtype=int)
    if not events.empty and "event" in events.columns:
        event_counts = events["event"].value_counts().head(8)
    elif not log_events.empty:
        event_counts = log_events["level"].value_counts().head(8)
    if not event_counts.empty:
        axes[5].barh(event_counts.index.astype(str), event_counts.values, color="slategray")
        axes[5].set_title("Event / log severity counts")
        axes[5].set_xlabel("Count")
        axes[5].invert_yaxis()
        axes[5].grid(True, alpha=0.3, axis="x")
    else:
        axes[5].text(0.5, 0.5, "No events or logs", ha="center", va="center")
        axes[5].set_axis_off()

    figure.tight_layout()
    return figure


def plot_signal_health(signal_audit: pd.DataFrame, *, top_n: int = 16) -> plt.Figure:
    figure, axes = plt.subplots(2, 2, figsize=(18, 12))
    axes = axes.ravel()

    if signal_audit.empty:
        for axis in axes:
            axis.text(0.5, 0.5, "No signal audit", ha="center", va="center")
            axis.set_axis_off()
        figure.tight_layout()
        return figure

    raw_audit = signal_audit.loc[signal_audit["source_kind"].fillna("raw") == "raw"].copy()
    plugin_audit = signal_audit.loc[signal_audit["source_kind"].fillna("") == "plugin"].copy()

    if not raw_audit.empty:
        axes[0].scatter(
            raw_audit["expected_rate_hz"],
            raw_audit["observed_rate_hz"],
            c=raw_audit["coverage_pct"].fillna(0),
            cmap="viridis",
            alpha=0.8,
        )
        limit = max(
            raw_audit["expected_rate_hz"].fillna(0).max(),
            raw_audit["observed_rate_hz"].fillna(0).max(),
            1.0,
        )
        axes[0].plot([0, limit], [0, limit], linestyle="--", color="orange", linewidth=1)
        axes[0].set_title("Raw signal expected vs observed rate")
        axes[0].set_xlabel("Expected rate (Hz)")
        axes[0].set_ylabel("Observed rate (Hz)")
        axes[0].grid(True, alpha=0.3)
    else:
        axes[0].text(0.5, 0.5, "No raw signal audit", ha="center", va="center")
        axes[0].set_axis_off()

    worst_gap = signal_audit.sort_values("max_gap_s", ascending=False, na_position="last").head(
        top_n
    )
    axes[1].barh(
        worst_gap["signal_id"].astype(str), worst_gap["max_gap_s"].fillna(0), color="firebrick"
    )
    axes[1].set_title(f"Largest per-signal gaps (top {top_n})")
    axes[1].set_xlabel("Max gap (s)")
    axes[1].invert_yaxis()
    axes[1].grid(True, alpha=0.3, axis="x")

    worst_rtt = signal_audit.sort_values("rtt_ms_max", ascending=False, na_position="last").head(
        top_n
    )
    axes[2].barh(
        worst_rtt["signal_id"].astype(str), worst_rtt["rtt_ms_max"].fillna(0), color="darkcyan"
    )
    axes[2].set_title(f"Highest RTT signals (top {top_n})")
    axes[2].set_xlabel("Max RTT (ms)")
    axes[2].invert_yaxis()
    axes[2].grid(True, alpha=0.3, axis="x")

    if not plugin_audit.empty:
        axes[3].barh(
            plugin_audit["signal_id"].astype(str),
            plugin_audit["coverage_pct"].fillna(0),
            color="mediumpurple",
        )
        axes[3].axvline(90.0, color="orange", linestyle="--", linewidth=1)
        axes[3].set_title("Plugin output coverage")
        axes[3].set_xlabel("Coverage (%)")
        axes[3].invert_yaxis()
        axes[3].grid(True, alpha=0.3, axis="x")
    else:
        device_counts = (
            raw_audit.groupby("device_id", dropna=False)["samples"]
            .sum()
            .sort_values(ascending=False)
        )
        axes[3].barh(device_counts.index.astype(str), device_counts.values, color="olive")
        axes[3].set_title("Samples by device")
        axes[3].set_xlabel("Samples")
        axes[3].invert_yaxis()
        axes[3].grid(True, alpha=0.3, axis="x")

    figure.tight_layout()
    return figure


def plot_run_comparison(catalog: pd.DataFrame) -> plt.Figure:
    figure, axes = plt.subplots(2, 2, figsize=(18, 12))
    axes = axes.ravel()

    if catalog.empty:
        for axis in axes:
            axis.text(0.5, 0.5, "No runs discovered", ha="center", va="center")
            axis.set_axis_off()
        figure.tight_layout()
        return figure

    ordered = catalog.sort_values("health_score", ascending=False)
    labels = ordered["run_root"].astype(str)

    axes[0].bar(labels, ordered["health_score"], color="firebrick")
    axes[0].set_title("Run health score")
    axes[0].set_ylabel("Score")
    axes[0].tick_params(axis="x", rotation=35)
    axes[0].grid(True, alpha=0.3, axis="y")

    axes[1].bar(labels, ordered["ui_updates_dropped_total"], color="darkorange", label="UI dropped")
    axes[1].plot(labels, ordered["ui_max_lag_s"], color="navy", marker="o", label="UI max lag (s)")
    axes[1].set_title("UI pressure comparison")
    axes[1].tick_params(axis="x", rotation=35)
    axes[1].grid(True, alpha=0.3, axis="y")
    axes[1].legend()

    axes[2].bar(
        labels, ordered["bus_dropped_final"].fillna(0), color="steelblue", label="Bus dropped"
    )
    axes[2].bar(
        labels,
        ordered["bus_reliable_blocked_final"].fillna(0),
        color="slategray",
        alpha=0.7,
        label="Reliable blocked",
    )
    axes[2].set_title("Bus durability pressure")
    axes[2].tick_params(axis="x", rotation=35)
    axes[2].grid(True, alpha=0.3, axis="y")
    axes[2].legend()

    scatter = axes[3].scatter(
        ordered["expected_raw_rate_hz"],
        ordered["csv_rows"],
        c=ordered["health_score"],
        cmap="viridis",
        s=np.maximum(ordered["raw_signals"], 1) * 20,
    )
    axes[3].set_title("Configured load vs recorded volume")
    axes[3].set_xlabel("Expected raw rate (Hz)")
    axes[3].set_ylabel("CSV rows")
    axes[3].grid(True, alpha=0.3)
    figure.colorbar(scatter, ax=axes[3], label="Health score")

    figure.tight_layout()
    return figure


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(numeric) else numeric


def _normalize_measurements(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame
    normalized = frame.copy()
    for column in ("timestamp", "dt", "value_index", "value", "value_x", "value_y", "rtt_ms"):
        if column in normalized.columns:
            normalized[column] = pd.to_numeric(normalized[column], errors="coerce")
    normalized["timestamp_dt"] = pd.to_datetime(
        normalized["timestamp"], unit="s", utc=True, errors="coerce"
    )
    return normalized.sort_values(["timestamp_dt", "signal_id", "value_index"]).reset_index(
        drop=True
    )
