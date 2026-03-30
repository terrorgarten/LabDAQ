from __future__ import annotations

import logging
import queue
import time
from pathlib import Path
from typing import Any

from src.core.config.loader import load_system_config
from src.core.logging_config import clear_runtime_log_context, set_runtime_log_context
from src.core.services.common.contracts import ServiceIdentity, ServiceKind, ServiceState
from src.core.services.common.runtime import ManagedServiceRuntime, ServiceRunContext
from src.core.services.common.transport import build_data_topic, deserialize_stream_message

from .contracts import (
    PsuCommandAction,
    PsuControlCommand,
    PsuControlState,
    PsuSessionRequest,
)
from .control import LinearPsuController
from .devices import AbstractPsuDevice, create_psu_device_group

logger = logging.getLogger(__name__)


class _FeedbackStreamSubscriber:
    def __init__(
        self,
        *,
        endpoint: str,
        topic: str,
        signal_id: str,
        zmq_module: Any | None = None,
    ) -> None:
        self.endpoint = str(endpoint).strip()
        self.topic = str(topic).strip()
        self.signal_id = str(signal_id).strip()
        self._zmq_module = zmq_module
        self._context: Any | None = None
        self._socket: Any | None = None
        self.latest_value: float | None = None
        self.latest_timestamp_s: float | None = None

    def start(self) -> None:
        zmq = self._resolve_zmq()
        self._context = zmq.Context()
        self._socket = self._context.socket(zmq.SUB)
        if hasattr(zmq, "LINGER"):
            self._socket.setsockopt(zmq.LINGER, 0)
        self._socket.setsockopt(zmq.SUBSCRIBE, self.topic.encode("utf-8"))
        self._socket.connect(self.endpoint)

    def close(self) -> None:
        if self._socket is not None:
            try:
                self._socket.close()
            except Exception:
                logger.debug("Failed closing PSU feedback socket", exc_info=True)
            self._socket = None
        if self._context is not None:
            try:
                self._context.term()
            except Exception:
                logger.debug("Failed closing PSU feedback context", exc_info=True)
            self._context = None

    def drain(self) -> None:
        socket = self._socket
        if socket is None:
            return
        zmq = self._resolve_zmq()
        again_exc = getattr(zmq, "Again", None)
        while True:
            try:
                frames = socket.recv_multipart(flags=getattr(zmq, "NOBLOCK", 1))
            except Exception as exc:
                if again_exc is not None and isinstance(exc, again_exc):
                    return
                raise
            envelope = deserialize_stream_message(frames)
            if envelope.signal_id != self.signal_id:
                continue
            if envelope.values.size == 0:
                continue
            self.latest_value = float(envelope.values[-1])
            self.latest_timestamp_s = time.time()

    def _resolve_zmq(self) -> Any:
        if self._zmq_module is not None:
            return self._zmq_module
        try:
            import zmq  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise RuntimeError("pyzmq is required for PSU feedback subscription") from exc
        return zmq


def run_psu_service(
    *,
    config_path: str | None,
    stop_event: Any,
    command_queue: Any,
    session_request: dict[str, Any],
    run_context_fields: dict[str, Any],
    watchdog_endpoint: str | None = None,
    observability_endpoint: str | None = None,
    heartbeat_interval_s: float = 1.0,
) -> None:
    set_runtime_log_context(**run_context_fields)
    session: PsuSessionRequest | None = None
    runtime: ManagedServiceRuntime | None = None
    session = PsuSessionRequest.from_payload(session_request)
    runtime = ManagedServiceRuntime(
        identity=ServiceIdentity(
            kind=ServiceKind.PSU,
            instance_id="psu-main",
            display_name="PSU",
        ),
        run_context=ServiceRunContext.from_log_fields(run_context_fields),
        watchdog_endpoint=watchdog_endpoint,
        observability_endpoint=observability_endpoint,
        heartbeat_interval_s=heartbeat_interval_s,
    )
    feedback_subscriber: _FeedbackStreamSubscriber | None = None
    device: AbstractPsuDevice | None = None
    controller = LinearPsuController(
        target_current_a=session.target_current_a,
        ramp_rate_a_per_s=session.ramp_rate_a_per_s,
        max_output_current_a=session.max_output_current_a,
        safe_current_a=session.safe_current_a,
        output_enabled=session.output_enabled,
    )
    last_tick_monotonic = time.monotonic()
    next_tick_monotonic = last_tick_monotonic
    safe_level_started_s: float | None = None
    loop_iterations = 0
    latest_feedback_value: float | None = None
    latest_feedback_timestamp_s: float | None = None
    latest_reason: str | None = None
    try:
        device = create_psu_device_group(session.devices)
        device.connect()
        if not session.is_simulated_input:
            if not config_path:
                raise RuntimeError("config_path is required for live feedback mode")
            cfg = load_system_config(Path(config_path))
            if not bool(getattr(getattr(cfg, "stream", None), "enabled", False)):
                raise RuntimeError("stream.enabled must be true for PSU live feedback mode")
            topic = build_data_topic(
                session.input_signal_id,
                topic_prefix=str(getattr(cfg.stream, "topic_prefix", "data.")),
            )
            feedback_subscriber = _FeedbackStreamSubscriber(
                endpoint=str(getattr(cfg.stream, "endpoint", "")),
                topic=topic,
                signal_id=session.input_signal_id,
            )
            feedback_subscriber.start()
        runtime.publish_event(
            event="psu_service_started",
            payload={
                "device_type": session.device_type,
                "device_count": len(session.devices),
                "input_signal_id": session.input_signal_id,
            },
        )
        while not stop_event.is_set():
            _drain_psu_commands(
                command_queue=command_queue,
                controller=controller,
                session=session,
                runtime=runtime,
                measured_current_a=latest_feedback_value,
            )
            now_monotonic = time.monotonic()
            if feedback_subscriber is not None:
                feedback_subscriber.drain()
                latest_feedback_value = feedback_subscriber.latest_value
                latest_feedback_timestamp_s = feedback_subscriber.latest_timestamp_s
            if now_monotonic < next_tick_monotonic:
                time.sleep(min(0.05, next_tick_monotonic - now_monotonic))
                continue
            dt_s = max(0.0, now_monotonic - last_tick_monotonic)
            last_tick_monotonic = now_monotonic
            next_tick_monotonic = now_monotonic + (1.0 / max(0.5, session.tick_rate_hz))
            loop_iterations += 1
            device.tick(dt_s)
            readback = device.readback()
            if session.is_simulated_input:
                latest_feedback_value = readback.current_readback_a
                latest_feedback_timestamp_s = time.time()
            feedback_age_s = (
                max(0.0, time.time() - latest_feedback_timestamp_s)
                if latest_feedback_timestamp_s is not None
                else None
            )
            feedback_stale_s = max(1.0, 3.0 / max(0.5, session.tick_rate_hz))
            feedback_is_stale = (
                feedback_age_s is None or feedback_age_s > feedback_stale_s
            ) and not session.is_simulated_input
            if feedback_is_stale and controller.control_state not in {
                PsuControlState.SAFE_LEVEL,
                PsuControlState.FAULT,
            }:
                controller.enter_safe_level(
                    "feedback_stale",
                    measured_current_a=latest_feedback_value,
                )
                safe_level_started_s = time.time()
                latest_reason = "feedback_stale"
                runtime.publish_event(
                    event="psu_feedback_stale",
                    severity="warning",
                    payload={"input_signal_id": session.input_signal_id},
                )
            if controller.control_state is PsuControlState.SAFE_LEVEL:
                timeout_s = max(3.0, abs(controller.current_reference_a - controller.safe_current_a) / max(session.ramp_rate_a_per_s, 1e-6) + 2.0)
                if safe_level_started_s is not None and (time.time() - safe_level_started_s) > timeout_s:
                    controller.fault("safe_level_timeout")
                    latest_reason = "safe_level_timeout"
                    runtime.publish_event(
                        event="psu_safe_level_timeout",
                        severity="error",
                        payload={"timeout_s": timeout_s},
                    )
            decision = controller.step(
                dt_s=dt_s,
                measured_current_a=latest_feedback_value,
            )
            if decision.output_enabled != readback.output_enabled:
                device.enable_output(decision.output_enabled)
            device.set_current_reference(decision.command_current_a)
            readback = device.readback()
            latest_reason = decision.reason or latest_reason
            service_state = (
                ServiceState.DEGRADED
                if decision.control_state in {PsuControlState.SAFE_LEVEL, PsuControlState.FAULT}
                else ServiceState.RUNNING
            )
            if runtime.heartbeat_due(now_monotonic=now_monotonic):
                runtime.publish_heartbeat(
                    state=service_state,
                    ready=True,
                    status={
                        "config_path": str(config_path) if config_path else None,
                        "device_type": session.device_type,
                        "device_count": len(session.devices),
                        "input_signal_id": session.input_signal_id,
                        "control_state": decision.control_state.value,
                        "target_current_a": controller.target_current_a,
                        "ramp_rate_a_per_s": controller.ramp_rate_a_per_s,
                        "max_output_current_a": controller.max_output_current_a,
                        "tick_rate_hz": session.tick_rate_hz,
                        "output_enabled": readback.output_enabled,
                        "command_current_a": decision.command_current_a,
                        "measured_current_a": latest_feedback_value,
                        "device_current_a": readback.current_readback_a,
                        "device_voltage_v": readback.voltage_readback_v,
                        "device_power_w": readback.power_readback_w,
                        "device_mode": readback.mode,
                        "feedback_age_s": feedback_age_s,
                        "feedback_stale": bool(feedback_is_stale),
                        "reason": latest_reason,
                        "device_status": readback.status,
                    },
                    metrics={
                        "loop_iterations": loop_iterations,
                        "current_setpoint_a": readback.current_setpoint_a,
                        "current_readback_a": readback.current_readback_a,
                        "voltage_readback_v": readback.voltage_readback_v,
                        "power_readback_w": readback.power_readback_w,
                        "device_mode": readback.mode,
                    },
                    reason=latest_reason,
                    now_monotonic=now_monotonic,
                )
        runtime.publish_event(event="psu_service_stopping", payload={"reason": "stop_event"})
    except Exception as exc:
        runtime.publish_event(
            event="service_failed",
            severity="error",
            payload={"error": str(exc)},
        )
        logger.exception("PSU service failed")
        raise
    finally:
        try:
            if device is not None:
                device.enable_output(False)
                device.set_current_reference(0.0)
                device.close()
        except Exception:
            logger.exception("Failed closing PSU device")
        if feedback_subscriber is not None:
            feedback_subscriber.close()
        if runtime is not None and session is not None:
            runtime.publish_heartbeat(
                state=ServiceState.STOPPED,
                ready=False,
                status={
                    "config_path": str(config_path) if config_path else None,
                    "device_type": session.device_type,
                    "device_count": len(session.devices),
                    "input_signal_id": session.input_signal_id,
                    "control_state": PsuControlState.IDLE.value,
                },
                metrics={},
            )
            runtime.close()
        clear_runtime_log_context()


def _drain_psu_commands(
    *,
    command_queue: Any,
    controller: LinearPsuController,
    session: PsuSessionRequest,
    runtime: ManagedServiceRuntime,
    measured_current_a: float | None,
) -> None:
    while True:
        try:
            raw = command_queue.get_nowait()
        except queue.Empty:
            return
        except Exception as exc:
            runtime.publish_event(
                event="psu_command_queue_error",
                severity="warning",
                payload={"error": str(exc)},
            )
            return
        try:
            command = PsuControlCommand.from_payload(raw if isinstance(raw, dict) else {})
        except (TypeError, ValueError) as exc:
            runtime.publish_event(
                event="psu_invalid_command",
                severity="warning",
                payload={"error": str(exc)},
            )
            continue
        if command.action is PsuCommandAction.HOLD:
            controller.hold(measured_current_a)
            runtime.publish_event(event="psu_hold_requested", payload={})
        elif command.action is PsuCommandAction.RESUME:
            controller.resume(measured_current_a)
            runtime.publish_event(event="psu_resume_requested", payload={})
        elif command.action is PsuCommandAction.SET_OUTPUT:
            controller.update(output_enabled=bool(command.payload.get("output_enabled", True)))
            runtime.publish_event(
                event="psu_output_changed",
                payload={"output_enabled": bool(command.payload.get("output_enabled", True))},
            )
        elif command.action is PsuCommandAction.UPDATE:
            try:
                tick_rate_raw = command.payload.get("tick_rate_hz")
                if tick_rate_raw is not None:
                    tick_rate = float(tick_rate_raw)
                    if tick_rate <= 0:
                        raise ValueError("tick_rate_hz must be > 0")
                    session.tick_rate_hz = tick_rate
                max_output_current_a_raw = command.payload.get("max_output_current_a")
                max_output_current_a = None
                if max_output_current_a_raw is not None:
                    max_output_current_a = min(
                        float(max_output_current_a_raw),
                        session.max_output_current_a,
                    )
                controller.update(
                    target_current_a=command.payload.get("target_current_a"),
                    ramp_rate_a_per_s=command.payload.get("ramp_rate_a_per_s"),
                    max_output_current_a=max_output_current_a,
                    measured_current_a=measured_current_a,
                    output_enabled=command.payload.get("output_enabled"),
                    resume=bool(command.payload.get("resume", False)),
                )
            except (TypeError, ValueError) as exc:
                runtime.publish_event(
                    event="psu_invalid_command",
                    severity="warning",
                    payload={"error": str(exc), "action": command.action.value},
                )
                continue
            runtime.publish_event(
                event="psu_settings_updated",
                payload={
                    "target_current_a": controller.target_current_a,
                    "ramp_rate_a_per_s": controller.ramp_rate_a_per_s,
                    "max_output_current_a": controller.max_output_current_a,
                    "tick_rate_hz": session.tick_rate_hz,
                },
            )
        elif command.action is PsuCommandAction.STOP:
            controller.fault("stop_requested")
            runtime.publish_event(event="psu_stop_requested", payload={})
