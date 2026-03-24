from __future__ import annotations

import math
import socket
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from .contracts import PsuSessionDevice


@dataclass(frozen=True)
class PsuDeviceReadback:
    output_enabled: bool
    current_setpoint_a: float
    current_readback_a: float
    voltage_readback_v: float
    power_readback_w: float
    mode: str
    status: dict[str, Any]


class AbstractPsuDevice(ABC):
    @abstractmethod
    def connect(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def enable_output(self, enabled: bool) -> None:
        raise NotImplementedError

    @abstractmethod
    def set_current_reference(self, amps: float) -> None:
        raise NotImplementedError

    @abstractmethod
    def tick(self, dt_s: float) -> None:
        raise NotImplementedError

    @abstractmethod
    def readback(self) -> PsuDeviceReadback:
        raise NotImplementedError


class SimulatedSm15Device(AbstractPsuDevice):
    def __init__(self, *, max_output_current_a: float, time_constant_s: float = 0.75) -> None:
        self.max_output_current_a = max(0.01, float(max_output_current_a))
        self.time_constant_s = max(0.05, float(time_constant_s))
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


class PsuProtocolError(RuntimeError):
    pass


class PsuCommunicationError(RuntimeError):
    pass


class Sm15CommandError(RuntimeError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"SM15 error {code}: {message}")
        self.code = int(code)
        self.message = str(message)


@dataclass(frozen=True)
class Sm15StatusRegisters:
    register_a_raw: int
    register_b_raw: int
    cv_mode: bool
    cc_mode: bool
    cp_mode: bool
    v_limit: bool
    i_limit: bool
    p_limit: bool
    dc_fail: bool
    over_temperature: bool
    ac_fail: bool
    interlock: bool
    rsd: bool
    output_on: bool
    frontpanel_lock: bool
    remote_cv: bool
    remote_cc: bool
    remote_cp: bool
    program_running: bool
    wait_for_trigger: bool
    voltage_output_overload: bool
    current_output_overload: bool
    voltage_program_overload: bool
    current_program_overload: bool
    protection_active: bool
    program_open_end_error: bool

    @staticmethod
    def _bit(value: int, n: int) -> bool:
        return bool(value & (1 << n))

    @classmethod
    def from_registers(cls, reg_a: int, reg_b: int) -> "Sm15StatusRegisters":
        return cls(
            register_a_raw=reg_a,
            register_b_raw=reg_b,
            cv_mode=cls._bit(reg_a, 0),
            cc_mode=cls._bit(reg_a, 1),
            cp_mode=cls._bit(reg_a, 2),
            v_limit=cls._bit(reg_a, 3),
            i_limit=cls._bit(reg_a, 4),
            p_limit=cls._bit(reg_a, 5),
            dc_fail=cls._bit(reg_a, 6),
            over_temperature=cls._bit(reg_a, 8),
            ac_fail=cls._bit(reg_a, 10),
            interlock=cls._bit(reg_a, 11),
            rsd=cls._bit(reg_a, 12),
            output_on=cls._bit(reg_a, 13),
            frontpanel_lock=cls._bit(reg_a, 14),
            remote_cv=cls._bit(reg_b, 0),
            remote_cc=cls._bit(reg_b, 1),
            remote_cp=cls._bit(reg_b, 2),
            program_running=cls._bit(reg_b, 3),
            wait_for_trigger=cls._bit(reg_b, 4),
            voltage_output_overload=cls._bit(reg_b, 7),
            current_output_overload=cls._bit(reg_b, 8),
            voltage_program_overload=cls._bit(reg_b, 10),
            current_program_overload=cls._bit(reg_b, 11),
            protection_active=cls._bit(reg_b, 14),
            program_open_end_error=cls._bit(reg_b, 15),
        )


class Sm15Transport:
    def __init__(
        self,
        host: str,
        *,
        port: int = 8462,
        timeout_s: float = 1.0,
        terminator: bytes = b"\n",
    ) -> None:
        self.host = str(host)
        self.port = int(port)
        self.timeout_s = float(timeout_s)
        self.terminator = bytes(terminator)
        self._sock: socket.socket | None = None
        self._file: Any | None = None
        self._lock = threading.RLock()

    def connect(self) -> None:
        with self._lock:
            if self._sock is not None:
                return
            try:
                sock = socket.create_connection((self.host, self.port), timeout=self.timeout_s)
                sock.settimeout(self.timeout_s)
                self._sock = sock
                self._file = sock.makefile("rwb", buffering=0)
            except OSError as exc:
                self._sock = None
                self._file = None
                raise PsuCommunicationError(
                    f"connect_failed:{self.host}:{self.port}:{exc}"
                ) from exc

    def close(self) -> None:
        with self._lock:
            try:
                if self._file is not None:
                    self._file.close()
            finally:
                self._file = None
                if self._sock is not None:
                    self._sock.close()
                self._sock = None

    def write(self, command: str) -> None:
        payload = self._encode_command(command)
        with self._lock:
            if self._file is None:
                raise PsuCommunicationError("transport_not_connected")
            try:
                self._file.write(payload)
            except OSError as exc:
                raise PsuCommunicationError(f"write_failed: {exc}") from exc

    def query(self, command: str) -> str:
        payload = self._encode_command(command)
        with self._lock:
            if self._file is None:
                raise PsuCommunicationError("transport_not_connected")
            try:
                self._file.write(payload)
                raw = self._file.readline()
            except OSError as exc:
                raise PsuCommunicationError(f"query_failed: {exc}") from exc
        if raw == b"":
            raise PsuCommunicationError("empty_response")
        return raw.decode("ascii", errors="strict").rstrip("\r\n")

    def _encode_command(self, command: str) -> bytes:
        cmd = str(command).strip()
        if not cmd:
            raise PsuProtocolError("empty_command")
        if "\n" in cmd or "\r" in cmd:
            raise PsuProtocolError("command_must_not_contain_linebreaks")
        return cmd.encode("ascii", errors="strict") + self.terminator


class Sm15Device(AbstractPsuDevice):
    def __init__(
        self,
        *,
        host: str,
        max_output_current_a: float,
        voltage_compliance_v: float,
        watchdog_ms: int | None = 1000,
        timeout_s: float = 1.0,
        verify_remote: bool = True,
        poll_errors_after_write: bool = True,
        allow_negative_current: bool = False,
    ) -> None:
        self.host = str(host)
        self.max_output_current_a = max(0.0, float(max_output_current_a))
        self.voltage_compliance_v = max(0.0, float(voltage_compliance_v))
        self.watchdog_ms = None if watchdog_ms is None else int(watchdog_ms)
        self.verify_remote = bool(verify_remote)
        self.poll_errors_after_write = bool(poll_errors_after_write)
        self.allow_negative_current = bool(allow_negative_current)
        self.transport = Sm15Transport(host, port=8462, timeout_s=timeout_s)
        self.connected = False
        self.output_enabled = False
        self.current_setpoint_a = 0.0
        self.negative_current_setpoint_a = 0.0
        self._cached_idn: str | None = None

    def connect(self) -> None:
        try:
            self.transport.connect()
            self.connected = True
            self._write("*CLS")
            self._cached_idn = self._query("*IDN?")
            self._write("SYSTem:REMote:CV Ethernet")
            self._write("SYSTem:REMote:CC Ethernet")
            self._write("SYSTem:REMote:CP Ethernet")
            self._write("SYSTem:RSD OFF")
            self._write(f"SOURce:VOLtage {self._fmt(self.voltage_compliance_v)}")
            self._write("SOURce:CURrent 0.0000")
            self._write("SOURce:CURrent:NEGative 0.0000")
            self._write("OUTPut OFF")
            self.output_enabled = False
            self.current_setpoint_a = 0.0
            self.negative_current_setpoint_a = 0.0
            if self.watchdog_ms is not None:
                if not (20 <= self.watchdog_ms <= 10000):
                    raise ValueError("watchdog_ms must be in [20, 10000]")
                self._write(f"SYSTem:COMmunicate:WATchdog SET,{self.watchdog_ms}")
            if self.verify_remote:
                status = self._read_status_registers()
                if not (status.remote_cv and status.remote_cc and status.remote_cp):
                    raise PsuProtocolError("remote_ownership_not_acquired")
        except Exception:
            try:
                self.close()
            except Exception:
                pass
            raise

    def close(self) -> None:
        try:
            if self.connected:
                try:
                    self.enable_output(False)
                finally:
                    if self.watchdog_ms is not None:
                        try:
                            self._write("SYSTem:COMmunicate:WATchdog STOP")
                        except Exception:
                            pass
        finally:
            self.transport.close()
            self.connected = False
            self.output_enabled = False

    def enable_output(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self._write(f"OUTPut {'ON' if enabled else 'OFF'}")
        self.output_enabled = enabled
        if not enabled:
            self.current_setpoint_a = 0.0
            self.negative_current_setpoint_a = 0.0
            self._write("SOURce:CURrent 0.0000")
            self._write("SOURce:CURrent:NEGative 0.0000")

    def set_current_reference(self, amps: float) -> None:
        amps = float(amps)
        if amps < 0.0 and not self.allow_negative_current:
            raise ValueError("negative current disabled in first-pass driver")
        if abs(amps) > self.max_output_current_a:
            raise ValueError(f"current exceeds max_output_current_a: {amps}")

        if amps >= 0.0:
            self._write(f"SOURce:CURrent {self._fmt(amps)}")
            self._write("SOURce:CURrent:NEGative 0.0000")
            self.current_setpoint_a = amps
            self.negative_current_setpoint_a = 0.0
        else:
            negative_amps = abs(amps)
            self._write("SOURce:CURrent 0.0000")
            self._write(f"SOURce:CURrent:NEGative {self._fmt(negative_amps)}")
            self.current_setpoint_a = 0.0
            self.negative_current_setpoint_a = negative_amps

    def tick(self, dt_s: float) -> None:
        _ = float(dt_s)
        if self.watchdog_ms is not None and self.connected:
            self._write(f"SYSTem:COMmunicate:WATchdog SET,{self.watchdog_ms}")

    def readback(self) -> PsuDeviceReadback:
        current_set = self._query_float("SOURce:CURrent?")
        current_meas = self._query_float("MEASure:CURrent?")
        voltage_meas = self._query_float("MEASure:VOLtage?")
        power_meas = self._query_float("MEASure:POWer?")
        status = self._read_status_registers()

        if status.cc_mode:
            mode = "CC"
        elif status.cv_mode:
            mode = "CV"
        elif status.cp_mode:
            mode = "CP"
        elif status.output_on:
            mode = "ON"
        else:
            mode = "OFF"

        status_dict: dict[str, Any] = {
            "connected": self.connected,
            "host": self.host,
            "idn": self._cached_idn,
            "remote_cv": status.remote_cv,
            "remote_cc": status.remote_cc,
            "remote_cp": status.remote_cp,
            "cc_mode": status.cc_mode,
            "cv_mode": status.cv_mode,
            "cp_mode": status.cp_mode,
            "v_limit": status.v_limit,
            "i_limit": status.i_limit,
            "p_limit": status.p_limit,
            "dc_fail": status.dc_fail,
            "over_temperature": status.over_temperature,
            "ac_fail": status.ac_fail,
            "interlock": status.interlock,
            "rsd": status.rsd,
            "output_enabled": status.output_on,
            "protection_active": status.protection_active,
            "voltage_output_overload": status.voltage_output_overload,
            "current_output_overload": status.current_output_overload,
            "voltage_program_overload": status.voltage_program_overload,
            "current_program_overload": status.current_program_overload,
            "register_a": status.register_a_raw,
            "register_b": status.register_b_raw,
        }

        return PsuDeviceReadback(
            output_enabled=status.output_on,
            current_setpoint_a=current_set,
            current_readback_a=current_meas,
            voltage_readback_v=voltage_meas,
            power_readback_w=power_meas,
            mode=mode,
            status=status_dict,
        )

    def _read_status_registers(self) -> Sm15StatusRegisters:
        reg_a = self._query_int("STATus:REGister:A?")
        reg_b = self._query_int("STATus:REGister:B?")
        return Sm15StatusRegisters.from_registers(reg_a, reg_b)

    def _write(self, command: str) -> None:
        self.transport.write(command)
        if self.poll_errors_after_write:
            self._raise_if_error_queued()

    def _query(self, command: str) -> str:
        value = self.transport.query(command)
        self._raise_if_error_queued()
        return value

    def _query_float(self, command: str) -> float:
        raw = self._query(command)
        try:
            return float(raw)
        except ValueError as exc:
            raise PsuProtocolError(f"expected float response for {command!r}, got {raw!r}") from exc

    def _query_int(self, command: str) -> int:
        raw = self._query(command)
        try:
            return int(raw)
        except ValueError as exc:
            raise PsuProtocolError(f"expected int response for {command!r}, got {raw!r}") from exc

    def _raise_if_error_queued(self) -> None:
        raw = self.transport.query("SYSTem:ERRor?")
        text = raw.strip()
        if text == "0,None":
            return
        code_part, separator, msg_part = text.partition(",")
        if not separator:
            raise PsuProtocolError(f"malformed error queue response: {text!r}")
        try:
            code = int(code_part.strip())
        except ValueError as exc:
            raise PsuProtocolError(f"malformed error code in response: {text!r}") from exc
        raise Sm15CommandError(code, msg_part.strip())

    @staticmethod
    def _fmt(value: float) -> str:
        return f"{float(value):.4f}"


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
        member_count = len(self._members)
        requested_per_member = amps / float(member_count)
        self._last_requested_current_a = amps
        self._aggregate_limit_hit = False
        try:
            for member in self._members:
                limit = abs(member.spec.max_output_current_a)
                command = max(-limit, min(limit, requested_per_member))
                if abs(command - requested_per_member) > 1e-9:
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
                "distribution": "equal_split",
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


def create_psu_device(device_type: str, *, max_output_current_a: float, options: dict[str, Any]) -> AbstractPsuDevice:
    normalized = str(device_type or "").strip().lower()
    if normalized == "simulated_sm15":
        return SimulatedSm15Device(
            max_output_current_a=max_output_current_a,
            time_constant_s=float(options.get("time_constant_s", 0.75)),
        )
    if normalized == "sm15":
        return Sm15Device(
            host=str(options["host"]),
            max_output_current_a=max_output_current_a,
            voltage_compliance_v=float(options["voltage_compliance_v"]),
            watchdog_ms=None if options.get("watchdog_ms") in {None, ""} else int(options["watchdog_ms"]),
            timeout_s=float(options.get("timeout_s", 1.0)),
            verify_remote=bool(options.get("verify_remote", True)),
            poll_errors_after_write=bool(options.get("poll_errors_after_write", True)),
            allow_negative_current=bool(options.get("allow_negative_current", False)),
        )
    raise ValueError(f"Unsupported PSU device type: {device_type}")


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
        host = str(spec.device_options.get("host") or "")
        result: dict[str, Any] = {
            "device_id": spec.device_id,
            "device_type": spec.device_type,
            "host": host or None,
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
            result["message"] = describe_psu_exception(exc, host=host)
            result["status"] = {"error": result["message"]}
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
            f"{item['device_id']}: {item['message']}"
            for item in device_results
            if not bool(item.get("ok"))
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
    device_types = {device.device_type for device in devices}
    if len(device_types) == 1:
        only = next(iter(device_types))
        return only if len(devices) == 1 else f"{only}_group"
    return "psu_group"


def describe_psu_exception(exc: Exception, *, host: str | None = None) -> str:
    message = str(exc).strip() or exc.__class__.__name__
    lower_message = message.lower()
    host_text = f" {host}" if host else ""
    if "connect_failed:" in lower_message and "timed out" in lower_message:
        return f"Timed out while connecting to{host_text or ' device'}."
    if "timed out" in lower_message:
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
