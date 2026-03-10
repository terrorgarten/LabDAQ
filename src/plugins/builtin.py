"""Example built-in plugins demonstrating single-input and multi-input patterns."""

from __future__ import annotations

from src.plugins.cryofan_rpm import CryofanRpmPlugin
from src.plugins.multiply import MultiplyPlugin
from src.plugins.pt100 import Pt100ResistancePlugin, Pt100TempPlugin
from src.plugins.pt_100_current import Pt100CurrentPlugin
from src.plugins.resistance_temp import ResistanceTempPlugin
from src.plugins.scale import ScalePlugin
from src.plugins.scatter import VoltageCurrentScatterPlugin

# Import plugins to ensure they are registered
from src.plugins.shunt import ShuntCurrentPlugin
from src.plugins.tvo_temp import TvoTempPlugin

__all__ = [
    "ShuntCurrentPlugin",
    "VoltageCurrentScatterPlugin",
    "MultiplyPlugin",
    "ScalePlugin",
    "Pt100TempPlugin",
    "TvoTempPlugin",
    "ResistanceTempPlugin",
    "Pt100ResistancePlugin",
    "CryofanRpmPlugin",
    "Pt100CurrentPlugin",
]
