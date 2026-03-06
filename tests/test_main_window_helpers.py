from types import SimpleNamespace

from src.ui.main_window_helpers import (
    _build_default_device_id,
    _build_scanned_device_entries,
    map_start_error,
)


def test_build_default_device_id_tcpip_uses_last_two_ip_bytes() -> None:
    used_ids: set[str] = set()
    device_id = _build_default_device_id(
        "dmm6500",
        "TCPIP0::192.168.1.12::inst0::INSTR",
        used_ids,
    )
    assert device_id == "DMM6500_TCPIP:1.12"


def test_build_default_device_id_gpib_uses_bus_and_device_address() -> None:
    used_ids: set[str] = set()
    device_id = _build_default_device_id(
        "dmm6500",
        "GPIB1::12::INSTR",
        used_ids,
    )
    assert device_id == "DMM6500_GPIB:1:12"


def test_build_default_device_id_enforces_uniqueness_suffix() -> None:
    used_ids: set[str] = set()
    first = _build_default_device_id("dmm6500", "GPIB1::12::INSTR", used_ids)
    second = _build_default_device_id("dmm6500", "GPIB1::12::INSTR", used_ids)
    assert first == "DMM6500_GPIB:1:12"
    assert second == "DMM6500_GPIB:1:12-2"


def test_build_scanned_device_entries_for_resources() -> None:
    devices = _build_scanned_device_entries([], resources=["GPIB1::12::INSTR"])
    assert devices == [
        {
            "id": "UNKNOWN_GPIB:1:12",
            "resource": "GPIB1::12::INSTR",
            "driver": "unknown",
        }
    ]


def test_build_scanned_device_entries_for_detected_device() -> None:
    scanned = [
        SimpleNamespace(
            resource="MOCK_DMM6500::SIM",
            driver_name="UnknownDriverClass",
            driver_hint="unknown",
        )
    ]
    devices = _build_scanned_device_entries(scanned)
    assert len(devices) == 1
    assert devices[0]["resource"] == "MOCK_DMM6500::SIM"


def test_map_start_error_timeout_uses_delayed_start_presentation() -> None:
    presentation = map_start_error("start_ack_timeout")
    assert presentation.title == "Acquisition Startup Delayed"
    assert "did not acknowledge" in presentation.message
