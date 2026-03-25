"""Runtime plugin registry and filesystem loader for Python plugin files."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import importlib
import importlib.util
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:
    from src.plugins.base import BaseSignalPlugin

logger = logging.getLogger(__name__)

_PLUGIN_REGISTRY: dict[str, type["BaseSignalPlugin"]] = {}
_LOADED_PLUGIN_FILES: set[str] = set()
_PLUGIN_FILE_TYPES: dict[str, tuple[str, ...]] = {}


@dataclass(frozen=True)
class PluginSourceInfo:
    path: Path
    is_default: bool
    exists: bool
    is_file: bool
    plugin_files: tuple[Path, ...]
    plugin_types: tuple[str, ...]


def _runtime_base_dir() -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _default_plugin_dir() -> Path:
    return _runtime_base_dir() / "plugins"


def get_default_plugin_dir() -> Path:
    """Return the native runtime plugin library path."""
    return _default_plugin_dir()


def _ensure_runtime_sdk_paths() -> None:
    base_dir = str(_runtime_base_dir())
    if base_dir not in sys.path:
        sys.path.insert(0, base_dir)
    sdk_dir = str((_runtime_base_dir() / "plugin_sdk").resolve(strict=False))
    if sdk_dir not in sys.path:
        sys.path.insert(0, sdk_dir)


def register_plugin(plugin_type: str):
    """Decorator that registers a plugin class under a public type name."""

    def decorator(cls: type["BaseSignalPlugin"]) -> type["BaseSignalPlugin"]:
        if plugin_type in _PLUGIN_REGISTRY:
            logger.warning("Plugin '%s' already registered, overwriting", plugin_type)
        _PLUGIN_REGISTRY[plugin_type] = cls
        logger.debug("Registered plugin: %s -> %s", plugin_type, cls.__name__)
        return cls

    return decorator


def list_registered_plugins(search_paths: Iterable[str] | None = None) -> list[str]:
    _ensure_plugins_loaded(search_paths)
    return sorted(_PLUGIN_REGISTRY.keys())


def describe_plugin_sources(search_paths: Iterable[str] | None = None) -> list[PluginSourceInfo]:
    _ensure_plugins_loaded(search_paths)
    sources: list[PluginSourceInfo] = []
    default_dir = _default_plugin_dir()
    default_key = str(default_dir.resolve(strict=False)).casefold()
    for source_path in _resolve_plugin_search_paths(search_paths):
        exists = source_path.exists()
        is_file = exists and source_path.is_file()
        plugin_files = (
            (source_path,)
            if is_file
            else tuple(_iter_plugin_files(source_path)) if exists else tuple()
        )
        plugin_types = sorted(
            {
                plugin_type
                for plugin_file in plugin_files
                for plugin_type in _PLUGIN_FILE_TYPES.get(
                    str(plugin_file.resolve(strict=False)).casefold(),
                    tuple(),
                )
            }
        )
        sources.append(
            PluginSourceInfo(
                path=source_path,
                is_default=str(source_path.resolve(strict=False)).casefold() == default_key,
                exists=exists,
                is_file=is_file,
                plugin_files=plugin_files,
                plugin_types=tuple(plugin_types),
            )
        )
    return sources


def get_plugin_class(
    plugin_type: str,
    search_paths: Iterable[str] | None = None,
) -> type["BaseSignalPlugin"] | None:
    _ensure_plugins_loaded(search_paths)
    return _PLUGIN_REGISTRY.get(plugin_type)


def create_plugin_instance(
    plugin_type: str,
    config: dict[str, Any],
    search_paths: Iterable[str] | None = None,
) -> "BaseSignalPlugin":
    _ensure_plugins_loaded(search_paths)
    cls = _PLUGIN_REGISTRY.get(plugin_type)
    if cls is None:
        available = list_registered_plugins(search_paths)
        raise ValueError(f"Unknown plugin type: '{plugin_type}'. Available: {available}")
    return cls(config)


def _ensure_plugins_loaded(search_paths: Iterable[str] | None = None) -> None:
    _ensure_runtime_sdk_paths()
    for search_path in _resolve_plugin_search_paths(search_paths):
        if not search_path.exists():
            if search_path != _default_plugin_dir():
                logger.warning("Plugin search path does not exist: %s", search_path)
            continue
        if search_path.is_file():
            _load_plugin_file(search_path)
            continue
        for plugin_file in _iter_plugin_files(search_path):
            _load_plugin_file(plugin_file)


def _resolve_plugin_search_paths(search_paths: Iterable[str] | None = None) -> list[Path]:
    default_plugin_dir = _default_plugin_dir()
    resolved_paths: list[Path] = [default_plugin_dir]
    seen = {str(default_plugin_dir.resolve(strict=False)).casefold()}
    for raw in search_paths or []:
        text = str(raw).strip()
        if not text:
            continue
        path = Path(text).expanduser()
        key = str(path.resolve(strict=False)).casefold()
        if key in seen:
            continue
        seen.add(key)
        resolved_paths.append(path)
    return resolved_paths


def _iter_plugin_files(search_path: Path) -> list[Path]:
    candidates: list[Path] = []
    for item in sorted(search_path.iterdir()):
        if not item.is_file() or item.suffix.lower() != ".py":
            continue
        if item.name == "__init__.py":
            continue
        candidates.append(item)
    return candidates


def _load_plugin_file(plugin_file: Path) -> None:
    resolved_key = str(plugin_file.resolve(strict=False)).casefold()
    if resolved_key in _LOADED_PLUGIN_FILES:
        return

    try:
        before_registry = dict(_PLUGIN_REGISTRY)
        _load_external_plugin_module(plugin_file)
        _LOADED_PLUGIN_FILES.add(resolved_key)
        changed_types = sorted(
            plugin_type
            for plugin_type, plugin_class in _PLUGIN_REGISTRY.items()
            if before_registry.get(plugin_type) is not plugin_class
        )
        _PLUGIN_FILE_TYPES[resolved_key] = tuple(changed_types)
    except Exception as exc:
        logger.warning("Failed loading plugin file %s: %s", plugin_file, exc, exc_info=True)


def _load_external_plugin_module(plugin_file: Path) -> None:
    path_text = str(plugin_file.resolve(strict=False))
    module_hash = hashlib.sha1(path_text.encode("utf-8")).hexdigest()
    module_name = f"_labdaq_external_plugin_{plugin_file.stem}_{module_hash}"
    if module_name in sys.modules:
        return

    if str(plugin_file.parent) not in sys.path:
        sys.path.insert(0, str(plugin_file.parent))

    spec = importlib.util.spec_from_file_location(module_name, plugin_file)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create import spec for {plugin_file}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
