from __future__ import annotations

from pathlib import Path

import pytest
from src.core.config.loader import load_system_config


def test_load_system_config(tmp_path: Path) -> None:
    content = """
    devices:
      - id: dev1
        resource: TCPIP0::1::INSTR
    signals:
      - id: sig1
        device: dev1
        channel: ch1
        unit: V
        read:
          mode: single
          rate_hz: 1
    csv_sink:
      enabled: true
      directory: data
    ui:
      enabled: false
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    cfg = load_system_config(file_path)
    assert cfg.devices[0].id == "dev1"
    assert cfg.signals[0].device == "dev1"
    assert cfg.ui.queue_size == 8


def test_notifications_default_to_cern_anonymous_smtp(tmp_path: Path) -> None:
    content = """
    devices:
      - id: dev1
        resource: TCPIP0::1::INSTR
    signals:
      - id: sig1
        device: dev1
        channel: ch1
        unit: V
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    cfg = load_system_config(file_path)
    assert cfg.notifications.enabled is False
    assert cfg.notifications.recipients == []
    assert cfg.notifications.smtp.host == "cernmx.cern.ch"
    assert cfg.notifications.smtp.port == 25
    assert cfg.notifications.smtp.use_starttls is False
    assert cfg.notifications.smtp.username is None
    assert cfg.notifications.smtp.from_addr == "yourservice-noreply@cern.ch"


def test_signal_references_unknown_device(tmp_path: Path) -> None:
    content = """
    devices: []
    signals:
      - id: sig1
        device: missing
        channel: ch1
        unit: V
    csv_sink:
      enabled: true
      directory: data
    ui:
      enabled: false
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match="unknown device"):
        load_system_config(file_path)


def test_duplicate_signal_ids(tmp_path: Path) -> None:
    content = """
    devices:
      - id: dev1
        resource: TCPIP0::1::INSTR
    signals:
      - id: sig1
        device: dev1
        channel: ch1
        unit: V
      - id: sig1
        device: dev1
        channel: ch2
        unit: V
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError):
        load_system_config(file_path)


def test_duplicate_device_channel_pair(tmp_path: Path) -> None:
    content = """
    devices:
      - id: dev1
        resource: TCPIP0::1::INSTR
    signals:
      - id: sig1
        device: dev1
        channel: ch1
        unit: V
      - id: sig2
        device: dev1
        channel: ch1
        unit: V
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError):
        load_system_config(file_path)


def test_ui_can_reference_plugin_outputs(tmp_path: Path) -> None:
    """Test that UI signals can reference plugin output signals."""
    content = """
    devices:
      - id: dev1
        resource: TCPIP0::1::INSTR
    signals:
      - id: raw_signal
        device: dev1
        channel: ch1
        unit: V
        read:
          mode: single
          rate_hz: 1
    plugins:
      global_plugins:
        - id: test_plugin
          type: scale
          inputs: [raw_signal]
          outputs:
            - id: scaled_signal
              kind: time_series
          params:
            scale: 2.0
    csv_sink:
      enabled: false
    ui:
      enabled: true
      plots:
        - title: "Demo"
          curves:
            - signal_id: raw_signal
              label: "Raw"
            - signal_id: scaled_signal
              label: "Scaled (from plugin)"
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    cfg = load_system_config(file_path)
    assert cfg.ui.plots[0].curves[0].signal_id == "raw_signal"
    assert cfg.ui.plots[0].curves[1].signal_id == "scaled_signal"
    assert len(cfg.plugins.global_plugins) == 1
    assert cfg.plugins.global_plugins[0].outputs[0].id == "scaled_signal"


def test_ui_debug_monitor_fields_load(tmp_path: Path) -> None:
    content = """
    devices:
      - id: dev1
        resource: TCPIP0::1::INSTR
    signals:
      - id: sig1
        device: dev1
        channel: ch1
        unit: V
    ui:
      enabled: true
      debug_monitor: true
      debug_monitor_refresh_hz: 4.0
      debug_lag_warn_s: 0.8
      debug_lag_critical_s: 2.5
      debug_queue_warn_percent: 70
      debug_dropped_warn: 5
      debug_stale_warn_s: 4.0
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    cfg = load_system_config(file_path)
    assert cfg.ui.debug_monitor is True
    assert cfg.ui.debug_monitor_refresh_hz == 4.0
    assert cfg.ui.debug_lag_warn_s == 0.8
    assert cfg.ui.debug_lag_critical_s == 2.5
    assert cfg.ui.debug_queue_warn_percent == 70
    assert cfg.ui.debug_dropped_warn == 5
    assert cfg.ui.debug_stale_warn_s == 4.0


def test_plugin_search_path_is_resolved_relative_to_config_file(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    content = f"""
    devices:
      - id: dev1
        resource: TCPIP0::1::INSTR
    signals:
      - id: sig1
        device: dev1
        channel: ch1
        unit: V
    plugins:
      search_path:
        - {plugin_dir.name}
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    cfg = load_system_config(file_path)

    assert cfg.plugins.search_path == [str(plugin_dir.resolve())]


def test_config_rejects_missing_plugin_type(tmp_path: Path) -> None:
    content = """
    devices:
      - id: dev1
        resource: TCPIP0::1::INSTR
    signals:
      - id: raw_signal
        device: dev1
        channel: ch1
        unit: V
    plugins:
      global_plugins:
        - id: missing_plugin
          type: definitely_not_loaded
          inputs: [raw_signal]
          outputs:
            - id: derived_signal
          params: {}
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match="not currently loaded"):
        load_system_config(file_path)


def test_notifications_fields_load(tmp_path: Path) -> None:
    content = """
    devices:
      - id: dev1
        resource: TCPIP0::1::INSTR
    signals:
      - id: sig1
        device: dev1
        channel: ch1
        unit: V
    notifications:
      enabled: true
      recipients:
        - expert1@cern.ch
        - expert2@cern.ch
      cooldown_s: 120
      subject_prefix: "[Bench-17]"
      events:
        acquisition_error: true
        acquisition_halted: true
        device_stopped_responding: false
        device_unable_to_restart: true
      smtp:
        host: smtp-relay.cern.ch
        port: 2525
        use_starttls: false
        username: daq-service
        password_env_var: LABDAQ_SMTP_PASSWORD
        from_addr: labdaq-bench@cern.ch
        timeout_s: 6
    """
    file_path = tmp_path / "config.yaml"
    file_path.write_text(content, encoding="utf-8")

    cfg = load_system_config(file_path)
    assert cfg.notifications.enabled is True
    assert cfg.notifications.recipients == ["expert1@cern.ch", "expert2@cern.ch"]
    assert cfg.notifications.cooldown_s == 120
    assert cfg.notifications.subject_prefix == "[Bench-17]"
    assert cfg.notifications.events.acquisition_halted is True
    assert cfg.notifications.events.device_stopped_responding is False
    assert cfg.notifications.smtp.host == "smtp-relay.cern.ch"
    assert cfg.notifications.smtp.port == 2525
    assert cfg.notifications.smtp.use_starttls is False
    assert cfg.notifications.smtp.password_env_var == "LABDAQ_SMTP_PASSWORD"
