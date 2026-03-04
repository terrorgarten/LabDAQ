from __future__ import annotations

import logging
import threading
from typing import Dict, List, Optional

import pyvisa

from src.core.acquisition.discovery import (
    build_channel_settings,
    discover_devices,
)
from src.core.acquisition.worker import DeviceWorker, SignalMapping
from src.core.bus.base import AbstractBus
from src.core.config.models import SystemConfig
from src.core.health.device_health import DeviceHealthRegistry
from src.core.models import ReadMode, ReadSettings
from src.core.sinks.base import BaseSink
from src.core.sinks.csv_sink import CsvSink

# UI sink is optional to keep headless installs lean
try:
    from src.core.sinks.ui.sink import PyQtGraphSink
except ImportError:  # pragma: no cover - UI extra not installed
    PyQtGraphSink = None  # type: ignore

from src.drivers.base import BaseReadDevice
from src.plugins.base import BaseSignalPlugin
from src.plugins.registry import create_plugin_instance
from src.plugins.worker import PluginWorker

# Auto-load built-in plugins
try:
    import src.plugins.builtin  # noqa: F401
except ImportError:
    pass

logger = logging.getLogger(__name__)


class AcquisitionOrchestrator:
    def __init__(
        self,
        config: SystemConfig,
        bus: AbstractBus,
        resource_manager: Optional[pyvisa.ResourceManager] = None,
        sinks: Optional[List[BaseSink]] = None,
    ) -> None:
        self.config = config
        self.bus = bus
        self._workers: List[DeviceWorker] = []
        self._plugin_workers: List[PluginWorker] = []
        self._stop_event = threading.Event()
        self._visa_rm = resource_manager
        self._devices: Dict[str, BaseReadDevice] = {}
        self._owns_rm = resource_manager is None
        self._sinks = list(sinks) if sinks else []
        dev_reliability = self.config.reliability.device
        self._device_health = DeviceHealthRegistry(
            heartbeat_stale_s=max(
                float(dev_reliability.progress_timeout_s),
                float(dev_reliability.heartbeat_interval_s) * 3.0,
            ),
            success_stale_s=float(dev_reliability.progress_timeout_s),
        )

    def start(self) -> None:
        if self._visa_rm is None:
            self._visa_rm = pyvisa.ResourceManager()

        self._devices = discover_devices(self._visa_rm, self.config.devices)
        for device_id in self._devices:
            self._device_health.ensure_device(device_id)
        device_options_by_id = {
            dev.id: dict(dev.options or {})
            for dev in self.config.devices
        }
        channel_settings = build_channel_settings(self.config.signals)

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
                plugin_instance = create_plugin_instance(plugin_cfg.type, plugin_cfg.model_dump())

                policy = "latest_only" if "scatter" in plugin_cfg.type.lower() else "process_all"

                plugin_worker = PluginWorker(
                    plugin=plugin_instance,
                    bus=self.bus,
                    stop_event=self._stop_event,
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
                logger.error("Failed to load plugin %s (%s): %s", plugin_cfg.id, plugin_cfg.type, exc)
            except Exception as exc:
                logger.exception("Failed to start plugin %s (%s): %s", plugin_cfg.id, plugin_cfg.type, exc)

        if not self._sinks:
            cfg = self.config.csv_sink
            if cfg.enabled:
                optimal_flush = self._calculate_optimal_flush(self.config.signals)
                logger.info(f"Using optimized flush_every: {optimal_flush} (based on {len(self.config.signals)} signals)")

                self._sinks.append(
                    CsvSink(
                        directory=cfg.directory,
                        filename=cfg.filename,
                        flush_every=optimal_flush,
                        topic_prefix=cfg.topic_prefix,
                        auto_timestamp=cfg.auto_timestamp,
                    )
                )
        ui_cfg = self.config.ui
        if ui_cfg.enabled:
            if PyQtGraphSink is None:
                logger.warning("UI requested but ui extra missing; skipping PyQtGraph sink")
            else:
                all_signal_ids = [sig.id for sig in self.config.signals]
                for plugin_cfg in self.config.plugins.global_plugins:
                    all_signal_ids.extend([out.id for out in plugin_cfg.outputs])

                if ui_cfg.groups:
                    logger.info(f"Creating {len(ui_cfg.groups)} grouped UI windows")
                    for group in ui_cfg.groups:
                        if not group.enabled:
                            logger.info(f"Skipping disabled group: {group.id}")
                            continue

                        group_signal_ids = set()
                        for plot in group.plots:
                            for curve in plot.curves:
                                if curve.signal_id in all_signal_ids:
                                    group_signal_ids.add(curve.signal_id)

                        group_signal_ids = list(group_signal_ids)
                        if not group_signal_ids:
                            logger.warning(f"Plot group '{group.id}' has no valid signals, skipping")
                            continue

                        group_ui_cfg = ui_cfg.model_copy()
                        if group.refresh_hz is not None:
                            group_ui_cfg.refresh_hz = group.refresh_hz
                        if group.window_seconds is not None:
                            group_ui_cfg.window_seconds = group.window_seconds
                        if group.max_points is not None:
                            group_ui_cfg.max_points = group.max_points
                        if group.queue_size is not None:
                            group_ui_cfg.queue_size = group.queue_size
                        if group.display_points is not None:
                            group_ui_cfg.display_points = group.display_points
                        if group.ingest_nth is not None:
                            group_ui_cfg.ingest_nth = group.ingest_nth
                        if group.debug_monitor is not None:
                            group_ui_cfg.debug_monitor = group.debug_monitor
                        if group.debug_monitor_refresh_hz is not None:
                            group_ui_cfg.debug_monitor_refresh_hz = group.debug_monitor_refresh_hz
                        if group.debug_lag_warn_s is not None:
                            group_ui_cfg.debug_lag_warn_s = group.debug_lag_warn_s
                        if group.debug_lag_critical_s is not None:
                            group_ui_cfg.debug_lag_critical_s = group.debug_lag_critical_s
                        if group.debug_queue_warn_percent is not None:
                            group_ui_cfg.debug_queue_warn_percent = group.debug_queue_warn_percent
                        if group.debug_dropped_warn is not None:
                            group_ui_cfg.debug_dropped_warn = group.debug_dropped_warn
                        if group.debug_stale_warn_s is not None:
                            group_ui_cfg.debug_stale_warn_s = group.debug_stale_warn_s
                        if group.debug_metrics_csv is not None:
                            group_ui_cfg.debug_metrics_csv = group.debug_metrics_csv
                        if group.debug_metrics_filename is not None:
                            group_ui_cfg.debug_metrics_filename = group.debug_metrics_filename
                        if group.debug_metrics_directory is not None:
                            group_ui_cfg.debug_metrics_directory = group.debug_metrics_directory
                        if not group_ui_cfg.debug_metrics_directory:
                            group_ui_cfg.debug_metrics_directory = self.config.csv_sink.directory
                        group_ui_cfg.plots = group.plots

                        logger.info(f"Creating UI sink for plot group '{group.id}' with {len(group.plots)} plots and {len(group_signal_ids)} signals")
                        self._sinks.append(
                            PyQtGraphSink(
                                group_ui_cfg,
                                group_signal_ids,
                                group_id=group.id,
                                window_title=group.name
                            )
                        )
                else:
                    logger.info("Creating single UI window")
                    if not ui_cfg.debug_metrics_directory:
                        ui_cfg = ui_cfg.model_copy()
                        ui_cfg.debug_metrics_directory = self.config.csv_sink.directory
                    self._sinks.append(
                        PyQtGraphSink(
                            ui_cfg,
                            all_signal_ids,
                            group_id="default",
                            window_title="LabDAQ Live Plot"
                        )
                    )
        for sink in self._sinks:
            if hasattr(sink, "set_device_health_provider"):
                try:
                    sink.set_device_health_provider(self.device_health_snapshot)
                except Exception:
                    logger.exception("Failed binding device health provider to sink %s", sink)
            try:
                sink.attach(self.bus)
            except ValueError as exc:
                logger.error("Invalid configuration for sink %s: %s", sink, exc)
            except RuntimeError as exc:
                logger.error("Runtime error attaching sink %s: %s", sink, exc)
            except Exception as exc:
                logger.exception("Unexpected error attaching sink %s: %s", sink, exc)

    def stop(self) -> None:
        """Stop all workers, plugins, and sinks gracefully."""
        logger.info("Stopping acquisition orchestrator...")
        self._stop_event.set()

        for pw in self._plugin_workers:
            pw.join(timeout=2.0)
            if pw.is_alive():
                logger.warning("Plugin worker %s did not stop cleanly", pw.name)
        self._plugin_workers.clear()

        for sink in self._sinks:
            try:
                sink.detach()
            except RuntimeError as exc:
                logger.warning("Error detaching sink %s: %s", sink, exc)
            except Exception as exc:
                logger.exception("Unexpected error detaching sink %s: %s", sink, exc)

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

        self._sinks.clear()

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
            read_cfg = sig.read if hasattr(sig, 'read') else sig.get('read', {})
            rate = read_cfg.get('rate_hz', 1.0) if isinstance(read_cfg, dict) else getattr(read_cfg, 'rate_hz', 1.0)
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

        logger.debug(f"Flush optimization: {signal_count} signals, avg rate {avg_rate:.2f} Hz, "
                    f"~{samples_per_sec:.1f} samples/sec -> flush_every={optimal}")

        return optimal

    def _build_signal_mappings(self, device_id: str) -> List[SignalMapping]:
        """Build signal mappings for a device (signal_id -> channel_id)."""
        mappings: List[SignalMapping] = []
        for signal in self.config.signals:
            if signal.device != device_id:
                continue
            mappings.append((signal.id, signal.channel))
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
