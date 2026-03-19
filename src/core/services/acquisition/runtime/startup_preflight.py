from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import pyvisa

from src.core.services.acquisition.runtime.discovery import (
    DeviceDiscoveryError,
    build_channel_settings,
    discover_devices,
)
from src.core.config.loader import load_system_config
from src.core.config.models import SystemConfig
from src.drivers.base import BaseReadDevice
from src.drivers.session.factory import device_uses_visa

logger = logging.getLogger(__name__)


_SLOW_PASSIVE_PROBE_MODEL_TOKENS: tuple[str, ...] = (
    "34970",
    "34972",
)


@dataclass(frozen=True)
class StartupPreflightIssue:
    stage: str
    code: str
    message: str
    device_id: str | None = None
    channel: str | None = None
    signal_ids: tuple[str, ...] = ()
    details: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "code": self.code,
            "message": self.message,
            "device_id": self.device_id,
            "channel": self.channel,
            "signal_ids": list(self.signal_ids),
            "details": self.details,
        }


@dataclass(frozen=True)
class StartupPreflightResult:
    passed: bool
    summary: str
    issues: tuple[StartupPreflightIssue, ...] = ()

    @classmethod
    def pass_result(cls) -> "StartupPreflightResult":
        return cls(
            passed=True,
            summary="Startup preflight passed.",
            issues=(),
        )

    @classmethod
    def fail_result(
        cls,
        issues: Iterable[StartupPreflightIssue],
    ) -> "StartupPreflightResult":
        issue_list = tuple(issues)
        issue_count = len(issue_list)
        return cls(
            passed=False,
            summary=f"Startup preflight found {issue_count} blocking issue(s).",
            issues=issue_list,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "summary": self.summary,
            "issues": [issue.as_dict() for issue in self.issues],
        }


def run_startup_preflight(config_path: str | Path) -> StartupPreflightResult:
    path = Path(config_path)
    try:
        config = load_system_config(path)
    except Exception as exc:
        return StartupPreflightResult.fail_result(
            [
                StartupPreflightIssue(
                    stage="config_load",
                    code="config_load_failed",
                    message="Failed to load or validate the run configuration.",
                    details=str(exc),
                )
            ]
        )

    channel_settings_result = _build_channel_settings_or_error(config)
    if isinstance(channel_settings_result, StartupPreflightResult):
        return channel_settings_result
    channel_settings = channel_settings_result

    signal_lookup = _build_signal_lookup(config)
    device_signal_lookup = _build_device_signal_lookup(config)
    issues: list[StartupPreflightIssue] = []
    resource_manager: pyvisa.ResourceManager | None = None
    devices: dict[str, BaseReadDevice] = {}

    requires_visa = any(
        device_uses_visa(
            resource_name=device.resource,
            backend=device.session_backend,
            driver_hint=device.driver_hint,
        )
        for device in config.devices
    )

    if requires_visa:
        try:
            resource_manager = pyvisa.ResourceManager()
        except Exception as exc:
            return StartupPreflightResult.fail_result(
                [
                    StartupPreflightIssue(
                        stage="resource_manager",
                        code="visa_resource_manager_failed",
                        message="Failed to initialize VISA resource manager for startup preflight.",
                        details=str(exc),
                    )
                ]
            )

    try:
        try:
            devices = discover_devices(resource_manager, config.devices)
        except DeviceDiscoveryError as exc:
            return StartupPreflightResult.fail_result(
                [
                    StartupPreflightIssue(
                        stage="discover_devices",
                        code="device_discovery_failed",
                        message="Failed to connect one or more configured devices.",
                        details=str(exc),
                    )
                ]
            )
        except Exception as exc:
            return StartupPreflightResult.fail_result(
                [
                    StartupPreflightIssue(
                        stage="discover_devices",
                        code="device_discovery_unexpected_error",
                        message="Unexpected error while connecting configured devices.",
                        details=str(exc),
                    )
                ]
            )

        for device_cfg in config.devices:
            device_id = device_cfg.id
            driver = devices.get(device_id)
            if driver is None:
                issues.append(
                    StartupPreflightIssue(
                        stage="discover_devices",
                        code="device_instance_missing",
                        device_id=device_id,
                        signal_ids=device_signal_lookup.get(device_id, ()),
                        message="Configured device could not be initialized.",
                        details=f"No driver instance created for device '{device_id}'.",
                    )
                )
                continue

            settings = channel_settings.get(device_id, {})
            if not settings:
                logger.info(
                    "Startup preflight: skipping active probe for device %s because it has no configured signals",
                    device_id,
                )
                continue

            try:
                if device_cfg.options:
                    driver.configure_device(dict(device_cfg.options))
                driver.configure_channels(settings)
            except Exception as exc:
                issues.append(
                    StartupPreflightIssue(
                        stage="configure_channels",
                        code="signal_configuration_invalid",
                        device_id=device_id,
                        signal_ids=device_signal_lookup.get(device_id, ()),
                        message="Signal configuration is invalid for the selected device/driver.",
                        details=str(exc),
                    )
                )
                continue

            if _should_use_passive_preflight_probe(device_cfg=device_cfg, driver=driver):
                logger.info(
                    "Startup preflight: using passive probe for device=%s driver=%s; "
                    "skipping start/read to avoid long blocking startup",
                    device_id,
                    driver.__class__.__name__,
                )
                continue

            try:
                driver.start_acquisition()
            except Exception as exc:
                issues.append(
                    StartupPreflightIssue(
                        stage="start_acquisition",
                        code="device_start_failed",
                        device_id=device_id,
                        signal_ids=device_signal_lookup.get(device_id, ()),
                        message="Device could not be armed for acquisition.",
                        details=str(exc),
                    )
                )
                continue

            try:
                chunks = driver.read()
            except Exception as exc:
                issues.append(
                    StartupPreflightIssue(
                        stage="read",
                        code="device_read_failed",
                        device_id=device_id,
                        signal_ids=device_signal_lookup.get(device_id, ()),
                        message="Device read failed during startup preflight.",
                        details=str(exc),
                    )
                )
            else:
                issues.extend(
                    _validate_preflight_read(
                        device_id=device_id,
                        settings=settings,
                        chunks=chunks,
                        signal_lookup=signal_lookup,
                    )
                )
            finally:
                try:
                    driver.stop_acquisition()
                except Exception as exc:
                    logger.debug(
                        "Startup preflight: stop_acquisition failed for device=%s error=%s",
                        device_id,
                        exc,
                    )
    finally:
        _shutdown_devices(devices.values())
        if resource_manager is not None:
            try:
                resource_manager.close()
            except Exception:
                logger.debug(
                    "Startup preflight: failed closing VISA resource manager", exc_info=True
                )

    if issues:
        return StartupPreflightResult.fail_result(issues)
    return StartupPreflightResult.pass_result()


def _build_channel_settings_or_error(
    config: SystemConfig,
) -> dict[str, dict[str, Any]] | StartupPreflightResult:
    try:
        return build_channel_settings(config.signals)
    except Exception as exc:
        return StartupPreflightResult.fail_result(
            [
                StartupPreflightIssue(
                    stage="build_channel_settings",
                    code="channel_settings_invalid",
                    message="Signal/channel settings are inconsistent and cannot be applied.",
                    details=str(exc),
                )
            ]
        )


def _build_signal_lookup(config: SystemConfig) -> dict[tuple[str, str], tuple[str, ...]]:
    by_key: dict[tuple[str, str], list[str]] = {}
    for signal in config.signals:
        candidates = [signal.id]
        channel_raw = signal.read.options.get("channel")
        normalized_channel = (
            str(channel_raw).strip()
            if channel_raw is not None and str(channel_raw).strip()
            else str(signal.channel).strip()
        )
        if normalized_channel and normalized_channel not in candidates:
            candidates.append(normalized_channel)
        for candidate in candidates:
            key = (signal.device, candidate)
            by_key.setdefault(key, []).append(signal.id)
    return {key: tuple(sorted(set(values))) for key, values in by_key.items()}


def _build_device_signal_lookup(config: SystemConfig) -> dict[str, tuple[str, ...]]:
    by_device: dict[str, list[str]] = {}
    for signal in config.signals:
        by_device.setdefault(signal.device, []).append(signal.id)
    return {device_id: tuple(sorted(set(values))) for device_id, values in by_device.items()}


def _validate_preflight_read(
    *,
    device_id: str,
    settings: dict[str, Any],
    chunks: dict[str, Any],
    signal_lookup: dict[tuple[str, str], tuple[str, ...]],
) -> list[StartupPreflightIssue]:
    issues: list[StartupPreflightIssue] = []
    if not isinstance(chunks, dict) or not chunks:
        issues.append(
            StartupPreflightIssue(
                stage="read",
                code="device_read_empty",
                device_id=device_id,
                signal_ids=tuple(sorted(str(signal_id) for signal_id in settings.keys())),
                message="Device produced no data during startup preflight read.",
                details="read() returned no channel data.",
            )
        )
        return issues

    for signal_id, read_settings in settings.items():
        configured_channel = str(read_settings.options.get("channel", signal_id)).strip()
        candidate_keys: list[str] = []
        for raw in (signal_id, configured_channel):
            text = str(raw).strip()
            if text and text not in candidate_keys:
                candidate_keys.append(text)
        signal_ids = signal_lookup.get((device_id, str(signal_id)), (str(signal_id),))
        chunk = None
        for candidate in candidate_keys:
            chunk = chunks.get(candidate)
            if chunk is not None:
                break
        if chunk is None:
            issues.append(
                StartupPreflightIssue(
                    stage="read",
                    code="channel_missing_data",
                    device_id=device_id,
                    channel=configured_channel or str(signal_id),
                    signal_ids=signal_ids,
                    message=f"Signal '{signal_id}' produced no data during startup preflight.",
                    details="read() did not return this configured channel.",
                )
            )
            continue

        values = getattr(chunk, "values", None)
        if values is None:
            issues.append(
                StartupPreflightIssue(
                    stage="read",
                    code="channel_missing_values",
                    device_id=device_id,
                    channel=configured_channel or str(signal_id),
                    signal_ids=signal_ids,
                    message=f"Signal '{signal_id}' returned data without sample values.",
                    details="Sample chunk has no 'values' payload.",
                )
            )
            continue

        try:
            sample_count = len(values)
        except Exception:
            sample_count = 0
        if sample_count <= 0:
            issues.append(
                StartupPreflightIssue(
                    stage="read",
                    code="channel_empty_values",
                    device_id=device_id,
                    channel=configured_channel or str(signal_id),
                    signal_ids=signal_ids,
                    message=f"Signal '{signal_id}' returned an empty sample set.",
                    details="Sample chunk contains zero values.",
                )
            )
            continue

        if not _contains_non_nan(values):
            issues.append(
                StartupPreflightIssue(
                    stage="read",
                    code="channel_all_nan",
                    device_id=device_id,
                    channel=configured_channel or str(signal_id),
                    signal_ids=signal_ids,
                    message=f"Signal '{signal_id}' returned only NaN values during preflight.",
                    details="Signal may be misconfigured or sensor input is unavailable.",
                )
            )
    return issues


def _contains_non_nan(values: Any) -> bool:
    try:
        iterator = iter(values)
    except TypeError:
        try:
            scalar = float(values)
        except (TypeError, ValueError):
            return True
        return scalar == scalar

    checked = 0
    for raw in iterator:
        checked += 1
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return True
        if value == value:
            return True
        if checked >= 2048:
            break
    return False


def _should_use_passive_preflight_probe(*, device_cfg: Any, driver: BaseReadDevice) -> bool:
    candidates = [
        str(getattr(device_cfg, "driver_hint", "") or "").strip().lower(),
        driver.__class__.__name__.strip().lower(),
    ]
    for candidate in candidates:
        if any(token in candidate for token in _SLOW_PASSIVE_PROBE_MODEL_TOKENS):
            return True
    return False


def _shutdown_devices(devices: Iterable[BaseReadDevice]) -> None:
    for driver in devices:
        try:
            driver.shutdown()
        except Exception:
            logger.debug(
                "Startup preflight: failed shutting down device=%s",
                getattr(driver, "id", "unknown"),
                exc_info=True,
            )
