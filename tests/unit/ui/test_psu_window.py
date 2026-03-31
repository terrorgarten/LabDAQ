from __future__ import annotations

from typing import Any

import pytest
from src.core.services.common.protocol import (
    COMMAND_PSU_CONTROL,
    COMMAND_STATUS,
    COMMAND_STOP_PSU,
    COMMAND_TEST_PSU_CONNECTION,
)


def _active_status(*, control_state: str = "tracking", output_enabled: bool = False) -> dict[str, Any]:
    return {
        "services": [
            {
                "identity": {"kind": "psu", "instance_id": "psu-main", "display_name": "PSU"},
                "state": "running",
                "status": {
                    "control_state": control_state,
                    "target_current_a": 2.5,
                    "ramp_rate_a_per_s": 0.5,
                    "output_enabled": output_enabled,
                    "max_output_current_a": 5.0,
                },
            }
        ]
    }


@pytest.fixture(scope="session")
def qapp() -> Any:
    QtWidgets = pytest.importorskip("PyQt5.QtWidgets")
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture()
def window(
    monkeypatch: pytest.MonkeyPatch,
    qapp: Any,
) -> tuple[Any, list[tuple[str, dict[str, Any] | None, float | None]]]:
    pytest.importorskip("PyQt5.QtWidgets")
    from src.ui.psu_window import PsuControlWindow

    _ = qapp
    calls: list[tuple[str, dict[str, Any] | None, float | None]] = []
    state: dict[str, Any] = {"status": {}}

    def _fake_send(command: str, payload: dict[str, Any] | None = None, timeout_s: float | None = None) -> dict[str, Any]:
        calls.append((command, payload, timeout_s))
        if command == COMMAND_STATUS:
            return {"ok": True, "status": state["status"]}
        if command == COMMAND_PSU_CONTROL:
            return {"ok": True, "status": state["status"]}
        if command == COMMAND_STOP_PSU:
            state["status"] = {}
            return {"ok": True, "status": state["status"]}
        return {"ok": False, "error": f"unexpected_command:{command}", "status": state["status"]}

    monkeypatch.setattr("src.ui.psu_window.send_supervisor_command", _fake_send)

    dlg = PsuControlWindow(parent=None)
    dlg._poll_timer.stop()
    state["status"] = _active_status()
    dlg._last_status = state["status"]
    dlg._apply_status(state["status"])
    return dlg, calls


def _last_control_payload(calls: list[tuple[str, dict[str, Any] | None, float | None]]) -> dict[str, Any]:
    for command, payload, _ in reversed(calls):
        if command == COMMAND_PSU_CONTROL and isinstance(payload, dict):
            return payload
    raise AssertionError("No psu_control command recorded")


def test_apply_live_update_sends_update_command(window: tuple[Any, list[tuple[str, dict[str, Any] | None, float | None]]]) -> None:
    dlg, calls = window
    dlg.monitor_setpoint_spin.setValue(3.4)
    dlg.monitor_rate_spin.setValue(0.9)
    dlg._syncing_output_checkbox = True
    dlg.output_enabled_checkbox.setChecked(True)
    dlg._syncing_output_checkbox = False

    dlg.apply_live_update()

    payload = _last_control_payload(calls)
    assert payload["action"] == "update"
    assert payload["payload"]["target_current_a"] == pytest.approx(3.4)
    assert payload["payload"]["ramp_rate_a_per_s"] == pytest.approx(0.9)
    assert payload["payload"]["output_enabled"] is True


def test_hold_resume_output_and_end_send_expected_commands(
    window: tuple[Any, list[tuple[str, dict[str, Any] | None, float | None]]],
) -> None:
    dlg, calls = window

    dlg.hold_loop()
    assert _last_control_payload(calls)["action"] == "hold"

    dlg.resume_loop()
    assert _last_control_payload(calls)["action"] == "resume"

    dlg._on_output_enabled_toggled(True)
    output_payload = _last_control_payload(calls)
    assert output_payload["action"] == "set_output"
    assert output_payload["payload"]["output_enabled"] is True

    before_end = len(calls)
    dlg.end_session()
    assert len(calls) == before_end + 1
    assert calls[-1][0] == COMMAND_STOP_PSU


def test_connect_uses_adaptive_supervisor_timeout_for_sm15(
    window: tuple[Any, list[tuple[str, dict[str, Any] | None, float | None]]],
) -> None:
    dlg, calls = window
    dlg.device_type_combo.setCurrentIndex(dlg.device_type_combo.findData("sm15"))
    dlg.device_address_edit.setText("192.168.0.50")
    dlg.device_port_spin.setValue(8462)
    dlg.device_timeout_spin.setValue(4.0)

    dlg.connect_device()

    command, _, timeout_s = calls[-1]
    assert command == COMMAND_TEST_PSU_CONNECTION
    assert timeout_s == pytest.approx(34.0)


def test_refresh_signal_choices_uses_plugin_outputs_without_simulated_entry(
    monkeypatch: pytest.MonkeyPatch,
    qapp: Any,
) -> None:
    pytest.importorskip("PyQt5.QtWidgets")
    from src.ui.psu_window import PsuControlWindow

    _ = qapp

    def _fake_send(command: str, payload: dict[str, Any] | None = None, timeout_s: float | None = None) -> dict[str, Any]:
        _ = payload, timeout_s
        if command == COMMAND_STATUS:
            return {"ok": True, "status": {}}
        return {"ok": True, "status": {}}

    monkeypatch.setattr("src.ui.psu_window.send_supervisor_command", _fake_send)

    dlg = PsuControlWindow(parent=None)
    dlg._poll_timer.stop()
    monkeypatch.setattr(dlg, "_discover_signal_ids", lambda: ["current", "raw_voltage"])
    dlg.refresh_signal_choices()

    values = [dlg.input_signal_combo.itemData(index) for index in range(dlg.input_signal_combo.count())]
    assert values == ["current", "raw_voltage"]


def test_build_session_payload_requires_feedback_signal(
    monkeypatch: pytest.MonkeyPatch,
    qapp: Any,
) -> None:
    pytest.importorskip("PyQt5.QtWidgets")
    from src.ui.psu_window import PsuControlWindow

    _ = qapp

    def _fake_send(command: str, payload: dict[str, Any] | None = None, timeout_s: float | None = None) -> dict[str, Any]:
        _ = command, payload, timeout_s
        return {"ok": True, "status": {}}

    monkeypatch.setattr("src.ui.psu_window.send_supervisor_command", _fake_send)

    dlg = PsuControlWindow(parent=None)
    dlg._poll_timer.stop()
    dlg.input_signal_combo.clear()

    with pytest.raises(ValueError, match="Select a feedback signal"):
        dlg._build_session_payload()


def test_show_probe_comm_log_renders_entries_on_failure(
    window: tuple[Any, list[tuple[str, dict[str, Any] | None, float | None]]],
) -> None:
    dlg, _ = window

    response = {
        "ok": False,
        "device_status": {
            "devices": [
                {
                    "device_id": "psu-1",
                    "status": {
                        "comm_log": [
                            "12:00:00 INFO connect resource=TCPIP0::192.168.1.124::8462::SOCKET",
                            "12:00:01 TX *IDN?",
                            "12:00:01 RX DELTA,SM15K,12345,1.0",
                            "12:00:03 ERR query_failed: VI_ERROR_TMO (-1073807339)",
                        ]
                    },
                }
            ]
        },
    }

    dlg._show_probe_comm_log(response)

    text = dlg.comm_log_text.toPlainText()
    assert "TX *IDN?" in text
    assert "ERR query_failed: VI_ERROR_TMO" in text
    assert dlg.comm_log_group.isChecked() is True


def test_extract_connection_error_detail_includes_probe_comm_log_tail(
    window: tuple[Any, list[tuple[str, dict[str, Any] | None, float | None]]],
) -> None:
    dlg, _ = window

    response = {
        "ok": False,
        "error": "psu_connection_failed:Timed out while communicating with 192.168.1.124:8462.",
        "device_status": {
            "message": "psu-1: Timed out while communicating with 192.168.1.124:8462.",
            "devices": [
                {
                    "device_id": "psu-1",
                    "ok": False,
                    "message": "Timed out while communicating with 192.168.1.124:8462.",
                    "status": {
                        "comm_log": [
                            "12:00:00 INFO connect resource=TCPIP0::192.168.1.124::8462::SOCKET",
                            "12:00:01 TX *IDN?",
                            "12:00:01 RX DELTA,SM15K,12345,1.0",
                            "12:00:03 ERR query_failed: VI_ERROR_TMO (-1073807339)",
                        ]
                    },
                }
            ],
        },
    }

    detail = dlg._extract_connection_error_detail(response)

    assert "psu-1: Timed out while communicating with 192.168.1.124:8462." in detail
    assert "Last SCPI:" in detail
    assert "TX *IDN?" in detail
    assert "ERR query_failed: VI_ERROR_TMO" in detail


def test_apply_status_appends_live_ramp_comm_log_entries(
    window: tuple[Any, list[tuple[str, dict[str, Any] | None, float | None]]],
) -> None:
    dlg, _ = window

    status = {
        "services": [
            {
                "identity": {"kind": "psu", "instance_id": "psu-main", "display_name": "PSU"},
                "state": "running",
                "status": {
                    "control_state": "tracking",
                    "target_current_a": 2.0,
                    "ramp_rate_a_per_s": 0.5,
                    "output_enabled": True,
                    "max_output_current_a": 5.0,
                    "measured_current_a": 1.2,
                    "command_current_a": 1.3,
                    "device_current_a": 1.1,
                    "device_voltage_v": 4.8,
                    "device_power_w": 5.28,
                    "device_mode": "ON",
                    "feedback_age_s": 0.05,
                    "device_status": {
                        "host": "192.168.1.124",
                        "idn": "DELTA",
                        "device_max_current_a": 5.0,
                        "device_max_voltage_v": 5.0,
                        "comm_log": [
                            "15:40:00 TX SOURce:CURrent 1.2500",
                            "15:40:00 TX OUTPut?",
                            "15:40:00 RX 1",
                        ],
                    },
                },
                "metrics": {},
            }
        ]
    }

    dlg._apply_status(status)

    text = dlg.comm_log_text.toPlainText()
    assert "TX SOURce:CURrent 1.2500" in text
    assert "RX 1" in text






