from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from src.core.services.acquisition.runtime import run_startup_preflight
from src.core.config.models import SystemConfig
from src.core.models import ReadMode, SampleChunk


@dataclass
class _FakeResourceManager:
    closed: bool = False

    def close(self) -> None:
        self.closed = True


class _FakeDriver:
    def __init__(self) -> None:
        self._started = False
        self.start_calls = 0
        self.read_calls = 0

    def configure_device(self, _settings) -> None:
        return

    def configure_channels(self, _settings) -> None:
        return

    def start_acquisition(self) -> None:
        self.start_calls += 1
        self._started = True

    def read(self):
        self.read_calls += 1
        return {
            "ch1": SampleChunk(
                signal_id="",
                t0=1.0,
                dt=None,
                values=np.array([1.0], dtype=float),
                mode=ReadMode.SINGLE,
                meta={},
            )
        }

    def stop_acquisition(self) -> None:
        self._started = False

    def shutdown(self) -> None:
        self._started = False


def _build_config(
    *,
    session_backend: str,
    resource: str,
    driver: str = "mock_dmm6500",
    driver_hint: str | None = None,
) -> SystemConfig:
    device_entry: dict[str, object] = {
        "id": "dev1",
        "resource": resource,
        "driver": driver,
        "session_backend": session_backend,
        "options": {},
    }
    if driver_hint is not None:
        device_entry["driver_hint"] = driver_hint
    return SystemConfig.model_validate(
        {
            "devices": [device_entry],
            "signals": [
                {
                    "id": "sig1",
                    "device": "dev1",
                    "channel": "ch1",
                    "unit": "",
                    "read": {
                        "mode": "single",
                        "rate_hz": 1.0,
                        "batch_size": 1,
                        "options": {"nplc": 0.01},
                    },
                    "plugins": [],
                }
            ],
        }
    )


def test_run_startup_preflight_mock_only_skips_resource_manager(monkeypatch) -> None:
    config = _build_config(session_backend="mock", resource="MOCK_DMM6500::SIM")
    fake_driver = _FakeDriver()

    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.load_system_config",
        lambda _path: config,
    )
    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.pyvisa.ResourceManager",
        lambda: (_ for _ in ()).throw(AssertionError("ResourceManager should not be created")),
    )

    def _discover(resource_manager, _device_configs):
        assert resource_manager is None
        return {"dev1": fake_driver}

    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.discover_devices",
        _discover,
    )

    result = run_startup_preflight("dummy.yaml")
    assert result.passed is True


def test_run_startup_preflight_auto_mock_hint_skips_resource_manager(monkeypatch) -> None:
    config = _build_config(session_backend="auto", resource="TCPIP0::192.168.1.10::INSTR")
    fake_driver = _FakeDriver()

    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.load_system_config",
        lambda _path: config,
    )
    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.pyvisa.ResourceManager",
        lambda: (_ for _ in ()).throw(AssertionError("ResourceManager should not be created")),
    )

    def _discover(resource_manager, _device_configs):
        assert resource_manager is None
        return {"dev1": fake_driver}

    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.discover_devices",
        _discover,
    )

    result = run_startup_preflight("dummy.yaml")
    assert result.passed is True


def test_run_startup_preflight_visa_path_uses_resource_manager(monkeypatch) -> None:
    config = _build_config(session_backend="visa", resource="TCPIP0::192.168.1.10::INSTR")
    fake_driver = _FakeDriver()
    fake_rm = _FakeResourceManager()

    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.load_system_config",
        lambda _path: config,
    )
    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.pyvisa.ResourceManager",
        lambda: fake_rm,
    )

    def _discover(resource_manager, _device_configs):
        assert resource_manager is fake_rm
        return {"dev1": fake_driver}

    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.discover_devices",
        _discover,
    )

    result = run_startup_preflight("dummy.yaml")
    assert result.passed is True
    assert fake_rm.closed is True


def test_run_startup_preflight_uses_passive_probe_for_34970_devices(monkeypatch) -> None:
    config = _build_config(
        session_backend="visa",
        resource="GPIB0::9::INSTR",
        driver="agilent34970a",
        driver_hint="agilent34970a",
    )
    fake_driver = _FakeDriver()
    fake_rm = _FakeResourceManager()

    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.load_system_config",
        lambda _path: config,
    )
    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.pyvisa.ResourceManager",
        lambda: fake_rm,
    )
    monkeypatch.setattr(
        "src.core.services.acquisition.runtime.startup_preflight.discover_devices",
        lambda _resource_manager, _device_configs: {"dev1": fake_driver},
    )

    result = run_startup_preflight("dummy.yaml")
    assert result.passed is True
    assert fake_driver.start_calls == 0
    assert fake_driver.read_calls == 0
