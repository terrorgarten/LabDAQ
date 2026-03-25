"""Public plugin API facade for external LabDAQ plugins."""

from src.plugins.api import BaseSignalPlugin, SampleChunk, register_plugin

__all__ = ["BaseSignalPlugin", "SampleChunk", "register_plugin"]
