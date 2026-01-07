"""Example built-in plugins demonstrating single-input and multi-input patterns."""
from __future__ import annotations

# Import plugins to ensure they are registered
from src.plugins.shunt import ShuntCurrentPlugin
from src.plugins.scatter import VoltageCurrentScatterPlugin
from src.plugins.multiply import MultiplyPlugin
from src.plugins.scale import ScalePlugin
from src.plugins.pt100 import Pt100TempPlugin

__all__ = [
    "ShuntCurrentPlugin",
    "VoltageCurrentScatterPlugin",
    "MultiplyPlugin",
    "ScalePlugin",
    "Pt100TempPlugin",
]

