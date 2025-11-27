from __future__ import annotations

import csv
from pathlib import Path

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

