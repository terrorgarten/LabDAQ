from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.core.services.psu.contracts import PsuSessionDevice

from .base import AbstractPsuDevice, PsuDeviceReadback


@dataclass(frozen=True)
class _CompositeMember:
    spec: PsuSessionDevice
    device: AbstractPsuDevice


class CompositePsuDevice(AbstractPsuDevice):
    def __init__(self, members: list[_CompositeMember]) -> None:
        if not members:
            raise ValueError("CompositePsuDevice requires at least one member")
        self._members = list(members)
        self.output_enabled = False
        self.connected = False
        self._last_requested_current_a = 0.0
        self._last_member_commands: dict[str, float] = {member.spec.device_id: 0.0 for member in members}
        self._aggregate_limit_hit = False

    def connect(self) -> None:
        connected_members: list[_CompositeMember] = []
        try:
            for member in self._members:
                member.device.connect()
                connected_members.append(member)
            self.connected = True
        except Exception:
            for member in reversed(connected_members):
                try:
                    member.device.close()
                except Exception:
                    pass
            self.connected = False
            raise

    def close(self) -> None:
        first_error: Exception | None = None
        for member in reversed(self._members):
            try:
                member.device.close()
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        self.connected = False
        self.output_enabled = False
        if first_error is not None:
            raise first_error

    def enable_output(self, enabled: bool) -> None:
        enabled = bool(enabled)
        try:
            for member in self._members:
                member.device.enable_output(enabled)
        except Exception:
            self._disable_all_members()
            self.output_enabled = False
            raise
        self.output_enabled = enabled

    def set_current_reference(self, amps: float) -> None:
        amps = float(amps)
        total_weight = sum(max(0.0, float(member.spec.share_weight)) for member in self._members)
        if total_weight <= 0.0:
            raise ValueError("CompositePsuDevice requires positive total share_weight")
        self._last_requested_current_a = amps
        self._aggregate_limit_hit = False
        try:
            for member in self._members:
                ratio = max(0.0, float(member.spec.share_weight)) / total_weight
                requested = amps * ratio
                limit = abs(member.spec.max_output_current_a)
                command = max(-limit, min(limit, requested))
                if abs(command - requested) > 1e-9:
                    self._aggregate_limit_hit = True
                member.device.set_current_reference(command)
                self._last_member_commands[member.spec.device_id] = command
        except Exception:
            self._disable_all_members()
            self.output_enabled = False
            raise

    def tick(self, dt_s: float) -> None:
        try:
            for member in self._members:
                member.device.tick(dt_s)
        except Exception:
            self._disable_all_members()
            self.output_enabled = False
            raise

    def readback(self) -> PsuDeviceReadback:
        readbacks: list[tuple[_CompositeMember, PsuDeviceReadback]] = []
        try:
            for member in self._members:
                readbacks.append((member, member.device.readback()))
        except Exception:
            self._disable_all_members()
            self.output_enabled = False
            raise

        output_enabled = all(readback.output_enabled for _, readback in readbacks)
        current_setpoint_a = sum(readback.current_setpoint_a for _, readback in readbacks)
        current_readback_a = sum(readback.current_readback_a for _, readback in readbacks)
        power_readback_w = sum(readback.power_readback_w for _, readback in readbacks)
        voltage_values = [readback.voltage_readback_v for _, readback in readbacks]
        voltage_readback_v = sum(voltage_values) / float(len(voltage_values)) if voltage_values else 0.0
        modes = [readback.mode for _, readback in readbacks]
        mode = modes[0] if len(set(modes)) == 1 else "MIXED"
        self.output_enabled = output_enabled

        device_payloads: list[dict[str, Any]] = []
        for member, readback in readbacks:
            device_payloads.append(
                {
                    "device_id": member.spec.device_id,
                    "device_type": member.spec.device_type,
                    "share_weight": member.spec.share_weight,
                    "max_output_current_a": member.spec.max_output_current_a,
                    "command_current_a": self._last_member_commands.get(member.spec.device_id, 0.0),
                    "output_enabled": readback.output_enabled,
                    "current_setpoint_a": readback.current_setpoint_a,
                    "current_readback_a": readback.current_readback_a,
                    "voltage_readback_v": readback.voltage_readback_v,
                    "power_readback_w": readback.power_readback_w,
                    "mode": readback.mode,
                    "status": dict(readback.status),
                }
            )

        return PsuDeviceReadback(
            output_enabled=output_enabled,
            current_setpoint_a=current_setpoint_a,
            current_readback_a=current_readback_a,
            voltage_readback_v=voltage_readback_v,
            power_readback_w=power_readback_w,
            mode=mode,
            status={
                "connected": self.connected,
                "distribution": "weighted_share",
                "device_count": len(self._members),
                "requested_total_current_a": self._last_requested_current_a,
                "distributed_total_current_a": sum(self._last_member_commands.values()),
                "aggregate_limit_hit": self._aggregate_limit_hit,
                "devices": device_payloads,
            },
        )

    def _disable_all_members(self) -> None:
        for member in reversed(self._members):
            try:
                member.device.enable_output(False)
            except Exception:
                pass

