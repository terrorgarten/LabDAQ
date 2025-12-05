from __future__ import annotations

import csv
from pathlib import Path
import io
from typing import Any

import numpy as np

from src.core.bus.local_bus import LocalBus
from src.core.models import ReadMode, SampleChunk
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


def test_csv_sink_writes_rows_with_rtt(tmp_path, monkeypatch):
    writer_calls: list[dict[str, Any]] = []

    class DummyWriter:
        def __init__(self):
            self.fieldnames = []

        def writeheader(self):
            pass

        def writerow(self, row):
            writer_calls.append(row)

    sink = CsvSink(str(tmp_path))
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
