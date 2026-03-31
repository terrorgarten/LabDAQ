"""Detached LabDAQ plugin SDK.

This module is designed to work in two environments:

1. Inside the deployed LabDAQ application, where it binds to the app's
   native runtime contracts and plugin registry.
2. Outside the repository/application, where it falls back to a small
   standalone implementation that plugin authors can use for local
   development and validation.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

__all__ = [
    "BaseSignalPlugin",
    "DataSource",
    "ReadMode",
    "SampleChunk",
    "clear_registered_plugins",
    "get_registered_plugin_classes",
    "get_registered_plugins",
    "register_plugin",
]


_LOCAL_PLUGIN_REGISTRY: dict[str, type[Any]] = {}


def _local_register_plugin(plugin_type: str) -> Callable[[type[Any]], type[Any]]:
    def decorator(cls: type[Any]) -> type[Any]:
        _LOCAL_PLUGIN_REGISTRY[plugin_type] = cls
        return cls

    return decorator


def _local_get_registered_plugins() -> list[str]:
    return sorted(_LOCAL_PLUGIN_REGISTRY.keys())


def _local_get_registered_plugin_classes() -> dict[str, type[Any]]:
    return dict(_LOCAL_PLUGIN_REGISTRY)


def _local_clear_registered_plugins() -> None:
    _LOCAL_PLUGIN_REGISTRY.clear()


try:
    from src.core.contracts import DataSource, ReadMode, SampleChunk
except Exception:

    class ReadMode(str, Enum):
        SINGLE = "single"
        BUFFERED = "buffered"


    @dataclass(frozen=True)
    class DataSource:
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


    @dataclass
    class SampleChunk:
        signal_id: str
        t0: float
        dt: float | None
        values: Any
        mode: ReadMode
        meta: dict[str, Any]
        rtt_ms: float | None = None
        data_source: DataSource = field(default_factory=DataSource.unknown)


try:
    from src.plugins.registry import (
        list_registered_plugins as _runtime_list_registered_plugins,
    )
    from src.plugins.registry import (
        register_plugin as _runtime_register_plugin,
    )
except Exception:
    register_plugin = _local_register_plugin
    get_registered_plugins = _local_get_registered_plugins
    get_registered_plugin_classes = _local_get_registered_plugin_classes
    clear_registered_plugins = _local_clear_registered_plugins
else:
    register_plugin = _runtime_register_plugin
    get_registered_plugins = _runtime_list_registered_plugins
    get_registered_plugin_classes = _local_get_registered_plugin_classes

    def clear_registered_plugins() -> None:
        """No-op inside LabDAQ's runtime registry."""


try:
    from src.plugins.base import BaseSignalPlugin
except Exception:

    class BaseSignalPlugin(ABC):
        """Standalone base class for LabDAQ signal plugins."""

        def __init__(self, config: dict[str, Any]) -> None:
            self.config = dict(config or {})
            self.params = self.config.get("params", {})

        @abstractmethod
        def process(self, inputs: dict[str, SampleChunk]) -> list[SampleChunk]:
            """Transform input chunk(s) and return output chunk(s)."""

        @property
        @abstractmethod
        def input_signals(self) -> list[str]:
            """Return input signal IDs this plugin consumes."""

        @property
        @abstractmethod
        def output_signals(self) -> list[str]:
            """Return output signal IDs this plugin publishes."""

        def create_output_chunk(
            self,
            values: Any,
            source_chunk: SampleChunk,
            signal_id: str | None = None,
            extra_meta: dict[str, Any] | None = None,
        ) -> SampleChunk:
            output_id = signal_id or (self.output_signals[0] if self.output_signals else "output")
            meta = {**dict(source_chunk.meta), "derived_from": source_chunk.signal_id}
            if extra_meta:
                meta.update(extra_meta)
            return SampleChunk(
                signal_id=output_id,
                t0=source_chunk.t0,
                dt=source_chunk.dt,
                values=values,
                mode=source_chunk.mode,
                meta=meta,
                rtt_ms=source_chunk.rtt_ms,
                data_source=DataSource.plugin_output(
                    plugin_id=self.config.get("id", self.__class__.__name__),
                    output_id=output_id,
                    upstream_signal_ids=(source_chunk.signal_id,),
                ),
            )

        @classmethod
        def describe(cls) -> dict[str, Any]:
            return {
                "description": cls.__doc__ or "No description available.",
                "inputs": [],
                "outputs": [],
                "params": [],
            }
