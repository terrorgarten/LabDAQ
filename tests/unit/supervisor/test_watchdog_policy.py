from __future__ import annotations

import pytest
from src.core.services.supervisor.watchdog_policy import (
    HealthState,
    WatchdogThresholds,
    evaluate_health,
)


def test_thresholds_validate_positive_values() -> None:
    with pytest.raises(ValueError):
        WatchdogThresholds(heartbeat_timeout_s=0.0, progress_timeout_s=1.0)

    with pytest.raises(ValueError):
        WatchdogThresholds(heartbeat_timeout_s=2.0, progress_timeout_s=1.0)


def test_hard_failure_is_failed_and_restart_recommended() -> None:
    decision = evaluate_health(
        100.0,
        last_heartbeat_s=99.0,
        last_progress_s=99.0,
        hard_failure=True,
        thresholds=WatchdogThresholds(heartbeat_timeout_s=10.0, progress_timeout_s=15.0),
    )

    assert decision.state == HealthState.FAILED
    assert decision.restart_recommended
    assert decision.reason == "hard_failure_flag"


def test_missing_heartbeat_is_failed() -> None:
    decision = evaluate_health(
        100.0,
        last_heartbeat_s=None,
        last_progress_s=99.0,
        hard_failure=False,
        thresholds=WatchdogThresholds(),
    )

    assert decision.state == HealthState.FAILED
    assert decision.restart_recommended
    assert decision.reason == "missing_heartbeat"


def test_progress_timeout_is_stalled_and_restart_recommended() -> None:
    decision = evaluate_health(
        120.0,
        last_heartbeat_s=119.0,
        last_progress_s=100.0,
        hard_failure=False,
        thresholds=WatchdogThresholds(heartbeat_timeout_s=10.0, progress_timeout_s=15.0),
    )

    assert decision.state == HealthState.STALLED
    assert decision.restart_recommended
    assert decision.reason == "progress_timeout"


def test_healthy_when_heartbeat_and_progress_are_fresh() -> None:
    decision = evaluate_health(
        100.0,
        last_heartbeat_s=99.0,
        last_progress_s=98.0,
        hard_failure=False,
        thresholds=WatchdogThresholds(heartbeat_timeout_s=10.0, progress_timeout_s=15.0),
    )

    assert decision.state == HealthState.HEALTHY
    assert not decision.restart_recommended
    assert decision.reason == "ok"
