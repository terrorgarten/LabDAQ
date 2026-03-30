from __future__ import annotations

import pytest

from src.core.services.psu.control import LinearPsuController
from src.core.services.psu.contracts import PsuControlState, PsuSessionRequest


def test_linear_psu_controller_advances_reference_by_ramp_rate() -> None:
    controller = LinearPsuController(
        target_current_a=1.0,
        ramp_rate_a_per_s=0.5,
        max_output_current_a=5.0,
    )

    first = controller.step(dt_s=1.0, measured_current_a=0.0)
    second = controller.step(dt_s=1.0, measured_current_a=0.5)

    assert first.command_current_a == 0.5
    assert second.command_current_a == 1.0
    assert second.control_state is PsuControlState.TRACKING


def test_linear_psu_controller_hold_and_resume_reanchor_from_measurement() -> None:
    controller = LinearPsuController(
        target_current_a=2.0,
        ramp_rate_a_per_s=1.0,
        max_output_current_a=5.0,
    )

    controller.step(dt_s=1.0, measured_current_a=0.0)
    controller.hold(measured_current_a=0.75)
    held = controller.step(dt_s=1.0, measured_current_a=0.8)
    controller.resume(measured_current_a=0.8)
    resumed = controller.step(dt_s=0.5, measured_current_a=0.8)

    assert held.control_state is PsuControlState.HOLD
    assert held.command_current_a == 0.8
    assert resumed.control_state is PsuControlState.TRACKING
    assert resumed.command_current_a == 1.3


def test_linear_psu_controller_safe_level_and_fault_disable_output() -> None:
    controller = LinearPsuController(
        target_current_a=3.0,
        ramp_rate_a_per_s=1.0,
        max_output_current_a=5.0,
        safe_current_a=0.0,
    )

    controller.step(dt_s=1.0, measured_current_a=2.0)
    controller.enter_safe_level("feedback_stale", measured_current_a=2.0)
    safe = controller.step(dt_s=1.0, measured_current_a=None)
    controller.fault("safe_level_timeout")
    faulted = controller.step(dt_s=1.0, measured_current_a=None)

    assert safe.control_state is PsuControlState.SAFE_LEVEL
    assert safe.command_current_a == 1.0
    assert faulted.control_state is PsuControlState.FAULT
    assert faulted.output_enabled is False
    assert faulted.command_current_a == 0.0


def test_linear_psu_controller_keeps_zero_command_while_output_disabled() -> None:
    controller = LinearPsuController(
        target_current_a=3.0,
        ramp_rate_a_per_s=1.0,
        max_output_current_a=5.0,
        output_enabled=False,
    )

    decision = controller.step(dt_s=1.0, measured_current_a=0.0)

    assert decision.output_enabled is False
    assert decision.command_current_a == 0.0
    assert controller.current_reference_a == 0.0


def test_session_request_clamps_target_and_safe_current_to_max_output() -> None:
    session = PsuSessionRequest.from_payload(
        {
            "device_type": "simulated_sm15",
            "input_signal_id": "__simulated_device_current__",
            "target_current_a": 250.0,
            "ramp_rate_a_per_s": 5.0,
            "max_output_current_a": 200.0,
            "tick_rate_hz": 10.0,
            "safe_current_a": -250.0,
        }
    )

    assert session.target_current_a == 200.0
    assert session.safe_current_a == -200.0
    assert session.output_enabled is False


def test_session_request_derives_aggregate_max_output_from_devices() -> None:
    session = PsuSessionRequest.from_payload(
        {
            "input_signal_id": "__simulated_device_current__",
            "target_current_a": 8.0,
            "ramp_rate_a_per_s": 5.0,
            "max_output_current_a": 999.0,
            "tick_rate_hz": 10.0,
            "devices": [
                {
                    "device_id": "psu-a",
                    "device_type": "simulated_sm15",
                    "max_output_current_a": 2.0,
                    "device_options": {},
                },
                {
                    "device_id": "psu-b",
                    "device_type": "simulated_sm15",
                    "max_output_current_a": 3.0,
                    "device_options": {},
                },
            ],
        }
    )

    assert session.device_type == "simulated_sm15_group"
    assert session.max_output_current_a == 5.0
    assert session.target_current_a == 5.0
    assert len(session.devices) == 2


def test_session_request_requires_sm15_host_and_voltage_compliance() -> None:
    with pytest.raises(ValueError, match="voltage_compliance_v"):
        PsuSessionRequest.from_payload(
            {
                "device_type": "sm15",
                "input_signal_id": "__simulated_device_current__",
                "target_current_a": 1.0,
                "ramp_rate_a_per_s": 1.0,
                "max_output_current_a": 5.0,
                "tick_rate_hz": 10.0,
                "device_options": {"host": "192.168.0.50"},
            }
        )


def test_session_request_normalizes_sm15_host_port_endpoint() -> None:
    session = PsuSessionRequest.from_payload(
        {
            "device_type": "sm15",
            "input_signal_id": "__simulated_device_current__",
            "target_current_a": 1.0,
            "ramp_rate_a_per_s": 1.0,
            "max_output_current_a": 5.0,
            "tick_rate_hz": 10.0,
            "device_options": {
                "host": "192.168.0.50",
                "port": 8462,
                "voltage_compliance_v": 15.0,
            },
        }
    )

    assert session.devices[0].device_options["host"] == "192.168.0.50"
    assert session.devices[0].device_options["port"] == 8462


