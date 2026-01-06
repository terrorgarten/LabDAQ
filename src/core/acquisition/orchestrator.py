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

    def start(self) -> None:
        if self._visa_rm is None:
            self._visa_rm = pyvisa.ResourceManager()

        self._devices = discover_devices(self._visa_rm, self.config.devices)
        channel_settings = build_channel_settings(self.config.signals)

        for device_id, driver in self._devices.items():
            settings = channel_settings.get(device_id, {})
            if not settings:
                continue
            driver.configure_channels(settings)
            signal_mappings = self._build_signal_mappings(device_id)
            poll_interval = self._compute_poll_interval(settings)
            worker = DeviceWorker(
                device=driver,
                signal_mappings=signal_mappings,
                bus=self.bus,
                stop_event=self._stop_event,
                poll_interval=poll_interval,
            )
            worker.start()
            self._workers.append(worker)

        # Start global plugin workers
        for plugin_cfg in self.config.plugins.global_plugins:
            try:
                plugin_instance = create_plugin_instance(plugin_cfg.type, plugin_cfg.model_dump())

                # Determine processing policy based on plugin type
                # Scatter plots and live views can use "latest_only"
                # Data processing plugins should use "process_all"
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
                # Auto-optimize flush_every based on signal count and rate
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
                # Include both device signals and plugin outputs
                all_signal_ids = [sig.id for sig in self.config.signals]
                for plugin_cfg in self.config.plugins.global_plugins:
                    all_signal_ids.extend([out.id for out in plugin_cfg.outputs])

                # Create UI sinks based on groups (if configured) or single window (legacy)
                if ui_cfg.groups:
                    logger.info(f"Creating {len(ui_cfg.groups)} grouped UI windows")
                    for group in ui_cfg.groups:
                        if not group.enabled:
                            logger.info(f"Skipping disabled group: {group.id}")
                            continue

                        # Extract signal IDs from plots' curves
                        group_signal_ids = set()
                        for plot in group.plots:
                            for curve in plot.curves:
                                if curve.signal_id in all_signal_ids:
                                    group_signal_ids.add(curve.signal_id)

                        group_signal_ids = list(group_signal_ids)
                        if not group_signal_ids:
                            logger.warning(f"Plot group '{group.id}' has no valid signals, skipping")
                            continue

                        # Create a per-group UiConfig with overrides
                        group_ui_cfg = ui_cfg.model_copy()
                        if group.refresh_hz is not None:
                            group_ui_cfg.refresh_hz = group.refresh_hz
                        if group.window_seconds is not None:
                            group_ui_cfg.window_seconds = group.window_seconds
                        if group.max_points is not None:
                            group_ui_cfg.max_points = group.max_points
                        if group.queue_size is not None:
                            group_ui_cfg.queue_size = group.queue_size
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
                    # Fallback - single window with all signals
                    logger.info("Creating single UI window")
                    self._sinks.append(
                        PyQtGraphSink(
                            ui_cfg,
                            all_signal_ids,
                            group_id="default",
                            window_title="LabDAQ Live Plot"
                        )
                    )
        for sink in self._sinks:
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

        # Stop plugin workers first (they depend on device data)
        for pw in self._plugin_workers:
            pw.join(timeout=2.0)
            if pw.is_alive():
                logger.warning("Plugin worker %s did not stop cleanly", pw.name)
        self._plugin_workers.clear()

        # Detach sinks
        for sink in self._sinks:
            try:
                sink.detach()
            except RuntimeError as exc:
                logger.warning("Error detaching sink %s: %s", sink, exc)
            except Exception as exc:
                logger.exception("Unexpected error detaching sink %s: %s", sink, exc)

        # Stop device workers
        for worker in self._workers:
            worker.join(timeout=2.0)
            if worker.is_alive():
                logger.warning("Device worker %s did not stop cleanly", worker.name)
        self._workers.clear()

        # Shutdown devices
        for device_id, driver in self._devices.items():
            try:
                driver.shutdown()
            except Exception as exc:
                logger.exception("Error shutting down device %s: %s", device_id, exc)
        self._devices.clear()

        self._sinks.clear()

        # Close VISA resource manager
        if self._visa_rm and self._owns_rm:
            try:
                self._visa_rm.close()
            except (pyvisa.errors.Error, OSError) as exc:
                logger.warning("Error closing VISA resource manager: %s", exc)
        self._visa_rm = None

        logger.info("Acquisition orchestrator stopped")

    def _calculate_optimal_flush(self, signals) -> int:
        """
        Calculate optimal flush_every based on signal count and sampling rates.

        Best practices:
        - Low velocity: flush MORE frequently (small flush_every) to protect precious data
        - High velocity: flush LESS frequently (large flush_every) for better performance

        Rationale:
        - Slow measurements (e.g., temperature at 0.1 Hz): Losing 150 samples = 25 minutes of data!
        - Fast measurements (e.g., voltage at 1000 Hz): Losing 150 samples = 0.15 seconds of data, negligible.

        This ensures:
        - Data safety for slow, precious measurements
        - Performance optimization for high-velocity acquisitions
        - Balanced approach for typical use cases
        """
        if not signals:
            return 50  # Default fallback

        signal_count = len(signals)

        # Calculate average sampling rate
        total_rate = 0.0
        for sig in signals:
            read_cfg = sig.read if hasattr(sig, 'read') else sig.get('read', {})
            rate = read_cfg.get('rate_hz', 1.0) if isinstance(read_cfg, dict) else getattr(read_cfg, 'rate_hz', 1.0)
            total_rate += rate

        avg_rate = total_rate / signal_count if signal_count > 0 else 1.0

        # Estimate samples per second
        samples_per_sec = signal_count * avg_rate

        # Optimize flush frequency (INVERTED LOGIC):
        # Low velocity = flush frequently (protect precious slow data)
        # High velocity = flush infrequently (performance, losing a few samples is fine)

        if samples_per_sec < 10:
            # Low velocity: flush every 10 lines = max 1-2 seconds of data at risk
            optimal = 10
        elif samples_per_sec < 100:
            # Medium velocity: flush every 25 lines = max 0.25-2.5 seconds at risk
            optimal = 25
        elif samples_per_sec < 1000:
            # High velocity: flush every 100 lines = max 0.1-1 second at risk
            optimal = 100
        else:
            # Ultra-high velocity: flush every 200 lines = max 0.2 seconds at risk, better performance
            optimal = 200

        logger.debug(f"Flush optimization: {signal_count} signals, avg rate {avg_rate:.2f} Hz, "
                    f"~{samples_per_sec:.1f} samples/sec -> flush_every={optimal}")

        return optimal

    def _build_signal_mappings(self, device_id: str) -> List[SignalMapping]:
        """Build signal mappings for a device (signal_id -> channel_id).

        Note: Plugins are NOT included here - they run in separate PluginWorker threads.
        """
        mappings: List[SignalMapping] = []
        for signal in self.config.signals:
            if signal.device != device_id:
                continue
            # Just map signal ID to channel - no plugin processing in device worker
            mappings.append((signal.id, signal.channel))
        return mappings

    def _instantiate_plugins(self, plugin_configs) -> List[BaseSignalPlugin]:
        """Legacy method - no longer used. Plugins are instantiated in global plugin workers."""
        # This method can be removed in future cleanup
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
