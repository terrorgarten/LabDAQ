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
except Exception:  # pragma: no cover - UI extra not installed
    PyQtGraphSink = None  # type: ignore

from src.drivers.base import BaseReadDevice
from src.plugins.base import BaseSignalPlugin, PluginChain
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
                plugin_worker = PluginWorker(
                    plugin=plugin_instance,
                    bus=self.bus,
                    stop_event=self._stop_event,
                )
                plugin_worker.start()
                self._plugin_workers.append(plugin_worker)
                logger.info("Started plugin worker: %s (%s)", plugin_cfg.id, plugin_cfg.type)
            except Exception as exc:
                logger.exception("Failed to start plugin %s: %s", plugin_cfg.id, exc)

        if not self._sinks:
            cfg = self.config.csv_sink
            if cfg.enabled:
                self._sinks.append(
                    CsvSink(
                        directory=cfg.directory,
                        filename=cfg.filename,
                        flush_every=cfg.flush_every,
                        topic_prefix=cfg.topic_prefix,
                    )
                )
        ui_cfg = self.config.ui
        if ui_cfg.enabled:
            if PyQtGraphSink is None:
                logger.warning("UI requested but ui extra missing; skipping PyQtGraph sink")
            else:
                # Include both device signals and plugin outputs
                known_signal_ids = [sig.id for sig in self.config.signals]
                for plugin_cfg in self.config.plugins.global_plugins:
                    known_signal_ids.extend([out.id for out in plugin_cfg.outputs])
                self._sinks.append(PyQtGraphSink(ui_cfg, known_signal_ids))
        for sink in self._sinks:
            try:
                sink.attach(self.bus)
            except Exception:
                logger.exception("Failed to attach sink %s", sink)

    def stop(self) -> None:
        self._stop_event.set()
        for pw in self._plugin_workers:
            pw.join(timeout=2.0)
        self._plugin_workers.clear()
        for sink in self._sinks:
            try:
                sink.detach()
            except Exception:
                logger.exception("Failed to detach sink %s", sink)
        for worker in self._workers:
            worker.join(timeout=2.0)
        self._workers.clear()
        for driver in self._devices.values():
            driver.shutdown()
        self._devices.clear()
        self._sinks.clear()
        if self._visa_rm and self._owns_rm:
            try:
                self._visa_rm.close()
            except Exception:
                pass
        self._visa_rm = None

    def _build_signal_mappings(self, device_id: str) -> List[SignalMapping]:
        mappings: List[SignalMapping] = []
        for signal in self.config.signals:
            if signal.device != device_id:
                continue
            plugin_chain = PluginChain(self._instantiate_plugins(signal.plugins))
            mappings.append((signal.id, signal.channel, plugin_chain))
        return mappings

    def _instantiate_plugins(self, plugin_configs) -> List[BaseSignalPlugin]:
        # Placeholder: actual plugin instantiation/loading will come later.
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
