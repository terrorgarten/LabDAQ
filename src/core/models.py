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
]


class ReadMode(str, Enum):
    """Acquisition mode for a signal/channel."""
    SINGLE = "single"
    BUFFERED = "buffered"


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


ReadPlanData = dict[str, Any]


@dataclass
class SampleBatch:
    """Single logical signal's data batch."""
    signal_id: str        # logical id, filled by acquisition engine
    t0: float             # seconds since run start or epoch
    dt: float | None      # seconds between samples; None for irregular
    values: np.ndarray    # 1D array of shape (N,)
    meta: dict[str, Any]  # driver or plugin-specific metadata
