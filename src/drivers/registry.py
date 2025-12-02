from typing import List, Type, Optional

from src.drivers.base import BaseReadDevice, InstrumentSession

_DRIVER_REGISTRY: List[Type[BaseReadDevice]] = []


def register_driver(cls: Type[BaseReadDevice]) -> Type[BaseReadDevice]:
    """Decorator to register a driver class in the global registry."""
    if cls not in _DRIVER_REGISTRY:
        _DRIVER_REGISTRY.append(cls)
    return cls


def iter_registered_drivers() -> List[Type[BaseReadDevice]]:
    """Return a copy of the list of registered driver classes."""
    return list(_DRIVER_REGISTRY)


def discover_driver_cls(
        session: InstrumentSession,
        driver_hint: Optional[str] = None,
) -> Optional[Type[BaseReadDevice]]:
    """
    Discover a driver class for a given session.

    - If driver_hint is provided, prefer drivers whose class name or module
      contains the hint (case-insensitive).
    - Otherwise, try all registered drivers in registration order.
    - Each driver's detect(session) is called; the first that returns True is used.
    """
    _ensure_default_drivers()
    candidates = iter_registered_drivers()
    if driver_hint:
        hint = driver_hint.lower()
        preferred = [
            d for d in candidates
            if hint in d.__name__.lower() or hint in d.__module__.lower()
        ]
        others = [d for d in candidates if d not in preferred]
        ordered = preferred + others
    else:
        ordered = candidates

    for driver_cls in ordered:
        try:
            if driver_cls.detect(session):
                return driver_cls
        except Exception:
            # Robust: ignore drivers that blow up during detect
            continue
    return None


def create_driver_for_session(
        device_id: str,
        session: InstrumentSession,
        driver_hint: Optional[str] = None,
) -> Optional[BaseReadDevice]:
    """
    Convenience: discover a driver class for this session and instantiate it.

    Returns None if no driver matches.
    """
    driver_cls = discover_driver_cls(session, driver_hint=driver_hint)
    if driver_cls is None:
        return None
    return driver_cls(device_id, session)


def _ensure_default_drivers() -> None:
    """Import default drivers once to populate registry."""
    modules = {cls.__module__ for cls in _DRIVER_REGISTRY}
    if "src.drivers.daq6510" not in modules:
        from . import daq6510  # noqa: F401
    if "src.drivers.dmm6500" not in modules:
        from . import dmm6500  # noqa: F401
    if "src.drivers.dmm7510" not in modules:
        from . import dmm7510  # noqa: F401
