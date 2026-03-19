from __future__ import annotations

import json
from typing import Any

from .messages import StreamDataEnvelope


def serialize_stream_envelope(envelope: StreamDataEnvelope) -> list[bytes]:
    topic = str(envelope.topic).encode("utf-8")
    payload = json.dumps(
        envelope.to_wire_payload(),
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return [topic, payload]


def deserialize_stream_message(frames: list[bytes] | tuple[bytes, ...]) -> StreamDataEnvelope:
    if len(frames) != 2:
        raise ValueError(f"Expected 2 ZMQ frames, got {len(frames)}")
    _topic_raw, payload_raw = frames
    raw = json.loads(payload_raw.decode("utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("ZMQ stream payload must decode to an object")
    return StreamDataEnvelope.from_payload(raw)
