from __future__ import annotations

from src.core.acquisition.discovery import build_channel_settings
from src.core.config.models import SystemConfig


def _config_with_signal(*, signal_channel: str, option_channel: str | None) -> SystemConfig:
    options = {"mode": "DCV"}
    if option_channel is not None:
        options["channel"] = option_channel

    return SystemConfig.model_validate(
        {
            "devices": [
                {
                    "id": "daq",
                    "resource": "MOCK_DMM6500::SIM",
                    "driver": "mock_dmm6500",
                    "session_backend": "mock",
                    "options": {},
                }
            ],
            "signals": [
                {
                    "id": "sig",
                    "device": "daq",
                    "channel": signal_channel,
                    "unit": "",
                    "read": {
                        "mode": "single",
                        "rate_hz": 1.0,
                        "batch_size": 1,
                        "options": options,
                    },
                    "plugins": [],
                }
            ],
        }
    )


def test_build_channel_settings_prefers_read_options_channel_when_present() -> None:
    cfg = _config_with_signal(signal_channel="sig_alias", option_channel="101")
    settings = build_channel_settings(cfg.signals)
    assert "101" in settings["daq"]


def test_build_channel_settings_falls_back_to_signal_channel_when_option_missing() -> None:
    cfg = _config_with_signal(signal_channel="ch1", option_channel=None)
    settings = build_channel_settings(cfg.signals)
    assert "ch1" in settings["daq"]
