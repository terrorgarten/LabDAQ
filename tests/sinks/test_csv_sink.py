from __future__ import annotations

import csv
import io
import time
from pathlib import Path
from typing import Any

import numpy as np
from src.core.bus.local_bus import LocalBus
from src.core.models import DataSource, ReadMode, SampleChunk
from src.core.sinks.csv_sink import CsvSink


def test_csv_sink_writes_batches(tmp_path: Path) -> None:
    bus = LocalBus()
    sink = CsvSink(directory=str(tmp_path), filename="test.csv", flush_every=1)
    sink.attach(bus)

    chunk = SampleChunk(
        signal_id="sig1",
        t0=0.0,
        dt=0.1,
        values=np.array([1.0, 2.0], dtype=float),
        mode=ReadMode.BUFFERED,
        meta={},
    )
    bus.publish("data.sig1", chunk)
    sink.detach()

    csv_path = tmp_path / "test.csv"
    assert csv_path.exists()
    rows = list(csv.DictReader(csv_path.open()))
    assert len(rows) == 2
    assert rows[0]["signal_id"] == "sig1"
    assert rows[1]["value"] == "2.0"


def test_csv_sink_writes_rows_with_rtt():
    writer_calls: list[dict[str, Any]] = []

    class DummyWriter:
        def __init__(self):
            self.fieldnames = []

        def writeheader(self):
            pass

        def writerow(self, row):
            writer_calls.append(row)

    sink = CsvSink("unused")
    sink._fh = io.StringIO()
    sink._csv_writer = DummyWriter()

    chunk = SampleChunk(
        signal_id="sig",
        t0=0.0,
        dt=1.0,
        values=np.array([1.0, 2.0]),
        mode=ReadMode.BUFFERED,
        meta={},
        rtt_ms=5.5,
    )

    sink._write_chunk(chunk)
    assert writer_calls
    assert writer_calls[0]["rtt_ms"] == 5.5


def test_csv_sink_writes_data_source_columns():
    writer_calls: list[dict[str, Any]] = []

    class DummyWriter:
        def writeheader(self):
            pass

        def writerow(self, row):
            writer_calls.append(row)

    sink = CsvSink("unused")
    sink._fh = io.StringIO()
    sink._csv_writer = DummyWriter()

    chunk = SampleChunk(
        signal_id="sig",
        t0=0.0,
        dt=None,
        values=np.array([1.0]),
        mode=ReadMode.SINGLE,
        meta={},
        data_source=DataSource.plugin_output(
            plugin_id="shunt_plugin",
            output_id="sig",
            upstream_signal_ids=("raw_v",),
        ),
    )

    sink._write_chunk(chunk)

    assert writer_calls[0]["source_kind"] == "plugin_output"
    assert writer_calls[0]["source_component_id"] == "shunt_plugin"
    assert writer_calls[0]["source_output_id"] == "sig"
    assert writer_calls[0]["source_upstream_signal_ids"] == "raw_v"


def test_csv_sink_periodic_flush_writes_tail_without_reaching_flush_every(tmp_path: Path) -> None:
    bus = LocalBus()
    sink = CsvSink(
        directory=str(tmp_path),
        filename="periodic.csv",
        flush_every=100,
        flush_interval_s=0.05,
        fsync_interval_s=0.0,
    )
    sink.attach(bus)

    chunk = SampleChunk(
        signal_id="sig1",
        t0=0.0,
        dt=None,
        values=np.array([1.0], dtype=float),
        mode=ReadMode.SINGLE,
        meta={},
    )
    bus.publish("data.sig1", chunk)

    csv_path = tmp_path / "periodic.csv"
    deadline = time.time() + 1.0
    while time.time() < deadline:
        if csv_path.exists():
            rows = list(csv.DictReader(csv_path.open()))
            if rows:
                break
        time.sleep(0.02)

    sink.detach()
    bus.close()

    rows = list(csv.DictReader(csv_path.open()))
    stats = sink.stats()
    assert len(rows) == 1
    assert stats.rows_written == 1
    assert stats.flush_count >= 1
    assert stats.write_errors == 0
