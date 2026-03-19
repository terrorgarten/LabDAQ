"""Shared signal/data contracts exchanged across drivers, plugins, UI, and services."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import numpy as np

__all__ = [
    "ReadMode",
    "ReadSettings",
    "DataSource",
    "SampleChunk",
    "SampleBatch",
    "PluginMode",
    "ReadPlanData",
]


class ReadMode(str, Enum):
    """Acquisition mode for a signal/channel."""

    SINGLE = "single"
    BUFFERED = "buffered"


class PluginMode(str, Enum):
    """Plugin execution mode."""

    SINGLE_INPUT = "single_input"
    MULTI_INPUT = "multi_input"
    DERIVED = "derived"


@dataclass(frozen=True)
class DataSource:
    """Structured provenance for a published signal."""

    kind: str = "unknown"
    source_service: str | None = None
    component_id: str | None = None
    channel: str | None = None
    output_id: str | None = None
    upstream_signal_ids: tuple[str, ...] = ()
    attributes: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def unknown(cls) -> "DataSource":
        return cls()

    @classmethod
    def device_channel(
        cls,
        *,
        device_id: str,
        channel: str | None = None,
        source_service: str = "acq",
        attributes: dict[str, Any] | None = None,
    ) -> "DataSource":
        return cls(
            kind="device_channel",
            source_service=source_service,
            component_id=str(device_id),
            channel=str(channel) if channel else None,
            attributes=dict(attributes or {}),
        )

    @classmethod
    def plugin_output(
        cls,
        *,
        plugin_id: str,
        output_id: str,
        upstream_signal_ids: tuple[str, ...] = (),
        source_service: str = "acq",
        attributes: dict[str, Any] | None = None,
    ) -> "DataSource":
        return cls(
            kind="plugin_output",
            source_service=source_service,
            component_id=str(plugin_id),
            output_id=str(output_id),
            upstream_signal_ids=tuple(str(item) for item in upstream_signal_ids),
            attributes=dict(attributes or {}),
        )

    @classmethod
    def psu_channel(
        cls,
        *,
        psu_id: str,
        channel: str | None = None,
        output_id: str | None = None,
        source_service: str = "psu",
        attributes: dict[str, Any] | None = None,
    ) -> "DataSource":
        return cls(
            kind="psu_channel",
            source_service=source_service,
            component_id=str(psu_id),
            channel=str(channel) if channel else None,
            output_id=str(output_id) if output_id else None,
            attributes=dict(attributes or {}),
        )

    @classmethod
    def from_dict(cls, raw: Any) -> "DataSource":
        if isinstance(raw, DataSource):
            return raw
        if not isinstance(raw, dict):
            return cls.unknown()
        upstream_raw = raw.get("upstream_signal_ids")
        if isinstance(upstream_raw, (list, tuple, set)):
            upstream = tuple(str(item) for item in upstream_raw if str(item))
        else:
            upstream = ()
        attrs_raw = raw.get("attributes")
        attrs = dict(attrs_raw) if isinstance(attrs_raw, dict) else {}
        return cls(
            kind=str(raw.get("kind") or "unknown"),
            source_service=str(raw["source_service"]) if raw.get("source_service") else None,
            component_id=str(raw["component_id"]) if raw.get("component_id") else None,
            channel=str(raw["channel"]) if raw.get("channel") else None,
            output_id=str(raw["output_id"]) if raw.get("output_id") else None,
            upstream_signal_ids=upstream,
            attributes=attrs,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "source_service": self.source_service,
            "component_id": self.component_id,
            "channel": self.channel,
            "output_id": self.output_id,
            "upstream_signal_ids": list(self.upstream_signal_ids),
            "attributes": dict(self.attributes),
        }


@dataclass
class ReadSettings:
    """Driver-agnostic acquisition request for a logical signal."""

    mode: ReadMode
    rate_hz: float
    batch_size: int
    options: dict[str, Any]


@dataclass
class SampleChunk:
    """Raw sample block produced by a driver/read plan."""

    signal_id: str
    t0: float
    dt: float | None
    values: np.ndarray
    mode: ReadMode
    meta: dict[str, Any]
    rtt_ms: float | None = None
    data_source: DataSource = field(default_factory=DataSource.unknown)


ReadPlanData = dict[str, Any]


@dataclass
class SampleBatch:
    """Single logical signal's data batch."""

    signal_id: str
    t0: float
    dt: float | None
    values: np.ndarray
    mode: ReadMode
    meta: dict[str, Any]
    rtt_ms: float | None = None
    kind: str = "time_series"  # "time_series", "scatter", "heatmap", etc.
    data_source: DataSource = field(default_factory=DataSource.unknown)
