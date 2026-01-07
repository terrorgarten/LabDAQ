"""Plugin registry with decorator-based auto-registration."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, List, Type

if TYPE_CHECKING:
    from src.plugins.base import BaseSignalPlugin

logger = logging.getLogger(__name__)

# Global registry mapping plugin type names to plugin classes
_PLUGIN_REGISTRY: Dict[str, Type["BaseSignalPlugin"]] = {}


def register_plugin(plugin_type: str):
    """Decorator to auto-register a plugin class.

    Usage:
        @register_plugin("shunt_current")
        class ShuntCurrentPlugin(BaseSignalPlugin):
            ...
    """
    def decorator(cls: Type["BaseSignalPlugin"]) -> Type["BaseSignalPlugin"]:
        if plugin_type in _PLUGIN_REGISTRY:
            logger.warning(f"Plugin '{plugin_type}' already registered, overwriting")
        _PLUGIN_REGISTRY[plugin_type] = cls
        logger.debug(f"Registered plugin: {plugin_type} -> {cls.__name__}")
        return cls
    return decorator


def get_plugin_class(plugin_type: str) -> Type["BaseSignalPlugin"] | None:
    """Retrieve a plugin class by type name."""
    return _PLUGIN_REGISTRY.get(plugin_type)


def list_registered_plugins() -> List[str]:
    """Return list of all registered plugin type names."""
    return list(_PLUGIN_REGISTRY.keys())


def create_plugin_instance(
    plugin_type: str, config: Dict[str, Any]
) -> "BaseSignalPlugin":
    """Factory: instantiate a plugin from config."""
    cls = get_plugin_class(plugin_type)
    if cls is None:
        available = list_registered_plugins()
        raise ValueError(
            f"Unknown plugin type: '{plugin_type}'. Available: {available}"
        )
    return cls(config)

