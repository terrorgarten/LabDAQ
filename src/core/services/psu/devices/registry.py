from __future__ import annotations

from typing import Any, Callable
from typing import TYPE_CHECKING

from .base import AbstractPsuDevice
from .composite import CompositePsuDevice, _CompositeMember
from .simulated import SimulatedSm15Device
from .sm15 import Sm15CommandError, Sm15Device, parse_sm15_endpoint

if TYPE_CHECKING:
    from src.core.services.psu.contracts import PsuSessionDevice

PsuDeviceFactory = Callable[[float, dict[str, Any]], AbstractPsuDevice]
PsuDeviceOptionsValidator = Callable[[dict[str, Any], str], None]

_DEVICE_FACTORIES: dict[str, PsuDeviceFactory] = {}
_OPTIONS_VALIDATORS: dict[str, PsuDeviceOptionsValidator] = {}


def register_psu_device_factory(device_type: str, factory: PsuDeviceFactory) -> None:
    normalized = str(device_type or "").strip().lower()
    if not normalized:
        raise ValueError("device_type must be non-empty")
    _DEVICE_FACTORIES[normalized] = factory


def register_psu_device_options_validator(device_type: str, validator: PsuDeviceOptionsValidator) -> None:
    normalized = str(device_type or "").strip().lower()
    if not normalized:
        raise ValueError("device_type must be non-empty")
    _OPTIONS_VALIDATORS[normalized] = validator


def validate_psu_device_options(*, device_type: str, device_options: dict[str, Any], context: str) -> None:
    _ensure_default_registrations()
    validator = _OPTIONS_VALIDATORS.get(str(device_type or "").strip().lower())
    if validator is None:
        return
    validator(device_options, context)


def _build_simulated(max_output_current_a: float, options: dict[str, Any]) -> AbstractPsuDevice:
    return SimulatedSm15Device(
        max_output_current_a=max_output_current_a,
        time_constant_s=float(options.get("time_constant_s", 0.75)),
    )


def _build_sm15(max_output_current_a: float, options: dict[str, Any]) -> AbstractPsuDevice:
    parsed_host, parsed_port = parse_sm15_endpoint(options.get("host"), port_value=options.get("port"))
    return Sm15Device(
        host=parsed_host,
        port=parsed_port,
        max_output_current_a=max_output_current_a,
        voltage_compliance_v=float(options["voltage_compliance_v"]),
        watchdog_ms=None if options.get("watchdog_ms") in {None, ""} else int(options["watchdog_ms"]),
        timeout_s=float(options.get("timeout_s", 2.0)),
        verify_remote=bool(options.get("verify_remote", True)),
        poll_errors_after_write=bool(options.get("poll_errors_after_write", False)),
        allow_negative_current=bool(options.get("allow_negative_current", False)),
    )


def _validate_sm15_options(device_options: dict[str, Any], context: str) -> None:
    host, parsed_port = parse_sm15_endpoint(
        device_options.get("host"),
        port_value=device_options.get("port"),
        context=context,
    )
    device_options["host"] = host
    device_options["port"] = parsed_port
    if "voltage_compliance_v" not in device_options:
        raise ValueError(f"{context}.device_options.voltage_compliance_v is required for sm15")
    voltage_compliance_v = float(device_options.get("voltage_compliance_v", 0.0))
    if voltage_compliance_v <= 0.0:
        raise ValueError(f"{context}.device_options.voltage_compliance_v must be > 0")


def _ensure_default_registrations() -> None:
    if "simulated_sm15" not in _DEVICE_FACTORIES:
        register_psu_device_factory("simulated_sm15", _build_simulated)
    if "sm15" not in _DEVICE_FACTORIES:
        register_psu_device_factory("sm15", _build_sm15)
    if "sm15" not in _OPTIONS_VALIDATORS:
        register_psu_device_options_validator("sm15", _validate_sm15_options)


def create_psu_device(device_type: str, *, max_output_current_a: float, options: dict[str, Any]) -> AbstractPsuDevice:
    _ensure_default_registrations()
    normalized = str(device_type or "").strip().lower()
    factory = _DEVICE_FACTORIES.get(normalized)
    if factory is None:
        raise ValueError(f"Unsupported PSU device type: {device_type}")
    return factory(float(max_output_current_a), dict(options))


def create_psu_device_group(devices: list[PsuSessionDevice]) -> AbstractPsuDevice:
    if not devices:
        raise ValueError("At least one PSU device is required")
    if len(devices) == 1:
        device = devices[0]
        return create_psu_device(
            device.device_type,
            max_output_current_a=device.max_output_current_a,
            options=device.device_options,
        )
    members = [
        _CompositeMember(
            spec=device,
            device=create_psu_device(
                device.device_type,
                max_output_current_a=device.max_output_current_a,
                options=device.device_options,
            ),
        )
        for device in devices
    ]
    return CompositePsuDevice(members)


def probe_psu_devices(devices: list[PsuSessionDevice]) -> dict[str, Any]:
    if not devices:
        raise ValueError("At least one PSU device is required")
    device_results: list[dict[str, Any]] = []
    aggregate_current_setpoint = 0.0
    aggregate_current_readback = 0.0
    aggregate_power_readback = 0.0
    voltage_samples: list[float] = []
    mode_samples: list[str] = []
    output_enabled_values: list[bool] = []
    all_ok = True

    for spec in devices:
        device = create_psu_device(
            spec.device_type,
            max_output_current_a=spec.max_output_current_a,
            options=spec.device_options,
        )
        host = str(spec.device_options.get("host") or "").strip()
        port_raw = spec.device_options.get("port")
        try:
            port = int(port_raw) if port_raw is not None else None
        except (TypeError, ValueError):
            port = None
        endpoint = f"{host}:{port}" if host and port is not None else host
        result: dict[str, Any] = {
            "device_id": spec.device_id,
            "device_type": spec.device_type,
            "host": host or None,
            "port": port,
            "ok": False,
            "message": "",
            "output_enabled": False,
            "current_setpoint_a": 0.0,
            "current_readback_a": 0.0,
            "voltage_readback_v": 0.0,
            "power_readback_w": 0.0,
            "mode": "ERROR",
            "status": {},
        }
        try:
            device.connect()
            readback = device.readback()
            result.update(
                {
                    "ok": True,
                    "message": "connected",
                    "output_enabled": readback.output_enabled,
                    "current_setpoint_a": readback.current_setpoint_a,
                    "current_readback_a": readback.current_readback_a,
                    "voltage_readback_v": readback.voltage_readback_v,
                    "power_readback_w": readback.power_readback_w,
                    "mode": readback.mode,
                    "status": dict(readback.status),
                }
            )
            aggregate_current_setpoint += readback.current_setpoint_a
            aggregate_current_readback += readback.current_readback_a
            aggregate_power_readback += readback.power_readback_w
            voltage_samples.append(readback.voltage_readback_v)
            mode_samples.append(readback.mode)
            output_enabled_values.append(bool(readback.output_enabled))
        except Exception as exc:
            all_ok = False
            result["message"] = describe_psu_exception(exc, host=endpoint)
            comm_log: list[str] = []
            try:
                comm_log = device.comm_log_snapshot()
            except Exception:
                pass
            result["status"] = {"error": result["message"], "comm_log": comm_log}
        finally:
            try:
                device.close()
            except Exception:
                pass
        device_results.append(result)

    mode = mode_samples[0] if mode_samples and len(set(mode_samples)) == 1 else ("MIXED" if mode_samples else "ERROR")
    voltage_readback_v = sum(voltage_samples) / float(len(voltage_samples)) if voltage_samples else 0.0
    output_enabled = bool(output_enabled_values) and all(output_enabled_values)
    summary_message = (
        "All devices responded."
        if all_ok
        else "; ".join(
            f"{item['device_id']}: {item['message']}" for item in device_results if not bool(item.get("ok"))
        )
    )
    return {
        "ok": all_ok,
        "device_type": summarize_group_device_type(devices),
        "device_count": len(devices),
        "output_enabled": output_enabled,
        "current_setpoint_a": aggregate_current_setpoint,
        "current_readback_a": aggregate_current_readback,
        "voltage_readback_v": voltage_readback_v,
        "power_readback_w": aggregate_power_readback,
        "mode": mode,
        "message": summary_message,
        "devices": device_results,
        "status": {
            "probe_ok": all_ok,
            "devices": device_results,
        },
    }


def summarize_group_device_type(devices: list[PsuSessionDevice]) -> str:
    if not devices:
        return ""
    device_types = {device.device_type for device in devices}
    if len(device_types) == 1:
        only = next(iter(device_types))
        if len(devices) == 1:
            return only
        return f"{only}_group"
    return "psu_group"


def describe_psu_exception(exc: Exception, *, host: str | None = None) -> str:
    message = str(exc).strip() or exc.__class__.__name__
    lower_message = message.lower()
    host_text = f" {host}" if host else ""
    last_cmd: str | None = None
    if "cmd=" in message:
        _, _, tail = message.partition("cmd=")
        last_cmd = tail.split(":", 1)[0].strip() or None
    if "connect_failed:" in lower_message and "timed out" in lower_message:
        return f"Timed out while connecting to{host_text or ' device'}."
    if "timed out" in lower_message:
        if last_cmd:
            return f"Timed out while communicating with{host_text or ' device'} (last command: {last_cmd})."
        return f"Timed out while communicating with{host_text or ' device'}."
    if "connection refused" in lower_message:
        return f"Connection refused by{host_text or ' device'}."
    if "getaddrinfo failed" in lower_message or "name or service not known" in lower_message:
        return f"Host lookup failed for{host_text or ' device'}."
    if "transport_not_connected" in lower_message:
        return f"Transport is not connected for{host_text or ' device'}."
    if isinstance(exc, Sm15CommandError):
        return f"SM15 rejected the command: {exc.message}"
    if host and host not in message:
        return f"{host}: {message}"
    return message


