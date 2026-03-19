from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from src.core.contracts import DataSource, ReadMode, SampleBatch

STREAM_DATA_SCHEMA_VERSION = 1
DATA_TOPIC_PREFIX = "data."


def build_data_topic(signal_id: str, *, topic_prefix: str = DATA_TOPIC_PREFIX) -> str:
    prefix = str(topic_prefix).strip() or DATA_TOPIC_PREFIX
    return f"{prefix}{signal_id}"


@dataclass(frozen=True)
class StreamDataEnvelope:
    """Versioned process-boundary payload for a single signal batch."""

    signal_id: str
    topic: str
    t0: float
    dt: float | None
    values: np.ndarray
    mode: ReadMode
    kind: str
    meta: dict[str, Any]
    rtt_ms: float | None = None
    data_source: DataSource = field(default_factory=DataSource.unknown)
    seq: int | None = None
    schema_version: int = STREAM_DATA_SCHEMA_VERSION

    @classmethod
    def from_sample_batch(
        cls,
        batch: SampleBatch,
        *,
        topic: str | None = None,
    ) -> "StreamDataEnvelope":
        return cls(
            signal_id=batch.signal_id,
            topic=topic or build_data_topic(batch.signal_id),
            t0=float(batch.t0),
            dt=float(batch.dt) if batch.dt is not None else None,
            values=np.asarray(batch.values),
            mode=batch.mode,
            kind=str(batch.kind),
            meta=dict(batch.meta),
            rtt_ms=float(batch.rtt_ms) if batch.rtt_ms is not None else None,
            data_source=batch.data_source,
        )

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "StreamDataEnvelope":
        mode_raw = payload.get("mode", ReadMode.SINGLE.value)
        try:
            mode = ReadMode(mode_raw)
        except Exception:
            mode = ReadMode.SINGLE
        meta_raw = payload.get("meta")
        return cls(
            signal_id=str(payload.get("signal_id") or ""),
            topic=str(
                payload.get("topic")
                or build_data_topic(str(payload.get("signal_id") or ""))
            ),
            t0=float(payload.get("t0", 0.0)),
            dt=float(payload["dt"]) if payload.get("dt") is not None else None,
            values=np.asarray(payload.get("values", []), dtype=float),
            mode=mode,
            kind=str(payload.get("kind", "time_series")),
            meta=dict(meta_raw) if isinstance(meta_raw, dict) else {},
            rtt_ms=float(payload["rtt_ms"]) if payload.get("rtt_ms") is not None else None,
            data_source=DataSource.from_dict(payload.get("data_source")),
            seq=int(payload["seq"]) if payload.get("seq") is not None else None,
            schema_version=int(payload.get("schema_version", STREAM_DATA_SCHEMA_VERSION)),
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": int(self.schema_version),
            "signal_id": self.signal_id,
            "topic": self.topic,
            "t0": float(self.t0),
            "dt": float(self.dt) if self.dt is not None else None,
            "mode": self.mode.value,
            "kind": self.kind,
            "meta": dict(self.meta),
            "rtt_ms": float(self.rtt_ms) if self.rtt_ms is not None else None,
            "values": self.values,
            "data_source": self.data_source.as_dict(),
            "seq": int(self.seq) if self.seq is not None else None,
        }

    def to_sample_batch(self) -> SampleBatch:
        return SampleBatch(
            signal_id=self.signal_id,
            t0=self.t0,
            dt=self.dt,
            values=np.asarray(self.values),
            mode=self.mode,
            meta=dict(self.meta),
            rtt_ms=self.rtt_ms,
            kind=self.kind,
            data_source=self.data_source,
        )

    def to_wire_payload(self) -> dict[str, Any]:
        payload = self.to_payload()
        payload["values"] = _json_safe(payload["values"])
        payload["meta"] = _json_safe(payload["meta"])
        return payload


def _json_safe(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value
