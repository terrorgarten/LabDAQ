"""Acquisition-local runtime building blocks owned by the acquisition service."""

from src.core.services.acquisition.runtime.discovery import build_channel_settings, discover_devices
from src.core.services.acquisition.runtime.orchestrator import AcquisitionOrchestrator
from src.core.services.acquisition.runtime.scanner import DeviceScanner
from src.core.services.acquisition.runtime.startup_preflight import (
    StartupPreflightIssue,
    StartupPreflightResult,
    run_startup_preflight,
)

__all__ = [
    "AcquisitionOrchestrator",
    "DeviceScanner",
    "StartupPreflightIssue",
    "StartupPreflightResult",
    "build_channel_settings",
    "discover_devices",
    "run_startup_preflight",
]
