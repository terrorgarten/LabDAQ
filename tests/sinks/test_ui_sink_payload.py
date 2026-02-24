from __future__ import annotations

import numpy as np

from src.core.sinks.ui.sink import _build_ui_payload
from src.core.sinks.ui.aggregator import SeriesSnapshot


def _snapshot(signal_id: str, values: list[float], version: int) -> SeriesSnapshot:
    timestamps = np.arange(len(values), dtype=float)
    return SeriesSnapshot(
        signal_id=signal_id,
        timestamps=timestamps,
        values=np.asarray(values, dtype=float),
        version=version,
    )


def test_build_ui_payload_no_changes_returns_none() -> None:
    snapshot = {
        "sig": _snapshot("sig", [1.0, 2.0], version=1),
    }
    last_versions = {"sig": 1}
    payload, full_counter, update_type, latest_ts, size_est = _build_ui_payload(
        snapshot, last_versions, None, full_every=3, full_counter=0
    )

    assert payload is None
    assert update_type is None
    assert full_counter == 0
    assert latest_ts == 0.0
    assert size_est == 0


def test_build_ui_payload_first_update_is_full() -> None:
    snapshot = {
        "a": _snapshot("a", [1.0, 2.0], version=1),
        "b": _snapshot("b", [3.0], version=1),
    }
    last_versions = {}
    payload, full_counter, update_type, _, _ = _build_ui_payload(
        snapshot, last_versions, None, full_every=3, full_counter=0
    )

    assert payload is not None
    assert update_type == "full"
    assert full_counter == 0
    assert set(payload.keys()) == {"_update_type", "a", "b"}


def test_build_ui_payload_incremental_only_changes() -> None:
    snapshot = {
        "a": _snapshot("a", [1.0, 2.0], version=1),
        "b": _snapshot("b", [3.0], version=2),
    }
    last_versions = {"a": 1, "b": 1}
    payload, full_counter, update_type, _, _ = _build_ui_payload(
        snapshot, last_versions, None, full_every=5, full_counter=0
    )

    assert payload is not None
    assert update_type == "incremental"
    assert full_counter == 1
    assert set(payload.keys()) == {"_update_type", "b"}


def test_build_ui_payload_forces_full_after_threshold() -> None:
    snapshot = {
        "a": _snapshot("a", [1.0], version=2),
        "b": _snapshot("b", [2.0], version=2),
    }
    last_versions = {"a": 1, "b": 1}
    payload, full_counter, update_type, _, _ = _build_ui_payload(
        snapshot, last_versions, None, full_every=2, full_counter=2
    )

    assert payload is not None
    assert update_type == "full"
    assert full_counter == 0
    assert set(payload.keys()) == {"_update_type", "a", "b"}


def test_build_ui_payload_updates_last_versions() -> None:
    snapshot = {
        "a": _snapshot("a", [1.0], version=2),
        "b": _snapshot("b", [2.0], version=3),
    }
    last_versions = {"a": 1, "b": 1}
    payload, _, _, _, _ = _build_ui_payload(
        snapshot, last_versions, None, full_every=3, full_counter=0
    )

    assert payload is not None
    assert last_versions == {"a": 2, "b": 3}


def test_build_ui_payload_keeps_numpy_arrays() -> None:
    snapshot = {
        "a": _snapshot("a", [1.0, 2.0, 3.0], version=1),
    }
    payload, _, update_type, _, _ = _build_ui_payload(
        snapshot, last_versions={}, last_sent_timestamps=None, full_every=3, full_counter=0
    )

    assert payload is not None
    assert update_type == "full"
    assert isinstance(payload["a"]["timestamps"], np.ndarray)
    assert isinstance(payload["a"]["values"], np.ndarray)


def test_build_ui_payload_incremental_sends_only_new_tail() -> None:
    snapshot = {
        "a": SeriesSnapshot(
            signal_id="a",
            timestamps=np.array([10.0, 11.0, 12.0], dtype=float),
            values=np.array([1.0, 2.0, 3.0], dtype=float),
            version=2,
        )
    }
    last_versions = {"a": 1}
    last_sent_timestamps = {"a": 11.0}

    payload, _, update_type, _, _ = _build_ui_payload(
        snapshot, last_versions, last_sent_timestamps, full_every=99, full_counter=1
    )

    assert payload is not None
    assert update_type == "incremental"
    assert payload["a"]["append"] is True
    assert payload["a"]["timestamps"].tolist() == [12.0]
    assert payload["a"]["values"].tolist() == [3.0]

