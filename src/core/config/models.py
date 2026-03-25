from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, RootModel, field_validator, model_validator

from src.core.contracts import ReadMode, ReadSettings

DEFAULT_NOTIFICATION_SMTP_HOST = "cernmx.cern.ch"
DEFAULT_NOTIFICATION_SMTP_PORT = 25
DEFAULT_NOTIFICATION_SMTP_USE_STARTTLS = False
DEFAULT_NOTIFICATION_FROM_ADDR = "yourservice-noreply@cern.ch"


class DeviceConfig(BaseModel):
    id: str
    resource: str
    driver_hint: str | None = None
    session_backend: str | None = None
    session_options: dict[str, Any] = Field(default_factory=dict)
    critical: bool = True
    options: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def normalize_session_backend_keys(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "driver_hint" not in out and "driver" in out:
            out["driver_hint"] = out.get("driver")
        if "session_backend" not in out and "session" in out:
            out["session_backend"] = out.get("session")
        if "session_options" not in out:
            opts = out.get("options")
            if isinstance(opts, dict) and isinstance(opts.get("session_options"), dict):
                out["session_options"] = dict(opts.get("session_options"))
        return out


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

    id: str = Field(min_length=1)
    topic: str | None = None
    kind: str = "time_series"

    @field_validator("id")
    @classmethod
    def validate_output_id(cls, value: str) -> str:
        normalized = str(value).strip()
        if not normalized:
            raise ValueError("Plugin output id must not be empty")
        return normalized


class GlobalPluginConfig(BaseModel):
    """Configuration for a global/multi-signal plugin worker."""

    id: str = Field(min_length=1)
    type: str
    inputs: list[str]
    outputs: list[GlobalPluginOutputConfig]
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def validate_plugin_id(cls, value: str) -> str:
        normalized = str(value).strip()
        if not normalized:
            raise ValueError("Plugin id must not be empty")
        return normalized

    @model_validator(mode="after")
    def validate_outputs_unique(self) -> "GlobalPluginConfig":
        output_ids = [out.id for out in self.outputs]
        if len(set(output_ids)) != len(output_ids):
            raise ValueError(f"Plugin '{self.id}' has duplicate output signal IDs")
        return self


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
    queue_size: int | None = Field(default=None, ge=1)
    flush_interval_s: float = Field(default=1.0, ge=0.0)
    fsync_interval_s: float = Field(default=1.0, ge=0.0)
    topic_prefix: str = "data."
    auto_timestamp: bool = False


class StreamConfig(BaseModel):
    enabled: bool = False
    endpoint: str = "tcp://127.0.0.1:5556"
    topic_prefix: str = "data."
    bind: bool = True
    sndhwm: int = Field(default=1000, ge=1, le=1_000_000)
    linger_ms: int = Field(default=0, ge=0, le=60_000)
    subscriber_queue_size: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_enabled_requirements(self) -> "StreamConfig":
        if self.enabled and not str(self.endpoint or "").strip():
            raise ValueError("stream.endpoint must be set when stream is enabled")
        return self


class UiCurveConfig(BaseModel):
    signal_id: str
    label: str | None = None
    color: str | None = None


class ConstantLineConfig(BaseModel):
    """Configuration for a constant threshold line on a plot."""

    value: float
    label: str | None = None
    color: str | None = None
    style: str = "solid"


class UiPlotConfig(BaseModel):
    title: str | None = None
    curves: list[UiCurveConfig] = Field(default_factory=list)
    y_min: float | None = None
    y_max: float | None = None
    x_axis_label: str | None = None
    y_axis_label: str | None = None
    constant_lines: list[ConstantLineConfig] | None = None


class PlotGroupConfig(BaseModel):
    """Configuration for a group of plots that share a UI window and process."""

    id: str
    name: str
    plots: list[UiPlotConfig] = Field(default_factory=list)
    enabled: bool = True
    refresh_hz: float | None = None
    window_seconds: float | None = None
    max_points: int | None = None
    queue_size: int | None = Field(default=None, ge=1, le=64)
    display_points: int | None = None  # Points actually rendered in UI
    ingest_nth: int | None = None  # Subsample every Nth point on ingest
    debug_monitor: bool | None = None
    debug_monitor_refresh_hz: float | None = None
    debug_lag_warn_s: float | None = None
    debug_lag_critical_s: float | None = None
    debug_queue_warn_percent: float | None = None
    debug_dropped_warn: int | None = None
    debug_stale_warn_s: float | None = None
    debug_metrics_csv: bool | None = None
    debug_metrics_filename: str | None = None
    debug_metrics_directory: str | None = None


class UiConfig(BaseModel):
    enabled: bool = False
    endpoint: str | None = None
    topic_prefix: str = "data."
    refresh_hz: float = Field(default=30.0, gt=0.0, le=120.0)
    window_seconds: float = Field(default=30.0, gt=0.1, le=259200.0)  # Max 72h
    max_points: int = Field(default=10000, ge=100, le=500000)  # Support up to 500k points
    queue_size: int = Field(default=8, ge=1, le=64)  # IPC mailbox depth
    decimation: Literal["minmax", "raw", "lttb", "average", "nth"] = "minmax"
    display_points: int = Field(default=2000, ge=100, le=10000)  # Points actually rendered
    ingest_nth: int = Field(
        default=1, ge=1
    )  # Subsample every Nth point on ingest (1=no subsampling)
    debug_monitor: bool = False  # Launch debug monitor window in UI process
    debug_monitor_refresh_hz: float = Field(default=2.0, gt=0.0, le=30.0)
    debug_lag_warn_s: float = Field(default=1.0, gt=0.0, le=120.0)
    debug_lag_critical_s: float = Field(default=3.0, gt=0.0, le=120.0)
    debug_queue_warn_percent: float = Field(default=80.0, gt=0.0, le=100.0)
    debug_dropped_warn: int = Field(default=1, ge=0)
    debug_stale_warn_s: float = Field(default=3.0, gt=0.0, le=300.0)
    debug_metrics_csv: bool = True
    debug_metrics_filename: str = "ui_debug_metrics.csv"
    debug_metrics_directory: str | None = None
    plots: list[UiPlotConfig] = Field(default_factory=list)
    groups: list[PlotGroupConfig] = Field(default_factory=list)


class PluginsConfig(BaseModel):
    search_path: list[str] = Field(default_factory=list)
    global_plugins: list[GlobalPluginConfig] = Field(default_factory=list)


class DeviceReliabilityConfig(BaseModel):
    heartbeat_interval_s: float = Field(default=1.0, gt=0.05, le=30.0)
    progress_timeout_s: float = Field(default=30.0, gt=1.0, le=3600.0)
    max_consecutive_errors_before_restart: int = Field(default=5, ge=1, le=1000)
    restart_max_attempts: int = Field(default=5, ge=1, le=100)
    restart_window_s: float = Field(default=600.0, gt=1.0, le=86400.0)
    restart_delay_schedule_s: list[float] = Field(
        default_factory=lambda: [10.0, 20.0, 30.0, 45.0, 60.0]
    )

    @model_validator(mode="after")
    def validate_restart_schedule(self) -> "DeviceReliabilityConfig":
        if not self.restart_delay_schedule_s:
            raise ValueError("restart_delay_schedule_s must not be empty")
        cleaned: list[float] = []
        for raw in self.restart_delay_schedule_s:
            value = float(raw)
            if value <= 0:
                raise ValueError("restart_delay_schedule_s values must be > 0")
            cleaned.append(value)
        self.restart_delay_schedule_s = cleaned
        return self


class ReliabilityConfig(BaseModel):
    device: DeviceReliabilityConfig = Field(default_factory=DeviceReliabilityConfig)


class NotificationEventsConfig(BaseModel):
    acquisition_error: bool = True
    acquisition_halted: bool = True
    device_stopped_responding: bool = False
    device_unable_to_restart: bool = True


class SmtpNotificationConfig(BaseModel):
    host: str | None = DEFAULT_NOTIFICATION_SMTP_HOST
    port: int = Field(default=DEFAULT_NOTIFICATION_SMTP_PORT, ge=1, le=65535)
    use_starttls: bool = DEFAULT_NOTIFICATION_SMTP_USE_STARTTLS
    username: str | None = None
    password_env_var: str | None = None
    from_addr: str | None = DEFAULT_NOTIFICATION_FROM_ADDR
    timeout_s: float = Field(default=10.0, gt=0.1, le=120.0)

    @field_validator("host", "username", "password_env_var", "from_addr")
    @classmethod
    def normalize_optional_strings(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None


class NotificationsConfig(BaseModel):
    enabled: bool = False
    recipients: list[str] = Field(default_factory=list)
    cooldown_s: float = Field(default=1800.0, ge=0.0, le=86400.0)
    subject_prefix: str = "[LabDAQ]"
    smtp: SmtpNotificationConfig = Field(default_factory=SmtpNotificationConfig)
    events: NotificationEventsConfig = Field(default_factory=NotificationEventsConfig)

    @field_validator("recipients", mode="before")
    @classmethod
    def normalize_recipients(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            raw_items = re.split(r"[,\n;]+", value)
        elif isinstance(value, (list, tuple, set)):
            raw_items = [str(item) for item in value]
        else:
            raise ValueError(
                "recipients must be a list of email addresses or a comma-separated string"
            )

        normalized: list[str] = []
        seen: set[str] = set()
        for item in raw_items:
            email = str(item or "").strip()
            if not email or email in seen:
                continue
            normalized.append(email)
            seen.add(email)
        return normalized

    @field_validator("subject_prefix")
    @classmethod
    def normalize_subject_prefix(cls, value: str) -> str:
        normalized = str(value or "").strip()
        return normalized or "[LabDAQ]"

    @model_validator(mode="after")
    def validate_enabled_requirements(self) -> "NotificationsConfig":
        if not self.enabled:
            return self
        if not self.recipients:
            raise ValueError(
                "notifications.recipients must not be empty when notifications are enabled"
            )
        if not self.smtp.host:
            raise ValueError("notifications.smtp.host must be set when notifications are enabled")
        if not self.smtp.from_addr:
            raise ValueError(
                "notifications.smtp.from_addr must be set when notifications are enabled"
            )
        return self


class SystemConfig(BaseModel):
    devices: list[DeviceConfig]
    signals: list[SignalConfig]
    csv_sink: CsvSinkConfig = Field(default_factory=CsvSinkConfig)
    stream: StreamConfig = Field(default_factory=StreamConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    reliability: ReliabilityConfig = Field(default_factory=ReliabilityConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)

    @model_validator(mode="before")
    @classmethod
    def normalize_service_topology(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        csv_cfg = normalized.get("csv_sink")
        ui_cfg = normalized.get("ui")
        stream_cfg_raw = normalized.get("stream")
        csv_enabled = not isinstance(csv_cfg, dict) or bool(csv_cfg.get("enabled", True))
        ui_enabled = isinstance(ui_cfg, dict) and bool(ui_cfg.get("enabled", False))
        stream_cfg = dict(stream_cfg_raw) if isinstance(stream_cfg_raw, dict) else {}
        if csv_enabled or ui_enabled:
            stream_cfg["enabled"] = True
            if not str(stream_cfg.get("endpoint") or "").strip():
                stream_cfg["endpoint"] = "tcp://127.0.0.1:5556"
            if not str(stream_cfg.get("topic_prefix") or "").strip():
                stream_cfg["topic_prefix"] = "data."
        normalized["stream"] = stream_cfg
        return normalized

    @model_validator(mode="after")
    def validate_references(self) -> "SystemConfig":
        from src.plugins.registry import list_registered_plugins

        device_ids = [d.id for d in self.devices]
        device_id_set = set(device_ids)
        device_duplicates = [did for did, count in Counter(device_ids).items() if count > 1]
        if device_duplicates:
            duplicate_set = ", ".join(sorted(device_duplicates))
            msg = f"Duplicate device IDs found: {duplicate_set}"
            raise ValueError(msg)

        for signal in self.signals:
            if signal.device not in device_id_set:
                msg = f"Signal {signal.id} references unknown device {signal.device}"
                raise ValueError(msg)

        signal_ids = [s.id for s in self.signals]
        signal_duplicates = [sid for sid, count in Counter(signal_ids).items() if count > 1]
        if signal_duplicates:
            duplicate_set = ", ".join(sorted(signal_duplicates))
            msg = f"Duplicate signal IDs found: {duplicate_set}"
            raise ValueError(msg)

        # Channel duplicate check - allow multiple signals per channel if they have different readouts
        # This is needed for devices like LakeShore that can read Temperature + Sensor Units from same channel
        # Group signals by (device, channel)
        from collections import defaultdict

        channel_signals: dict[tuple[str, str], list] = defaultdict(list)
        for sig in self.signals:
            key = (sig.device, sig.channel)
            readout = sig.read.options.get("readout", sig.read.options.get("units", "default"))
            channel_signals[key].append((sig.id, readout))

        # Check for true duplicates (same device, channel, AND readout)
        for (device, channel), signal_list in channel_signals.items():
            readouts = [r for (_, r) in signal_list]
            readout_counts = Counter(readouts)
            duplicate_readouts = [r for r, count in readout_counts.items() if count > 1]
            if duplicate_readouts:
                sigs = [s for (s, r) in signal_list if r in duplicate_readouts]
                msg = f"Device {device} channel {channel} has duplicate readouts: signals {sigs}"
                raise ValueError(msg)

        available_plugins = set(list_registered_plugins(self.plugins.search_path))
        missing_plugin_types = sorted(
            {
                plugin_cfg.type
                for plugin_cfg in self.plugins.global_plugins
                if str(plugin_cfg.type).strip() and plugin_cfg.type not in available_plugins
            }
        )
        if missing_plugin_types:
            missing_list = ", ".join(missing_plugin_types)
            raise ValueError(
                f"Configuration references plugin type(s) that are not currently loaded: {missing_list}"
            )

        if self.ui.plots:
            known_signals = {sig.id for sig in self.signals}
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
        config_path = Path(path)
        with open(config_path, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
        plugins_cfg = raw.get("plugins") if isinstance(raw, dict) else None
        if isinstance(plugins_cfg, dict):
            search_path = plugins_cfg.get("search_path")
            if isinstance(search_path, list):
                plugins_cfg["search_path"] = [
                    str((config_path.parent / str(item)).resolve())
                    if str(item).strip() and not Path(str(item)).expanduser().is_absolute()
                    else str(Path(str(item)).expanduser())
                    for item in search_path
                    if str(item).strip()
                ]
        return SystemConfig.model_validate(raw)
