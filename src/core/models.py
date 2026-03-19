"""Compatibility facade for legacy imports of shared signal/data contracts.

New code should import these contracts from ``src.core.contracts``.
"""

from src.core.contracts import (
    DataSource,
    PluginMode,
    ReadMode,
    ReadPlanData,
    ReadSettings,
    SampleBatch,
    SampleChunk,
)

__all__ = [
    "ReadMode",
    "ReadSettings",
    "DataSource",
    "SampleChunk",
    "SampleBatch",
    "PluginMode",
    "ReadPlanData",
]
