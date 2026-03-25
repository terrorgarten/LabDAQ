from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Dict, List, Optional

import pyvisa

from src.core.services.acquisition.runtime.bus import AbstractBus
from src.core.services.acquisition.runtime.discovery import (
    build_channel_settings,
    discover_devices,
)
from src.core.services.acquisition.runtime.health import DeviceHealthRegistry
from src.core.services.acquisition.runtime.worker import DeviceWorker, SignalMapping
from src.core.config.models import SystemConfig
from src.core.contracts import ReadMode, ReadSettings
from src.core.services.acquisition.stream_publisher import ZmqDataStreamPublisher
from src.drivers.session.factory import device_uses_visa

from src.drivers.base import BaseReadDevice
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import create_plugin_instance

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from src.plugins.worker import PluginWorker


class AcquisitionOrchestrator:
    def __init__(
        self,
        config: SystemConfig,
        bus: AbstractBus,
        resource_manager: Optional[pyvisa.ResourceManager] = None,
        publishers: Optional[List[object]] = None,
    ) -> None:
        self.config = config
        self.bus = bus
        self._workers: List[DeviceWorker] = []
        self._plugin_workers: List[PluginWorker] = []
        self._stop_event = threading.Event()
        self._visa_rm = resource_manager
        self._devices: Dict[str, BaseReadDevice] = {}
        self._owns_rm = resource_manager is None
        self._publishers = list(publishers) if publishers else []
        dev_reliability = self.config.reliability.device
        self._device_health = DeviceHealthRegistry(
            heartbeat_stale_s=max(
                float(dev_reliability.progress_timeout_s),
                float(dev_reliability.heartbeat_interval_s) * 3.0,
            ),
            success_stale_s=float(dev_reliability.progress_timeout_s),
        )

    def start(self) -> None:
        requires_visa = any(
            device_uses_visa(
                resource_name=device.resource,
                backend=device.session_backend,
                driver_hint=device.driver_hint,
            )
            for device in self.config.devices
        )

        if self._visa_rm is None and requires_visa:
            self._visa_rm = pyvisa.ResourceManager()

        self._devices = discover_devices(self._visa_rm, self.config.devices)
        for device_id in self._devices:
            self._device_health.ensure_device(device_id)
        device_options_by_id = {dev.id: dict(dev.options or {}) for dev in self.config.devices}
        channel_settings = build_channel_settings(self.config.signals)

        if not self._publishers:
            stream_cfg = self.config.stream
            if stream_cfg.enabled:
                self._publishers.append(
                    ZmqDataStreamPublisher(
                        endpoint=stream_cfg.endpoint,
                        topic_prefix=stream_cfg.topic_prefix,
                        bind=stream_cfg.bind,
                        sndhwm=stream_cfg.sndhwm,
                        linger_ms=stream_cfg.linger_ms,
                        subscriber_queue_size=stream_cfg.subscriber_queue_size,
                    )
                )
            elif self.config.csv_sink.enabled or self.config.ui.enabled:
                logger.warning(
                    "Acquisition has external consumers configured but stream.enabled is false; no process-boundary data will be published"
                )
        ui_cfg = self.config.ui
        if ui_cfg.enabled:
            if self.config.stream.enabled:
                logger.info(
                    "UI plotting is externalized: acquisition publishes ZMQ only, live plot services consume the stream independently"
                )
            else:
                logger.warning(
                    "ui.enabled is set but stream.enabled is false. Acquisition no longer owns plot windows; enable stream and launch live-plot services from the UI."
                )
        for publisher in self._publishers:
            if hasattr(publisher, "set_device_health_provider"):
                try:
                    publisher.set_device_health_provider(self.device_health_snapshot)
                except Exception:
                    logger.exception(
                        "Failed binding device health provider to publisher %s", publisher
                    )
            try:
                publisher.attach(self.bus)
            except ValueError as exc:
                logger.error("Invalid configuration for publisher %s: %s", publisher, exc)
                raise RuntimeError(f"publisher_attach_failed:{exc}") from exc
            except RuntimeError as exc:
                logger.error("Runtime error attaching publisher %s: %s", publisher, exc)
                raise RuntimeError(f"publisher_attach_failed:{exc}") from exc
            except Exception as exc:
                logger.exception(
                    "Unexpected error attaching publisher %s: %s", publisher, exc
                )
                raise RuntimeError(f"publisher_attach_failed:{exc}") from exc

        dev_reliability = self.config.reliability.device
        for device_id, driver in self._devices.items():
            settings = channel_settings.get(device_id, {})
            if not settings:
                continue
            driver.configure_device(device_options_by_id.get(device_id, {}))
            driver.configure_channels(settings)
            signal_mappings = self._build_signal_mappings(device_id)
            poll_interval = self._compute_poll_interval(settings)
            worker = DeviceWorker(
                device=driver,
                signal_mappings=signal_mappings,
                bus=self.bus,
                stop_event=self._stop_event,
                poll_interval=poll_interval,
                heartbeat_interval_s=dev_reliability.heartbeat_interval_s,
                progress_timeout_s=dev_reliability.progress_timeout_s,
                max_consecutive_errors_before_restart=dev_reliability.max_consecutive_errors_before_restart,
                restart_max_attempts=dev_reliability.restart_max_attempts,
                restart_window_s=dev_reliability.restart_window_s,
                restart_delay_schedule_s=dev_reliability.restart_delay_schedule_s,
                health_registry=self._device_health,
            )
            worker.start()
            self._workers.append(worker)

        for plugin_cfg in self.config.plugins.global_plugins:
            try:
                from src.plugins.worker import PluginWorker

                plugin_instance = create_plugin_instance(
                    plugin_cfg.type,
                    plugin_cfg.model_dump(),
                    search_paths=self.config.plugins.search_path,
                )

                policy = self._resolve_plugin_policy(plugin_cfg)
                try:
                    plugin_buffer_size = max(1, int(plugin_cfg.params.get("buffer_size", 1024)))
                except (TypeError, ValueError):
                    plugin_buffer_size = 1024
                try:
                    plugin_batch_interval = max(
                        0.001, float(plugin_cfg.params.get("batch_interval_s", 0.05))
                    )
                except (TypeError, ValueError):
                    plugin_batch_interval = 0.05

                plugin_worker = PluginWorker(
                    plugin=plugin_instance,
                    bus=self.bus,
                    stop_event=self._stop_event,
                    buffer_size=plugin_buffer_size,
                    batch_interval=plugin_batch_interval,
                    policy=policy,
                )
                plugin_worker.start()
                self._plugin_workers.append(plugin_worker)
                logger.info(
                    "Started plugin worker: %s (%s, policy=%s)",
                    plugin_cfg.id,
                    plugin_cfg.type,
                    policy,
                )
            except ValueError as exc:
                logger.error("Invalid configuration for plugin %s: %s", plugin_cfg.id, exc)
            except KeyError as exc:
                logger.error("Missing required parameter for plugin %s: %s", plugin_cfg.id, exc)
            except (ImportError, TypeError) as exc:
                logger.error(
                    "Failed to load plugin %s (%s): %s", plugin_cfg.id, plugin_cfg.type, exc
                )
            except Exception as exc:
                logger.exception(
                    "Failed to start plugin %s (%s): %s", plugin_cfg.id, plugin_cfg.type, exc
                )

    def stop(self) -> None:
        """Stop all workers, plugins, and publishers gracefully."""
        logger.info("Stopping acquisition orchestrator...")
        self._stop_event.set()

        for pw in self._plugin_workers:
            pw.join(timeout=2.0)
            if pw.is_alive():
                logger.warning("Plugin worker %s did not stop cleanly", pw.name)
        self._plugin_workers.clear()

        for publisher in self._publishers:
            try:
                publisher.detach()
            except RuntimeError as exc:
                logger.warning("Error detaching publisher %s: %s", publisher, exc)
            except Exception as exc:
                logger.exception(
                    "Unexpected error detaching publisher %s: %s", publisher, exc
                )

        for worker in self._workers:
            worker.join(timeout=2.0)
            if worker.is_alive():
                logger.warning("Device worker %s did not stop cleanly", worker.name)
        self._workers.clear()

        for device_id, driver in self._devices.items():
            try:
                driver.shutdown()
            except Exception as exc:
                logger.exception("Error shutting down device %s: %s", device_id, exc)
        self._devices.clear()

        self._publishers.clear()

        if self._visa_rm and self._owns_rm:
            try:
                self._visa_rm.close()
            except (pyvisa.errors.Error, OSError) as exc:
                logger.warning("Error closing VISA resource manager: %s", exc)
        self._visa_rm = None

        logger.info("Acquisition orchestrator stopped")

    def device_health_snapshot(self) -> dict[str, dict[str, object]]:
        return self._device_health.snapshot()

    def device_health_summary(self) -> dict[str, int]:
        return self._device_health.summary()

    def publisher_stats(self) -> list[dict[str, object]]:
        snapshots: list[dict[str, object]] = []
        for publisher in self._publishers:
            if not hasattr(publisher, "stats"):
                continue
            try:
                stats = publisher.stats()
            except Exception:
                logger.debug("Failed collecting publisher stats", exc_info=True)
                continue
            if isinstance(stats, dict):
                snapshots.append(dict(stats))
        return snapshots

    def plugin_worker_stats(self) -> list[dict[str, object]]:
        snapshots: list[dict[str, object]] = []
        for worker in self._plugin_workers:
            if not hasattr(worker, "stats"):
                continue
            try:
                stats = worker.stats()
            except Exception:
                logger.debug(
                    "Failed collecting plugin worker stats for %s", worker.name, exc_info=True
                )
                continue
            snapshots.append(
                {
                    "plugin_id": stats.plugin_id,
                    "policy": stats.policy,
                    "buffered_batches": stats.buffered_batches,
                    "max_buffered_batches": stats.max_buffered_batches,
                    "total_processed": stats.total_processed,
                    "total_dropped": stats.total_dropped,
                    "blocked_puts": stats.blocked_puts,
                }
            )
        return snapshots

    def _calculate_optimal_flush(self, signals) -> int:
        """Calculate optimal flush_every based on signal count and sampling rates.

        Strategy:
        - Low velocity: flush frequently to protect precious slow data
        - High velocity: flush less frequently for better performance
        """
        if not signals:
            return 50

        signal_count = len(signals)

        total_rate = 0.0
        for sig in signals:
            read_cfg = sig.read if hasattr(sig, "read") else sig.get("read", {})
            rate = (
                read_cfg.get("rate_hz", 1.0)
                if isinstance(read_cfg, dict)
                else getattr(read_cfg, "rate_hz", 1.0)
            )
            total_rate += rate

        avg_rate = total_rate / signal_count if signal_count > 0 else 1.0
        samples_per_sec = signal_count * avg_rate

        if samples_per_sec < 10:
            optimal = 10
        elif samples_per_sec < 100:
            optimal = 25
        elif samples_per_sec < 1000:
            optimal = 100
        else:
            optimal = 200

        logger.debug(
            f"Flush optimization: {signal_count} signals, avg rate {avg_rate:.2f} Hz, "
            f"~{samples_per_sec:.1f} samples/sec -> flush_every={optimal}"
        )

        return optimal

    def _build_signal_mappings(self, device_id: str) -> List[SignalMapping]:
        """Build signal mappings for a device (signal_id -> possible source keys)."""
        mappings: List[SignalMapping] = []
        for signal in self.config.signals:
            if signal.device != device_id:
                continue
            candidates: list[str] = []
            for raw in (
                signal.id,
                signal.read.options.get("channel"),
                signal.channel,
            ):
                text = str(raw).strip() if raw is not None else ""
                if text and text not in candidates:
                    candidates.append(text)
            mappings.append((signal.id, tuple(candidates)))
        return mappings

    def _instantiate_plugins(self, plugin_configs) -> List[BaseSignalPlugin]:
        """Deprecated: Plugins are instantiated in global plugin workers."""
        return []

    def _compute_poll_interval(self, settings: Dict[str, ReadSettings]) -> float:
        intervals: List[float] = []
        for channel_settings in settings.values():
            rate = channel_settings.rate_hz
            if rate <= 0:
                continue
            if channel_settings.mode == ReadMode.BUFFERED:
                period = max(1, channel_settings.batch_size) / rate
            else:
                period = 1.0 / rate
            intervals.append(period)
        if not intervals:
            return 0.001
        min_period = min(intervals)
        return max(0.001, min_period)

    def _resolve_plugin_policy(self, plugin_cfg) -> str:
        raw_policy = str(plugin_cfg.params.get("policy", "process_all")).strip().lower()
        if raw_policy not in {"process_all", "latest_only"}:
            logger.warning(
                "Plugin %s requested unsupported policy '%s'; falling back to process_all",
                plugin_cfg.id,
                raw_policy,
            )
            return "process_all"
        return raw_policy
