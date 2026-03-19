from __future__ import annotations

import pytest

from src.core.services.acquisition.runtime import AcquisitionOrchestrator
from src.core.services.acquisition.runtime.bus import LocalBus
from src.core.config.models import (
    CsvSinkConfig,
    DeviceConfig,
    GlobalPluginConfig,
    GlobalPluginOutputConfig,
    PluginsConfig,
    SignalConfig,
    SignalReadConfig,
    SystemConfig,
    UiConfig,
)


def _make_orchestrator() -> AcquisitionOrchestrator:
    cfg = SystemConfig(
        devices=[
            DeviceConfig(id="dev1", resource="mock", driver="mock_dmm6500"),
        ],
        signals=[
            SignalConfig(
                id="sig_a",
                device="dev1",
                channel="ch1",
                unit="",
                read=SignalReadConfig(mode="single", rate_hz=1.0, batch_size=1, options={}),
            ),
        ],
        csv_sink=CsvSinkConfig(enabled=False),
        ui=UiConfig(enabled=False),
        plugins=PluginsConfig(global_plugins=[]),
    )
    return AcquisitionOrchestrator(cfg, LocalBus())


def test_resolve_plugin_policy_defaults_to_process_all() -> None:
    plugin = GlobalPluginConfig(
        id="scatter_plugin",
        type="voltage_current_scatter",
        inputs=["sig_a", "sig_a"],
        outputs=[GlobalPluginOutputConfig(id="scatter_out", kind="scatter")],
        params={},
    )
    orchestrator = _make_orchestrator()

    assert orchestrator._resolve_plugin_policy(plugin) == "process_all"


def test_resolve_plugin_policy_honors_latest_only() -> None:
    plugin = GlobalPluginConfig(
        id="scatter_plugin",
        type="voltage_current_scatter",
        inputs=["sig_a", "sig_a"],
        outputs=[GlobalPluginOutputConfig(id="scatter_out", kind="scatter")],
        params={"policy": "latest_only"},
    )
    orchestrator = _make_orchestrator()

    assert orchestrator._resolve_plugin_policy(plugin) == "latest_only"


def test_resolve_plugin_policy_rejects_unknown_values() -> None:
    plugin = GlobalPluginConfig(
        id="scatter_plugin",
        type="voltage_current_scatter",
        inputs=["sig_a", "sig_a"],
        outputs=[GlobalPluginOutputConfig(id="scatter_out", kind="scatter")],
        params={"policy": "foo"},
    )
    orchestrator = _make_orchestrator()

    assert orchestrator._resolve_plugin_policy(plugin) == "process_all"


def test_start_fails_when_publisher_attach_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FailingPublisher:
        def attach(self, _bus) -> None:
            raise RuntimeError("boom")

    orchestrator = _make_orchestrator()
    orchestrator = AcquisitionOrchestrator(
        orchestrator.config,
        LocalBus(),
        publishers=[_FailingPublisher()],
    )
    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.orchestrator.discover_devices",
        lambda *_args, **_kwargs: {},
    )

    with pytest.raises(RuntimeError, match="publisher_attach_failed:boom"):
        orchestrator.start()
