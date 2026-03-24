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


@dataclass(frozen=True)
class PsuSessionDevice:
    device_id: str
    device_type: str
    max_output_current_a: float
    share_weight: float = 1.0
    device_options: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, raw: dict[str, Any], *, index: int) -> "PsuSessionDevice":
        if not isinstance(raw, dict):
            raise ValueError(f"devices[{index}] must be an object")
        device_type = str(raw.get("device_type") or "").strip().lower()
        if not device_type:
            raise ValueError(f"devices[{index}].device_type is required")
        device_id = str(raw.get("device_id") or f"psu-{index + 1}").strip()
        if not device_id:
            raise ValueError(f"devices[{index}].device_id is required")
        max_output_current_a = float(raw.get("max_output_current_a", 0.0))
        if max_output_current_a <= 0.0:
            raise ValueError(f"devices[{index}].max_output_current_a must be > 0")
        share_weight = float(raw.get("share_weight", 1.0))
        if share_weight <= 0.0:
            raise ValueError(f"devices[{index}].share_weight must be > 0")
        device_options_raw = raw.get("device_options")
        device_options = dict(device_options_raw) if isinstance(device_options_raw, dict) else {}
        _validate_device_options(
            device_type=device_type,
            device_options=device_options,
            context=f"devices[{index}]",
        )
        return cls(
            device_id=device_id,
            device_type=device_type,
            max_output_current_a=float(max_output_current_a),
            share_weight=float(share_weight),
            device_options=device_options,
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "device_type": self.device_type,
            "max_output_current_a": self.max_output_current_a,
            "share_weight": self.share_weight,
            "device_options": dict(self.device_options),
        }


def normalize_psu_devices_payload(raw: dict[str, Any]) -> list[PsuSessionDevice]:
    if not isinstance(raw, dict):
        raise ValueError("PSU request must be an object")
    devices_raw = raw.get("devices")
    if isinstance(devices_raw, list) and devices_raw:
        return [PsuSessionDevice.from_payload(item, index=index) for index, item in enumerate(devices_raw)]

    device_type = str(raw.get("device_type") or "").strip().lower()
    if not device_type:
        raise ValueError("device_type is required")
    max_output_current_a = float(raw.get("max_output_current_a", 0.0))
    if max_output_current_a <= 0.0:
        raise ValueError("max_output_current_a must be > 0")
    device_options_raw = raw.get("device_options")
    device_options = dict(device_options_raw) if isinstance(device_options_raw, dict) else {}
    _validate_device_options(device_type=device_type, device_options=device_options, context="device")
    return [
        PsuSessionDevice(
            device_id=str(raw.get("device_id") or "psu-1"),
            device_type=device_type,
            max_output_current_a=max_output_current_a,
            share_weight=1.0,
            device_options=device_options,
        )
    ]


def _validate_device_options(
    *,
    device_type: str,
    device_options: dict[str, Any],
    context: str,
) -> None:
    if device_type != "sm15":
        return
    host = str(device_options.get("host") or "").strip()
    if not host:
        raise ValueError(f"{context}.device_options.host is required for sm15")
    if "voltage_compliance_v" not in device_options:
        raise ValueError(f"{context}.device_options.voltage_compliance_v is required for sm15")
    voltage_compliance_v = float(device_options.get("voltage_compliance_v", 0.0))
    if voltage_compliance_v <= 0.0:
        raise ValueError(f"{context}.device_options.voltage_compliance_v must be > 0")


def summarize_psu_device_type(devices: list[PsuSessionDevice]) -> str:
    if not devices:
        return ""
    device_types = {device.device_type for device in devices}
    if len(device_types) == 1:
        only = next(iter(device_types))
        if len(devices) == 1:
            return only
        return f"{only}_group"
    return "psu_group"


@dataclass
class PsuSessionRequest:
    device_type: str
    input_signal_id: str
    target_current_a: float
    ramp_rate_a_per_s: float
    max_output_current_a: float
    tick_rate_hz: float
    output_enabled: bool = False
    safe_current_a: float = 0.0
    device_options: dict[str, Any] = field(default_factory=dict)
    devices: list[PsuSessionDevice] = field(default_factory=list)

    @property
    def is_simulated_input(self) -> bool:
        return self.input_signal_id == PSU_SIMULATED_SIGNAL_ID

    @classmethod
    def from_payload(cls, raw: dict[str, Any]) -> "PsuSessionRequest":
        if not isinstance(raw, dict):
            raise ValueError("PSU session request must be an object")
        input_signal_id = str(raw.get("input_signal_id") or "").strip()
        if not input_signal_id:
            raise ValueError("input_signal_id is required")
        ramp_rate_a_per_s = float(raw.get("ramp_rate_a_per_s", 0.0))
        tick_rate_hz = float(raw.get("tick_rate_hz", 0.0))
        if ramp_rate_a_per_s <= 0:
            raise ValueError("ramp_rate_a_per_s must be > 0")
        if tick_rate_hz <= 0:
            raise ValueError("tick_rate_hz must be > 0")

        devices = normalize_psu_devices_payload(raw)
        max_output_current_a = sum(device.max_output_current_a for device in devices)
        if max_output_current_a <= 0.0:
            raise ValueError("max_output_current_a must be > 0")

        target_current_a = _clamp_to_limit(float(raw.get("target_current_a", 0.0)), max_output_current_a)
        safe_current_a = _clamp_to_limit(float(raw.get("safe_current_a", 0.0)), max_output_current_a)
        device_type = summarize_psu_device_type(devices)
        device_options = dict(devices[0].device_options) if len(devices) == 1 else {}
        return cls(
            device_type=device_type,
            input_signal_id=input_signal_id,
            target_current_a=target_current_a,
            ramp_rate_a_per_s=ramp_rate_a_per_s,
            max_output_current_a=max_output_current_a,
            tick_rate_hz=tick_rate_hz,
            output_enabled=bool(raw.get("output_enabled", False)),
            safe_current_a=safe_current_a,
            device_options=device_options,
            devices=devices,
        )

    def to_payload(self) -> dict[str, Any]:
        payload = {
            "device_type": self.device_type,
            "input_signal_id": self.input_signal_id,
            "target_current_a": self.target_current_a,
            "ramp_rate_a_per_s": self.ramp_rate_a_per_s,
            "max_output_current_a": self.max_output_current_a,
            "tick_rate_hz": self.tick_rate_hz,
            "output_enabled": self.output_enabled,
            "safe_current_a": self.safe_current_a,
            "devices": [device.to_payload() for device in self.devices],
        }
        if len(self.devices) == 1:
            payload["device_options"] = dict(self.devices[0].device_options)
        return payload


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
