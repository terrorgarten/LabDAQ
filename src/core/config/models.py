from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, RootModel, model_validator

from src.core.models import ReadMode, ReadSettings


class DeviceConfig(BaseModel):
    id: str
    resource: str
    driver_hint: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)  # Global device settings (e.g. sensor groups)


class SignalReadConfig(BaseModel):
    mode: Literal["single", "buffered"] = "single"
    rate_hz: float = Field(default=1.0, gt=0)
    batch_size: int = Field(default=1, ge=1)
    options: dict[str, Any] = Field(default_factory=dict)

    def to_read_settings(self) -> ReadSettings:
        return ReadSettings(
            mode=ReadMode(self.mode),
            rate_hz=self.rate_hz,
            batch_size=self.batch_size,
            options=self.options,
        )


class PluginConfig(BaseModel):
    type: str
    params: dict[str, Any] = Field(default_factory=dict)


class GlobalPluginOutputConfig(BaseModel):
    """Describes one output signal from a plugin."""

    id: str
    topic: str | None = None  # defaults to data.{id}
    kind: str = "time_series"  # "time_series", "scatter", etc.


class GlobalPluginConfig(BaseModel):
    """Configuration for a global/multi-signal plugin worker."""

    id: str  # unique plugin instance ID
    type: str  # plugin type from registry (e.g., "shunt_current")
    inputs: list[str]  # signal IDs this plugin consumes
    outputs: list[GlobalPluginOutputConfig]
    params: dict[str, Any] = Field(default_factory=dict)


class SignalConfig(BaseModel):
    id: str
    device: str
    channel: str
    unit: str
    read: SignalReadConfig = Field(default_factory=SignalReadConfig)
    plugins: list[PluginConfig] = Field(default_factory=list)


class CsvSinkConfig(BaseModel):
    enabled: bool = True
    directory: str = "data"
    filename: str = "labdaq.csv"
    flush_every: int = Field(default=50, ge=1)
    topic_prefix: str = "data."
    auto_timestamp: bool = False  # Auto-add timestamp prefix at acquisition start


class UiCurveConfig(BaseModel):
    signal_id: str
    label: str | None = None
    color: str | None = None


class ConstantLineConfig(BaseModel):
    """Configuration for a constant threshold line on a plot."""
    value: float
    label: str | None = None
    color: str | None = None
    style: str = "solid"  # "solid", "dash", "dot"


class UiPlotConfig(BaseModel):
    title: str | None = None
    curves: list[UiCurveConfig] = Field(default_factory=list)
    y_min: float | None = None
    y_max: float | None = None
    x_axis_label: str | None = None
    y_axis_label: str | None = None
    constant_lines: list[ConstantLineConfig] | None = None  # NEW: Threshold lines


class PlotGroupConfig(BaseModel):
    """Configuration for a group of plots that share a UI window and process."""

    id: str  # Unique group identifier (e.g., "group_dmm", "group_temperature")
    name: str  # Display name for the window (e.g., "DMM Measurements")
    plots: list[UiPlotConfig] = Field(default_factory=list)  # Plots in this group
    enabled: bool = True  # Whether to spawn UI for this group

    # Per-group UI settings (can override global defaults)
    refresh_hz: float | None = None  # Override refresh rate
    window_seconds: float | None = None  # Override window size
    max_points: int | None = None  # Override max points
    queue_size: int | None = None  # Override queue size


class UiConfig(BaseModel):
    enabled: bool = False
    endpoint: str | None = None
    topic_prefix: str = "data."
    refresh_hz: float = Field(default=30.0, gt=0.0, le=120.0)
    window_seconds: float = Field(default=30.0, gt=0.1)
    max_points: int = Field(default=2000, ge=100)
    queue_size: int = Field(default=2000, ge=200)
    decimation: Literal["minmax", "raw"] = "minmax"
    plots: list[UiPlotConfig] = Field(default_factory=list)  # Legacy: all plots in one window
    groups: list[PlotGroupConfig] = Field(default_factory=list)  # New: grouped plots


class PluginsConfig(BaseModel):
    search_path: list[str] = Field(default_factory=list)
    global_plugins: list[GlobalPluginConfig] = Field(default_factory=list)


class SystemConfig(BaseModel):
    devices: list[DeviceConfig]
    signals: list[SignalConfig]
    csv_sink: CsvSinkConfig = Field(default_factory=CsvSinkConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)

    @model_validator(mode="after")
    def validate_references(self) -> "SystemConfig":
        device_ids = [d.id for d in self.devices]
        device_id_set = set(device_ids)
        device_duplicates = [did for did, count in Counter(device_ids).items() if count > 1]
        if device_duplicates:
            duplicate_set = ", ".join(sorted(device_duplicates))
            msg = f"Duplicate device IDs found: {duplicate_set}"
            raise ValueError(msg)

        # Validate device references
        for signal in self.signals:
            if signal.device not in device_id_set:
                msg = f"Signal {signal.id} references unknown device {signal.device}"
                raise ValueError(msg)

        # Validate signal ID uniqueness
        signal_ids = [s.id for s in self.signals]
        signal_duplicates = [sid for sid, count in Counter(signal_ids).items() if count > 1]
        if signal_duplicates:
            duplicate_set = ", ".join(sorted(signal_duplicates))
            msg = f"Duplicate signal IDs found: {duplicate_set}"
            raise ValueError(msg)

        # Validate per-device channel uniqueness
        channel_pairs = [(s.device, s.channel) for s in self.signals]
        channel_duplicates = [pair for pair, count in Counter(channel_pairs).items() if count > 1]
        if channel_duplicates:
            formatted = ", ".join(f"{device}:{channel}" for device, channel in sorted(set(channel_duplicates)))
            msg = f"Device channels configured multiple times: {formatted}"
            raise ValueError(msg)

        if self.ui.plots:
            # Known signals include both device signals and plugin outputs
            known_signals = {sig.id for sig in self.signals}
            # Add plugin output signals
            for plugin_cfg in self.plugins.global_plugins:
                for output in plugin_cfg.outputs:
                    known_signals.add(output.id)

            missing = []
            for plot in self.ui.plots:
                for curve in plot.curves:
                    if curve.signal_id not in known_signals:
                        missing.append(curve.signal_id)
            
            if missing:
                missing_list = ", ".join(sorted(set(missing)))
                msg = f"UI sink references unknown signals: {missing_list}"
                raise ValueError(msg)

        return self


class SystemConfigFile(RootModel[SystemConfig]):
    @classmethod
    def load(cls, path: str | Path) -> SystemConfig:
        with open(path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
        return SystemConfig.model_validate(raw)
