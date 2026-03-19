from __future__ import annotations

import csv
from pathlib import Path

import numpy as np

from src.core.models import DataSource, ReadMode, SampleBatch
from src.core.services.recorder.service import RecorderCsvWriter


def test_recorder_csv_writer_writes_source_columns(tmp_path: Path) -> None:
    writer = RecorderCsvWriter(directory=str(tmp_path), filename="records.csv", flush_every=1)
    output_path = writer.open()

    writer.append(
        SampleBatch(
            signal_id="sig.current",
            t0=10.0,
            dt=0.5,
            values=np.asarray([1.5, 1.7], dtype=float),
            mode=ReadMode.BUFFERED,
            meta={"unit": "A"},
            data_source=DataSource.plugin_output(
                plugin_id="pid_loop",
                output_id="sig.current",
                upstream_signal_ids=("daq.shunt_current",),
            ),
        )
    )
    writer.close()

    rows = list(csv.DictReader(output_path.open("r", encoding="utf-8")))
    assert len(rows) == 2
    assert rows[0]["signal_id"] == "sig.current"
    assert rows[0]["source_kind"] == "plugin_output"
    assert rows[0]["source_service"] == "acq"
    assert rows[0]["source_component_id"] == "pid_loop"
    assert rows[0]["source_output_id"] == "sig.current"
    assert rows[0]["source_upstream_signal_ids"] == "daq.shunt_current"


def test_recorder_csv_writer_reports_output_path_and_stats(tmp_path: Path) -> None:
    writer = RecorderCsvWriter(directory=str(tmp_path), filename="records.csv", flush_every=2)
    output_path = writer.open()

    writer.append(
        SampleBatch(
            signal_id="sig.voltage",
            t0=1.0,
            dt=None,
            values=np.asarray([5.0], dtype=float),
            mode=ReadMode.SINGLE,
            meta={},
            data_source=DataSource.device_channel(device_id="psu1", channel="vout"),
        )
    )
    writer.flush(force=True)

    stats = writer.stats()
    writer.close()

    assert stats.output_path == str(output_path)
    assert stats.envelopes_received == 1
    assert stats.rows_written == 1
    assert stats.flush_count >= 1
