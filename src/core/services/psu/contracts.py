from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

PSU_SIMULATED_SIGNAL_ID = "__simulated_device_current__"


def _clamp_to_limit(value: float, limit: float) -> float:
    bounded_limit = abs(float(limit))
    if bounded_limit <= 0.0:
        return 0.0
    return max(-bounded_limit, min(bounded_limit, float(value)))


class PsuControlState(str, Enum):
    IDLE = "idle"
    TRACKING = "tracking"
    HOLD = "hold"
    SAFE_LEVEL = "safe_level"
    FAULT = "fault"


class PsuCommandAction(str, Enum):
    UPDATE = "update"
    HOLD = "hold"
    RESUME = "resume"
    STOP = "stop"
    SET_OUTPUT = "set_output"


@dataclass
class PsuSessionRequest:
    device_type: str
    input_signal_id: str
    target_current_a: float
    ramp_rate_a_per_s: float
    max_output_current_a: float
    tick_rate_hz: float
    output_enabled: bool = True
    safe_current_a: float = 0.0
    device_options: dict[str, Any] = field(default_factory=dict)

    @property
    def is_simulated_input(self) -> bool:
        return self.input_signal_id == PSU_SIMULATED_SIGNAL_ID

    @classmethod
    def from_payload(cls, raw: dict[str, Any]) -> "PsuSessionRequest":
        if not isinstance(raw, dict):
            raise ValueError("PSU session request must be an object")
        device_type = str(raw.get("device_type") or "").strip().lower()
        if not device_type:
            raise ValueError("device_type is required")
        input_signal_id = str(raw.get("input_signal_id") or "").strip()
        if not input_signal_id:
            raise ValueError("input_signal_id is required")
        target_current_a = float(raw.get("target_current_a", 0.0))
        ramp_rate_a_per_s = float(raw.get("ramp_rate_a_per_s", 0.0))
        max_output_current_a = float(raw.get("max_output_current_a", 0.0))
        tick_rate_hz = float(raw.get("tick_rate_hz", 0.0))
        if ramp_rate_a_per_s <= 0:
            raise ValueError("ramp_rate_a_per_s must be > 0")
        if max_output_current_a <= 0:
            raise ValueError("max_output_current_a must be > 0")
        if tick_rate_hz <= 0:
            raise ValueError("tick_rate_hz must be > 0")
        safe_current_a = float(raw.get("safe_current_a", 0.0))
        target_current_a = _clamp_to_limit(target_current_a, max_output_current_a)
        safe_current_a = _clamp_to_limit(safe_current_a, max_output_current_a)
        device_options_raw = raw.get("device_options")
        device_options = dict(device_options_raw) if isinstance(device_options_raw, dict) else {}
        return cls(
            device_type=device_type,
            input_signal_id=input_signal_id,
            target_current_a=target_current_a,
            ramp_rate_a_per_s=ramp_rate_a_per_s,
            max_output_current_a=max_output_current_a,
            tick_rate_hz=tick_rate_hz,
            output_enabled=bool(raw.get("output_enabled", True)),
            safe_current_a=safe_current_a,
            device_options=device_options,
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "device_type": self.device_type,
            "input_signal_id": self.input_signal_id,
            "target_current_a": self.target_current_a,
            "ramp_rate_a_per_s": self.ramp_rate_a_per_s,
            "max_output_current_a": self.max_output_current_a,
            "tick_rate_hz": self.tick_rate_hz,
            "output_enabled": self.output_enabled,
            "safe_current_a": self.safe_current_a,
            "device_options": dict(self.device_options),
        }


@dataclass(frozen=True)
class PsuControlCommand:
    action: PsuCommandAction
    payload: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, raw: dict[str, Any]) -> "PsuControlCommand":
        if not isinstance(raw, dict):
            raise ValueError("PSU control command must be an object")
        action_raw = str(raw.get("action") or "").strip().lower()
        if not action_raw:
            raise ValueError("action is required")
        try:
            action = PsuCommandAction(action_raw)
        except ValueError as exc:
            raise ValueError(f"Unsupported PSU action: {action_raw}") from exc
        payload_raw = raw.get("payload")
        payload = dict(payload_raw) if isinstance(payload_raw, dict) else {}
        return cls(action=action, payload=payload)

    def to_payload(self) -> dict[str, Any]:
        return {
            "action": self.action.value,
            "payload": dict(self.payload),
        }
