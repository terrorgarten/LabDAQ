from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class HealthState(str, Enum):
    HEALTHY = "healthy"
    STALLED = "stalled"
    FAILED = "failed"


@dataclass(frozen=True)
class HealthDecision:
    """Result of applying watchdog policy to latest telemetry."""

    state: HealthState
    reason: str
    restart_recommended: bool
    heartbeat_age_s: float | None
    progress_age_s: float | None


@dataclass(frozen=True)
class WatchdogThresholds:
    """Phase-0 baseline watchdog thresholds."""

    heartbeat_timeout_s: float = 10.0
    progress_timeout_s: float = 15.0

    def __post_init__(self) -> None:
        if self.heartbeat_timeout_s <= 0:
            raise ValueError("heartbeat_timeout_s must be > 0")
        if self.progress_timeout_s <= 0:
            raise ValueError("progress_timeout_s must be > 0")
        if self.progress_timeout_s < self.heartbeat_timeout_s:
            raise ValueError("progress_timeout_s must be >= heartbeat_timeout_s")


def evaluate_health(
    now_s: float,
    *,
    last_heartbeat_s: float | None,
    last_progress_s: float | None,
    hard_failure: bool,
    thresholds: WatchdogThresholds,
) -> HealthDecision:
    """Evaluate health according to Phase-0 transition rules.

    Rules:
    1. `hard_failure=True` => FAILED, restart recommended.
    2. Missing heartbeat => FAILED, restart recommended.
    3. `heartbeat_age > heartbeat_timeout_s` => FAILED, restart recommended.
    4. Missing progress while heartbeat is fresh => STALLED, no immediate restart.
    5. `progress_age > progress_timeout_s` => STALLED, restart recommended.
    6. Otherwise => HEALTHY.
    """

    heartbeat_age = None if last_heartbeat_s is None else max(0.0, now_s - last_heartbeat_s)
    progress_age = None if last_progress_s is None else max(0.0, now_s - last_progress_s)

    if hard_failure:
        return HealthDecision(
            state=HealthState.FAILED,
            reason="hard_failure_flag",
            restart_recommended=True,
            heartbeat_age_s=heartbeat_age,
            progress_age_s=progress_age,
        )

    if last_heartbeat_s is None:
        return HealthDecision(
            state=HealthState.FAILED,
            reason="missing_heartbeat",
            restart_recommended=True,
            heartbeat_age_s=None,
            progress_age_s=progress_age,
        )

    if heartbeat_age is not None and heartbeat_age > thresholds.heartbeat_timeout_s:
        return HealthDecision(
            state=HealthState.FAILED,
            reason="heartbeat_timeout",
            restart_recommended=True,
            heartbeat_age_s=heartbeat_age,
            progress_age_s=progress_age,
        )

    if last_progress_s is None:
        return HealthDecision(
            state=HealthState.STALLED,
            reason="missing_progress",
            restart_recommended=False,
            heartbeat_age_s=heartbeat_age,
            progress_age_s=None,
        )

    if progress_age is not None and progress_age > thresholds.progress_timeout_s:
        return HealthDecision(
            state=HealthState.STALLED,
            reason="progress_timeout",
            restart_recommended=True,
            heartbeat_age_s=heartbeat_age,
            progress_age_s=progress_age,
        )

    return HealthDecision(
        state=HealthState.HEALTHY,
        reason="ok",
        restart_recommended=False,
        heartbeat_age_s=heartbeat_age,
        progress_age_s=progress_age,
    )
