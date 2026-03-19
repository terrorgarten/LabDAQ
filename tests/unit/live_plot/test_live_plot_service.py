from __future__ import annotations

import pytest

from src.core.config.models import (
    CsvSinkConfig,
    DeviceConfig,
    PlotGroupConfig,
    PluginsConfig,
    SignalConfig,
    SignalReadConfig,
    StreamConfig,
    SystemConfig,
    UiConfig,
    UiCurveConfig,
    UiPlotConfig,
)
from src.core.services.live_plot.service import build_live_plot_runtime


def _base_config(ui: UiConfig) -> SystemConfig:
    return SystemConfig(
        devices=[DeviceConfig(id="dev1", resource="mock", driver_hint="mock_dmm6500")],
        signals=[
            SignalConfig(
                id="sig_a",
                device="dev1",
                channel="ch1",
                unit="V",
                read=SignalReadConfig(),
            ),
            SignalConfig(
                id="sig_b",
                device="dev1",
                channel="ch2",
                unit="A",
                read=SignalReadConfig(),
            ),
        ],
        csv_sink=CsvSinkConfig(enabled=False, directory="records"),
        stream=StreamConfig(enabled=True, endpoint="tcp://127.0.0.1:5556"),
        ui=ui,
        plugins=PluginsConfig(global_plugins=[]),
    )


def test_build_live_plot_runtime_inherits_stream_endpoint_for_default_window() -> None:
    config = _base_config(
        UiConfig(
            enabled=True,
            plots=[UiPlotConfig(curves=[UiCurveConfig(signal_id="sig_a")])],
        )
    )

    ui_cfg, signal_ids, title = build_live_plot_runtime(config)

    assert ui_cfg.endpoint == "tcp://127.0.0.1:5556"
    assert ui_cfg.debug_metrics_directory == "records"
    assert signal_ids == ["sig_a", "sig_b"]
    assert title == "LabDAQ Live Plot"


def test_build_live_plot_runtime_applies_group_overrides_and_filters_unknown_signals() -> None:
    config = _base_config(
        UiConfig(
            enabled=True,
            groups=[
                PlotGroupConfig(
                    id="device-a",
                    name="Device A",
                    refresh_hz=5.0,
                    queue_size=7,
                    plots=[
                        UiPlotConfig(
                            curves=[
                                UiCurveConfig(signal_id="sig_b"),
                                UiCurveConfig(signal_id="missing"),
                            ]
                        )
                    ],
                )
            ],
        )
    )

    ui_cfg, signal_ids, title = build_live_plot_runtime(config, group_id="device-a")

    assert ui_cfg.endpoint == "tcp://127.0.0.1:5556"
    assert ui_cfg.refresh_hz == 5.0
    assert ui_cfg.queue_size == 7
    assert signal_ids == ["sig_b"]
    assert title == "Device A"


def test_build_live_plot_runtime_requires_group_id_when_groups_are_configured() -> None:
    config = _base_config(
        UiConfig(
            enabled=True,
            groups=[
                PlotGroupConfig(
                    id="device-a",
                    name="Device A",
                    plots=[UiPlotConfig(curves=[UiCurveConfig(signal_id="sig_a")])],
                )
            ],
        )
    )

    with pytest.raises(ValueError, match="group_id is required"):
        build_live_plot_runtime(config)
