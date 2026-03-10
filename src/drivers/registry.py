import logging
from typing import Callable, Dict, List, Optional, Type, Union

from src.drivers.base import BaseReadDevice, InstrumentSession

_DRIVER_REGISTRY: List[Type[BaseReadDevice]] = []
_DRIVER_HINT_MAP: Dict[str, Type[BaseReadDevice]] = {}

logger = logging.getLogger(__name__)


def register_driver(
    hint: Optional[Union[str, Type[BaseReadDevice]]] = None,
) -> Union[Type[BaseReadDevice], Callable[[Type[BaseReadDevice]], Type[BaseReadDevice]]]:
    """Decorator to register a driver class in the global registry.

    Args:
        hint: Optional string identifier for driver_hint matching in config.
              If provided, this exact string can be used as driver_hint.

    Example:
        @register_driver("dmm6500")
        class Dmm6500Driver(BaseReadDevice):
            ...

        Or without hint:
        @register_driver
        class MyDriver(BaseReadDevice):
            ...
    """

    def decorator(cls: Type[BaseReadDevice]) -> Type[BaseReadDevice]:
        if cls not in _DRIVER_REGISTRY:
            _DRIVER_REGISTRY.append(cls)
        if isinstance(hint, str):
            _DRIVER_HINT_MAP[hint.lower()] = cls
        return cls

    # Called as @register_driver without parentheses
    if isinstance(hint, type) and issubclass(hint, BaseReadDevice):
        cls = hint
        if cls not in _DRIVER_REGISTRY:
            _DRIVER_REGISTRY.append(cls)
        return cls

    # Called as @register_driver() or @register_driver("hint")
    return decorator


def iter_registered_drivers() -> List[Type[BaseReadDevice]]:
    """Return a copy of the list of registered driver classes."""
    return list(_DRIVER_REGISTRY)


def list_registered_drivers() -> List[str]:
    """Return a list of registered driver names (hints)."""
    _ensure_default_drivers()
    return list(_DRIVER_HINT_MAP.keys())


def get_driver_class(name: str) -> Optional[Type[BaseReadDevice]]:
    """Get driver class by name (hint)."""
    _ensure_default_drivers()
    return _DRIVER_HINT_MAP.get(name.lower())


def get_driver_name(cls: Type[BaseReadDevice]) -> Optional[str]:
    """Get the registered name (hint) for a driver class."""
    for name, driver_cls in _DRIVER_HINT_MAP.items():
        if driver_cls == cls:
            return name
    return None


def discover_driver_cls(
    session: InstrumentSession,
    driver_hint: Optional[str] = None,
) -> Optional[Type[BaseReadDevice]]:
    """
    Discover a driver class for a given session.

    - If driver_hint is provided and matches a registered hint exactly, use that driver.
    - Otherwise, prefer drivers whose class name or module contains the hint (case-insensitive).
    - Finally, try all registered drivers in registration order.
    - Each driver's detect(session) is called; the first that returns True is used.
    """
    _ensure_default_drivers()

    # Check for exact hint match first
    if driver_hint:
        exact_match = _DRIVER_HINT_MAP.get(driver_hint.lower())
        if exact_match:
            try:
                if exact_match.detect(session):
                    return exact_match
            except Exception as exc:
                logger.debug(
                    "Driver detect failed for hinted driver %s: %s", exact_match.__name__, exc
                )

    candidates = iter_registered_drivers()
    if driver_hint:
        hint = driver_hint.lower()
        preferred = [
            d for d in candidates if hint in d.__name__.lower() or hint in d.__module__.lower()
        ]
        others = [d for d in candidates if d not in preferred]
        ordered = preferred + others
    else:
        ordered = candidates

    for driver_cls in ordered:
        try:
            if driver_cls.detect(session):
                return driver_cls
        except Exception as exc:
            # Robust: ignore drivers that blow up during detect, but make it diagnosable.
            logger.debug("Driver detect raised for %s: %s", driver_cls.__name__, exc)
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
    if "src.drivers.mock_dmm6500" not in modules:
        from . import mock_dmm6500  # noqa: F401
    if "src.drivers.daq6510" not in modules:
        from . import daq6510  # noqa: F401
    if "src.drivers.dmm6500" not in modules:
        from . import dmm6500  # noqa: F401
    if "src.drivers.dmm7510" not in modules:
        from . import dmm7510  # noqa: F401
    if "src.drivers.lakeshore218" not in modules:
        from . import lakeshore218  # noqa: F401
    if "src.drivers.lakeshore224" not in modules:
        from . import lakeshore224  # noqa: F401
    if "src.drivers.demo_complex" not in modules:
        from . import demo_complex  # noqa: F401
    if "src.drivers.keysight34970a" not in modules:
        from . import keysight34970a  # noqa: F401
    if "src.drivers.hp34401a" not in modules:
        from . import hp34401a  # noqa: F401
