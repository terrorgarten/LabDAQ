from __future__ import annotations

import math
from dataclasses import dataclass

from ..base import AbstractPsuDevice, PsuDeviceReadback


@dataclass
class SimulatedSm15Device(AbstractPsuDevice):
    max_output_current_a: float
    time_constant_s: float = 0.75

    def __post_init__(self) -> None:
        self.max_output_current_a = max(0.01, float(self.max_output_current_a))
        self.time_constant_s = max(0.05, float(self.time_constant_s))
        self.output_enabled = False
        self.connected = False
        self.current_setpoint_a = 0.0
        self.current_readback_a = 0.0
        self.voltage_readback_v = 0.0

    def connect(self) -> None:
        self.connected = True

    def close(self) -> None:
        self.connected = False
        self.output_enabled = False
        self.current_setpoint_a = 0.0

    def enable_output(self, enabled: bool) -> None:
        self.output_enabled = bool(enabled)
        if not self.output_enabled:
            self.current_setpoint_a = 0.0

    def set_current_reference(self, amps: float) -> None:
        limit = self.max_output_current_a
        self.current_setpoint_a = max(-limit, min(limit, float(amps)))

    def tick(self, dt_s: float) -> None:
        dt_s = max(0.0, float(dt_s))
        target = self.current_setpoint_a if self.output_enabled else 0.0
        if dt_s <= 0:
            return
        alpha = 1.0 - math.exp(-dt_s / self.time_constant_s)
        self.current_readback_a += (target - self.current_readback_a) * alpha
        self.voltage_readback_v = (self.current_setpoint_a - self.current_readback_a) * 0.6

    def readback(self) -> PsuDeviceReadback:
        current = self.current_readback_a if self.output_enabled else 0.0
        voltage = self.voltage_readback_v if self.output_enabled else 0.0
        power = voltage * current
        mode = "CC" if self.output_enabled else "OFF"
        return PsuDeviceReadback(
            output_enabled=self.output_enabled,
            current_setpoint_a=self.current_setpoint_a,
            current_readback_a=current,
            voltage_readback_v=voltage,
            power_readback_w=power,
            mode=mode,
            status={
                "connected": self.connected,
                "remote": True,
                "output_enabled": self.output_enabled,
                "cc_mode": self.output_enabled,
                "cv_mode": False,
                "fault": False,
            },
        )

