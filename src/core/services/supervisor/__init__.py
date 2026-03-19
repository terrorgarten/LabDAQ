"""Supervisor service package and supervisor-owned policy helpers."""

from src.core.services.supervisor.notifications import (
    EVENT_ACQUISITION_ERROR,
    EVENT_ACQUISITION_HALTED,
    EVENT_DEVICE_STOPPED_RESPONDING,
    EVENT_DEVICE_UNABLE_TO_RESTART,
    NotificationManager,
    build_notification_manager,
)
from src.core.services.supervisor.watchdog_policy import (
    HealthDecision,
    HealthState,
    WatchdogThresholds,
    evaluate_health,
)

__all__ = [
    "EVENT_ACQUISITION_ERROR",
    "EVENT_ACQUISITION_HALTED",
    "EVENT_DEVICE_STOPPED_RESPONDING",
    "EVENT_DEVICE_UNABLE_TO_RESTART",
    "HealthDecision",
    "HealthState",
    "NotificationManager",
    "WatchdogThresholds",
    "build_notification_manager",
    "evaluate_health",
]
