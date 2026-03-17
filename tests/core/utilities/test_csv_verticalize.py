from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import pytest
from src.core.utilities import csv_verticalize


def _write_csv(path: Path, rows: list[list[str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerows(rows)


def _read_csv(path: Path) -> list[list[str]]:
    with path.open("r", newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


def _human_time(timestamp_text: str) -> str:
    return datetime.fromtimestamp(float(timestamp_text)).strftime("%Y-%m-%d %H:%M:%S")


def test_verticalize_csv_output_groups_scalar_signals_by_sample_index(tmp_path: Path) -> None:
    source = tmp_path / "run.csv"
    _write_csv(
        source,
        [
            [
                "timestamp",
                "signal_id",
                "mode",
                "dt",
                "value_index",
                "value",
                "value_x",
                "value_y",
                "rtt_ms",
            ],
            ["1.0", "sig_a", "single", "", "0", "10.5", "", "", "0.1"],
            ["1.1", "sig_b", "single", "", "0", "20.5", "", "", "0.2"],
            ["2.0", "sig_a", "single", "", "1", "11.5", "", "", "0.1"],
        ],
    )

    output = csv_verticalize.verticalize_csv_output(source)

    assert _read_csv(output) == [
        [
            "human_time",
            "timestamp_sig_a",
            "sig_a_value",
            "timestamp_sig_b",
            "sig_b_value",
        ],
        [_human_time("1.0"), "1.0", "10.5", "1.1", "20.5"],
        [_human_time("2.0"), "2.0", "11.5", "", ""],
    ]


def test_verticalize_csv_output_preserves_xy_signals(tmp_path: Path) -> None:
    source = tmp_path / "curve.csv"
    _write_csv(
        source,
        [
            [
                "timestamp",
                "signal_id",
                "mode",
                "dt",
                "value_index",
                "value",
                "value_x",
                "value_y",
                "rtt_ms",
            ],
            ["10.0", "iv_curve", "single", "", "0", "", "0.1", "1.1", ""],
            ["11.0", "iv_curve", "single", "", "1", "", "0.2", "1.2", ""],
            ["12.0", "temp", "single", "", "0", "40.0", "", "", ""],
        ],
    )

    output = csv_verticalize.verticalize_csv_output(source)

    assert _read_csv(output) == [
        [
            "human_time",
            "timestamp_iv_curve",
            "iv_curve_x",
            "iv_curve_y",
            "timestamp_temp",
            "temp_value",
        ],
        [_human_time("10.0"), "10.0", "0.1", "1.1", "12.0", "40.0"],
        [_human_time("11.0"), "11.0", "0.2", "1.2", "", ""],
    ]


def test_verticalize_csv_output_rejects_mixed_signal_layouts(tmp_path: Path) -> None:
    source = tmp_path / "mixed.csv"
    _write_csv(
        source,
        [
            [
                "timestamp",
                "signal_id",
                "mode",
                "dt",
                "value_index",
                "value",
                "value_x",
                "value_y",
                "rtt_ms",
            ],
            ["1.0", "sig_a", "single", "", "0", "10.5", "", "", ""],
            ["2.0", "sig_a", "single", "", "1", "", "0.2", "1.2", ""],
        ],
    )

    with pytest.raises(ValueError, match="mixes scalar rows with x/y rows"):
        csv_verticalize.verticalize_csv_output(source)


def test_verticalize_csv_output_can_be_cancelled(tmp_path: Path) -> None:
    source = tmp_path / "cancel.csv"
    _write_csv(
        source,
        [
            [
                "timestamp",
                "signal_id",
                "mode",
                "dt",
                "value_index",
                "value",
                "value_x",
                "value_y",
                "rtt_ms",
            ],
            ["1.0", "sig_a", "single", "", "0", "10.5", "", "", ""],
            ["2.0", "sig_a", "single", "", "1", "11.5", "", "", ""],
        ],
    )

    calls = {"count": 0}

    def cancel_requested() -> bool:
        calls["count"] += 1
        return calls["count"] >= 2

    with pytest.raises(csv_verticalize.CsvVerticalizationCancelled):
        csv_verticalize.verticalize_csv_output(source, cancel_requested=cancel_requested)


def test_build_verticalized_csv_path_avoids_overwriting_existing_output(tmp_path: Path) -> None:
    source = tmp_path / "run.csv"
    source.write_text("header\n", encoding="utf-8")
    (tmp_path / "run_vertical.csv").write_text("existing\n", encoding="utf-8")

    assert csv_verticalize.build_verticalized_csv_path(source) == tmp_path / "run_vertical_2.csv"
