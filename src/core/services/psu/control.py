from __future__ import annotations

from dataclasses import dataclass

from .contracts import PsuControlState


@dataclass(frozen=True)
class ControlDecision:
    command_current_a: float
    output_enabled: bool
    control_state: PsuControlState
    reason: str | None = None


class LinearPsuController:
    def __init__(
        self,
        *,
        target_current_a: float,
        ramp_rate_a_per_s: float,
        max_output_current_a: float,
        safe_current_a: float = 0.0,
        output_enabled: bool = True,
    ) -> None:
        self.target_current_a = float(target_current_a)
        self.ramp_rate_a_per_s = float(ramp_rate_a_per_s)
        self.max_output_current_a = max(0.0, float(max_output_current_a))
        self.safe_current_a = float(safe_current_a)
        self.output_enabled = bool(output_enabled)
        self.control_state = PsuControlState.TRACKING
        self.current_reference_a = 0.0
        self._initialized = False
        self._last_reason: str | None = None

    def hold(self, measured_current_a: float | None = None) -> None:
        if measured_current_a is not None:
            self.current_reference_a = self._clamp(measured_current_a)
            self._initialized = True
        self.control_state = PsuControlState.HOLD
        self._last_reason = None

    def resume(self, measured_current_a: float | None = None) -> None:
        if measured_current_a is not None:
            self.current_reference_a = self._clamp(measured_current_a)
            self._initialized = True
        self.control_state = PsuControlState.TRACKING
        self._last_reason = None

    def enter_safe_level(self, reason: str, measured_current_a: float | None = None) -> None:
        if measured_current_a is not None:
            self.current_reference_a = self._clamp(measured_current_a)
            self._initialized = True
        self.control_state = PsuControlState.SAFE_LEVEL
        self._last_reason = str(reason)

    def fault(self, reason: str) -> None:
        self.control_state = PsuControlState.FAULT
        self.output_enabled = False
        self.current_reference_a = 0.0
        self._last_reason = str(reason)

    def update(
        self,
        *,
        target_current_a: float | None = None,
        ramp_rate_a_per_s: float | None = None,
        max_output_current_a: float | None = None,
        safe_current_a: float | None = None,
        measured_current_a: float | None = None,
        output_enabled: bool | None = None,
        resume: bool = False,
    ) -> None:
        if max_output_current_a is not None:
            self.max_output_current_a = max(0.0, float(max_output_current_a))
        if target_current_a is not None:
            self.target_current_a = self._clamp(target_current_a)
        if ramp_rate_a_per_s is not None:
            self.ramp_rate_a_per_s = max(0.0, float(ramp_rate_a_per_s))
        if safe_current_a is not None:
            self.safe_current_a = self._clamp(safe_current_a)
        if output_enabled is not None:
            self.output_enabled = bool(output_enabled)
        if measured_current_a is not None:
            self.current_reference_a = self._clamp(measured_current_a)
            self._initialized = True
        if resume:
            self.control_state = PsuControlState.TRACKING
        self._last_reason = None

    def step(self, *, dt_s: float, measured_current_a: float | None = None) -> ControlDecision:
        dt_s = max(0.0, float(dt_s))
        if measured_current_a is not None and not self._initialized:
            self.current_reference_a = self._clamp(measured_current_a)
            self._initialized = True
        if self.control_state is PsuControlState.FAULT:
            return ControlDecision(
                command_current_a=0.0,
                output_enabled=False,
                control_state=self.control_state,
                reason=self._last_reason,
            )
        if not self._initialized and measured_current_a is None:
            return ControlDecision(
                command_current_a=0.0,
                output_enabled=False,
                control_state=PsuControlState.HOLD,
                reason="waiting_for_feedback",
            )
        if not self.output_enabled:
            if measured_current_a is not None:
                self.current_reference_a = self._clamp(measured_current_a)
            return ControlDecision(
                command_current_a=0.0,
                output_enabled=False,
                control_state=self.control_state,
                reason=self._last_reason,
            )
        if self.control_state is PsuControlState.HOLD:
            if measured_current_a is not None:
                self.current_reference_a = self._clamp(measured_current_a)
            return ControlDecision(
                command_current_a=self._clamp(self.current_reference_a),
                output_enabled=self.output_enabled,
                control_state=self.control_state,
                reason=self._last_reason,
            )
        target = self.safe_current_a if self.control_state is PsuControlState.SAFE_LEVEL else self.target_current_a
        step_a = self.ramp_rate_a_per_s * dt_s
        if step_a <= 0:
            self.current_reference_a = self._clamp(target)
        else:
            delta = target - self.current_reference_a
            if abs(delta) <= step_a:
                self.current_reference_a = self._clamp(target)
            elif delta > 0:
                self.current_reference_a = self._clamp(self.current_reference_a + step_a)
            else:
                self.current_reference_a = self._clamp(self.current_reference_a - step_a)
        return ControlDecision(
            command_current_a=self._clamp(self.current_reference_a),
            output_enabled=self.output_enabled,
            control_state=self.control_state,
            reason=self._last_reason,
        )

    def _clamp(self, value: float) -> float:
        limit = abs(self.max_output_current_a)
        if limit <= 0:
            return 0.0
        return max(-limit, min(limit, float(value)))
