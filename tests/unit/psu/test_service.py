from __future__ import annotations

import pytest

from src.core.services.psu.service import run_psu_service


class _StoppedEvent:
    def is_set(self) -> bool:
        return True


def test_run_psu_service_preserves_session_validation_error() -> None:
    with pytest.raises(ValueError, match="device_type is required"):
        run_psu_service(
            config_path=None,
            stop_event=_StoppedEvent(),
            command_queue=None,
            session_request={
                "input_signal_id": "__simulated_device_current__",
                "target_current_a": 1.0,
                "ramp_rate_a_per_s": 1.0,
                "max_output_current_a": 5.0,
                "tick_rate_hz": 10.0,
            },
            run_context_fields={},
            watchdog_endpoint=None,
            observability_endpoint=None,
        )
