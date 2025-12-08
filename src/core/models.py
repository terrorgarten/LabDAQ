from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

import numpy as np

__all__ = [
    "ReadMode",
    "ReadSettings",
    "SampleChunk",
    "SampleBatch",
    "PluginMode",
]


class ReadMode(str, Enum):
    """Acquisition mode for a signal/channel."""
    SINGLE = "single"
    BUFFERED = "buffered"


class PluginMode(str, Enum):
    """Plugin execution mode."""
    SINGLE_INPUT = "single_input"      # One signal in, one or more signals out
    MULTI_INPUT = "multi_input"        # Multiple signals in, one or more out
    DERIVED = "derived"                 # Compute derived/scatter signals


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
