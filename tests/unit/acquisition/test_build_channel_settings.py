from __future__ import annotations

from src.core.services.acquisition.runtime import build_channel_settings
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
    assert "sig" in settings["daq"]
    assert settings["daq"]["sig"].options["channel"] == "101"


def test_build_channel_settings_falls_back_to_signal_channel_when_option_missing() -> None:
    cfg = _config_with_signal(signal_channel="ch1", option_channel=None)
    settings = build_channel_settings(cfg.signals)
    assert "sig" in settings["daq"]
    assert settings["daq"]["sig"].options["channel"] == "ch1"


def test_build_channel_settings_allows_multiple_signals_on_same_physical_channel() -> None:
    cfg = SystemConfig.model_validate(
        {
            "devices": [
                {
                    "id": "ls224",
                    "resource": "TCPIP::127.0.0.1::7777::SOCKET",
                    "driver": "lakeshore224",
                    "session_backend": "mock",
                    "options": {},
                }
            ],
            "signals": [
                {
                    "id": "raw_A",
                    "device": "ls224",
                    "channel": "raw_A",
                    "unit": "",
                    "read": {
                        "mode": "single",
                        "rate_hz": 1.0,
                        "batch_size": 1,
                        "options": {"channel": "A", "readout": "sensor_units"},
                    },
                },
                {
                    "id": "temp_A",
                    "device": "ls224",
                    "channel": "temp_A",
                    "unit": "K",
                    "read": {
                        "mode": "single",
                        "rate_hz": 1.0,
                        "batch_size": 1,
                        "options": {
                            "channel": "A",
                            "readout": "temperature_K",
                            "use_existing_curve": True,
                        },
                    },
                },
            ],
        }
    )

    settings = build_channel_settings(cfg.signals)

    assert set(settings["ls224"].keys()) == {"raw_A", "temp_A"}
    assert settings["ls224"]["raw_A"].options["channel"] == "A"
    assert settings["ls224"]["temp_A"].options["channel"] == "A"
