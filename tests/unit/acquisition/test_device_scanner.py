from __future__ import annotations

from src.core.services.acquisition.runtime.scanner import DeviceScanner


class _FakeResourceManager:
    def __init__(self, resources):
        self.resources = list(resources)
        self.closed = False

    def list_resources(self):
        return tuple(self.resources)

    def close(self):
        self.closed = True


def test_list_resources_uses_fresh_resource_manager_each_call(monkeypatch) -> None:
    created_managers: list[_FakeResourceManager] = []
    resource_sets = [
        ["USB0::1::INSTR"],
        ["USB0::2::INSTR"],
    ]

    def _factory():
        manager = _FakeResourceManager(resource_sets[len(created_managers)])
        created_managers.append(manager)
        return manager

    monkeypatch.setattr(DeviceScanner, "_create_resource_manager", staticmethod(_factory))

    scanner = DeviceScanner()

    assert scanner.list_resources() == ["USB0::1::INSTR"]
    assert scanner.list_resources() == ["USB0::2::INSTR"]
    assert len(created_managers) == 2
    assert all(manager.closed for manager in created_managers)
