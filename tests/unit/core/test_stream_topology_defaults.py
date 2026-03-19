from __future__ import annotations

from src.core.config.models import SystemConfig


def _minimal_config(*, csv_enabled: bool = True, ui_enabled: bool = False) -> dict:
    return {
        "devices": [{"id": "dev1", "resource": "mock", "driver_hint": "mock_dmm6500"}],
        "signals": [{"id": "sig1", "device": "dev1", "channel": "ch1", "unit": "V"}],
        "csv_sink": {"enabled": csv_enabled, "directory": "data"},
        "ui": {"enabled": ui_enabled},
    }


def test_stream_is_auto_enabled_when_recorder_is_enabled() -> None:
    cfg = SystemConfig.model_validate(_minimal_config(csv_enabled=True, ui_enabled=False))

    assert cfg.csv_sink.enabled is True
    assert cfg.stream.enabled is True
    assert cfg.stream.endpoint == "tcp://127.0.0.1:5556"


def test_stream_is_auto_enabled_when_live_plot_is_enabled() -> None:
    cfg = SystemConfig.model_validate(_minimal_config(csv_enabled=False, ui_enabled=True))

    assert cfg.ui.enabled is True
    assert cfg.stream.enabled is True


def test_stream_stays_disabled_when_no_external_consumers_are_enabled() -> None:
    cfg = SystemConfig.model_validate(_minimal_config(csv_enabled=False, ui_enabled=False))

    assert cfg.stream.enabled is False
