from __future__ import annotations

import logging
from typing import Dict, Iterable

import pyvisa

from src.core.config.models import DeviceConfig, SignalConfig
from src.core.models import ReadSettings
from src.drivers.base import BaseReadDevice
from src.drivers.registry import create_driver_for_session
from src.drivers.session.exceptions import (
    SessionConnectionError,
    SessionError,
    SessionNotFoundError,
    SessionTimeoutError,
)
from src.drivers.session.visa_session import VisaSession

logger = logging.getLogger(__name__)


class DeviceDiscoveryError(RuntimeError):
    pass


def discover_devices(
    resource_manager: pyvisa.ResourceManager,
    device_configs: Iterable[DeviceConfig],
) -> Dict[str, BaseReadDevice]:
    devices: Dict[str, BaseReadDevice] = {}
    for dev_cfg in device_configs:
        logger.info("Connecting to %s (%s)", dev_cfg.id, dev_cfg.resource)

        try:
            session = VisaSession(dev_cfg.resource, rm=resource_manager)
        except SessionNotFoundError as exc:
            logger.error("Device '%s' not found: %s", dev_cfg.id, exc)
            raise DeviceDiscoveryError(
                f"Device '{dev_cfg.id}' not found at resource '{dev_cfg.resource}'. "
                f"Verify the device is connected and powered on."
            ) from exc
        except SessionTimeoutError as exc:
            logger.error("Device '%s' connection timeout: %s", dev_cfg.id, exc)
            raise DeviceDiscoveryError(
                f"Timeout connecting to device '{dev_cfg.id}' at '{dev_cfg.resource}'. "
                f"Device may be unresponsive or resource address may be incorrect."
            ) from exc
        except SessionConnectionError as exc:
            logger.error("Failed to connect to device '%s': %s", dev_cfg.id, exc)
            raise DeviceDiscoveryError(
                f"Failed to connect to device '{dev_cfg.id}': {exc}"
            ) from exc
        except SessionError as exc:
            logger.error("Session error for device '%s': %s", dev_cfg.id, exc)
            raise DeviceDiscoveryError(
                f"Session error for device '{dev_cfg.id}': {exc}"
            ) from exc

        try:
            idn = session.query("*IDN?").strip()
        except SessionError as exc:
            logger.warning("Failed to query *IDN? for device '%s': %s", dev_cfg.id, exc)
            idn = ""

        try:
            driver = create_driver_for_session(
                device_id=dev_cfg.id,
                session=session,
                driver_hint=dev_cfg.driver_hint,
            )
        except (ImportError, KeyError, TypeError, ValueError) as exc:
            session.close()
            logger.error("Failed to create driver for device '%s': %s", dev_cfg.id, exc)
            raise DeviceDiscoveryError(
                f"Failed to create driver for device '{dev_cfg.id}': {exc}"
            ) from exc
        except Exception as exc:
            session.close()
            logger.exception("Unexpected error creating driver for device '%s'", dev_cfg.id)
            raise

        if driver is None:
            session.close()
            msg = f"No driver matched device '{dev_cfg.id}' ({idn or 'unknown ID'})"
            logger.error(msg)
            raise DeviceDiscoveryError(msg)

        devices[dev_cfg.id] = driver
    return devices


def build_channel_settings(signals: Iterable[SignalConfig]) -> Dict[str, Dict[str, ReadSettings]]:
    result: Dict[str, Dict[str, ReadSettings]] = {}
    for sig_cfg in signals:
        settings = sig_cfg.read.to_read_settings()
        per_device = result.setdefault(sig_cfg.device, {})
        existing = per_device.get(sig_cfg.channel)
        if existing and existing != settings:
            raise ValueError(
                f"Conflicting ReadSettings for {sig_cfg.device}:{sig_cfg.channel}"
            )
        per_device[sig_cfg.channel] = settings
    return result
