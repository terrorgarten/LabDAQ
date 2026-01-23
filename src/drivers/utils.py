"""
Common utilities for device drivers.

This module provides reusable functions to reduce verbosity in driver implementations
and provide a consistent interface for driver developers.
"""
from __future__ import annotations

from typing import Dict, Any, List, Tuple

from src.core.models import ReadMode, ReadSettings


def resolve_mode(mode: ReadMode | str) -> ReadMode:
    """Convert string mode to ReadMode enum."""
    if isinstance(mode, ReadMode):
        return mode
    if "buf" in str(mode).lower().strip():
        return ReadMode.BUFFERED
    return ReadMode.SINGLE


def normalize_mode_name(
    mode_input: str,
    modes_map: Dict[str, str],
    default: str = "DCV"
) -> Tuple[str, str]:
    """
    Normalize mode name to friendly name and SCPI command.

    Args:
        mode_input: User input (friendly name like "DCV" or SCPI like "VOLT:DC")
        modes_map: Mapping from friendly names to SCPI commands
        default: Default friendly name if input is invalid

    Returns:
        Tuple of (friendly_name, scpi_command)
    """
    mode_str = str(mode_input).upper()

    if mode_str in modes_map:
        return mode_str, modes_map[mode_str]

    for friendly, scpi in modes_map.items():
        if scpi == mode_input:
            return friendly, scpi

    return default, modes_map.get(default, "VOLT:DC")


def normalize_range(
    range_input: Any,
    available_ranges: List[str],
    default: str = "AUTO"
) -> str:
    """
    Normalize range value.

    Args:
        range_input: User input for range
        available_ranges: List of valid ranges for the current mode
        default: Default range if input is invalid

    Returns:
        Normalized range string
    """
    rng = str(range_input).upper()
    if rng in available_ranges:
        return rng
    return default


def normalize_nplc(
    nplc_input: Any,
    valid_nplcs: List[float],
    default: float = 1.0
) -> float:
    """
    Normalize NPLC value to closest valid option.

    Args:
        nplc_input: User input for NPLC
        valid_nplcs: List of valid NPLC values
        default: Default NPLC if input is invalid

    Returns:
        Normalized NPLC value
    """
    try:
        nplc = float(nplc_input)
        if nplc in valid_nplcs:
            return nplc
        return min(valid_nplcs, key=lambda x: abs(x - nplc))
    except (ValueError, TypeError):
        return default


def normalize_dmm_options(
    settings: ReadSettings,
    modes_map: Dict[str, str],
    ranges_map: Dict[str, List[str]],
    nplc_options: List[float],
    autozero_options: List[str] = None
) -> Dict[str, Any]:
    """
    Normalize options for DMM-type devices.

    Args:
        settings: Raw settings from user
        modes_map: Mapping of friendly names to SCPI commands
        ranges_map: Mapping of modes to available ranges
        nplc_options: List of valid NPLC values
        autozero_options: Optional list of valid autozero values

    Returns:
        Normalized configuration dictionary
    """
    opts = dict(settings.options)

    mode_input = opts.get("mode") or opts.get("measurement_type", "DCV")
    friendly_mode, scpi_func = normalize_mode_name(mode_input, modes_map)

    available_ranges = ranges_map.get(friendly_mode, ["AUTO"])
    range_val = normalize_range(opts.get("range", "AUTO"), available_ranges)

    nplc = normalize_nplc(opts.get("nplc", 1.0), nplc_options)

    result = {
        "measurement_type": friendly_mode,
        "func": scpi_func,
        "range": range_val,
        "nplc": nplc,
    }

    if autozero_options:
        autozero = str(opts.get("autozero", "OFF")).upper()
        if autozero not in autozero_options:
            autozero = "OFF"
        result["autozero"] = autozero

    return result


def validate_single_channel(
    channel: str | None,
    valid_channels: List[str],
    device_name: str = "device"
) -> None:
    """
    Validate that channel is in the list of valid channels.

    Args:
        channel: Channel to validate
        valid_channels: List of valid channel identifiers
        device_name: Device name for error messages

    Raises:
        ValueError: If channel is invalid
    """
    if channel and channel not in valid_channels:
        raise ValueError(
            f"Invalid channel '{channel}' for {device_name}. "
            f"Valid channels: {valid_channels}"
        )

