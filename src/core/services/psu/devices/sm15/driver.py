from __future__ import annotations

import logging

from ..base import AbstractPsuDevice, PsuDeviceReadback
from .transport import PsuCommunicationError, PsuProtocolError, PsuTransport, Sm15VisaTransport

logger = logging.getLogger("src.core.services.psu.devices")


class Sm15CommandError(RuntimeError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"SM15 error {code}: {message}")
        self.code = int(code)
        self.message = str(message)


class Sm15Device(AbstractPsuDevice):
    def __init__(
        self,
        *,
        host: str,
        port: int = 8462,
        max_output_current_a: float,
        voltage_compliance_v: float,
        watchdog_ms: int | None = 1000,
        timeout_s: float = 2.0,
        verify_remote: bool = True,
        poll_errors_after_write: bool = False,
        allow_negative_current: bool = False,
        transport: PsuTransport | None = None,
    ) -> None:
        self.host = str(host)
        self.port = int(port)
        self.max_output_current_a = max(0.0, float(max_output_current_a))
        self.voltage_compliance_v = max(0.0, float(voltage_compliance_v))
        self.watchdog_ms = None if watchdog_ms is None else int(watchdog_ms)
        self.verify_remote = bool(verify_remote)
        self.poll_errors_after_write = bool(poll_errors_after_write)
        self.allow_negative_current = bool(allow_negative_current)
        self.transport: PsuTransport = transport or Sm15VisaTransport(self.host, port=self.port, timeout_s=timeout_s)
        self.connected = False
        self.output_enabled = False
        self.current_setpoint_a = 0.0
        self.negative_current_setpoint_a = 0.0
        self._cached_idn: str | None = None
        self.device_max_current_a: float | None = None
        self.device_max_voltage_v: float | None = None
        self.device_max_negative_current_a: float | None = None
        self._configured_voltage_v: float = self.voltage_compliance_v
        self._programmed_voltage_limit_v: float = 0.0
        self._current_programming_scale: float = 1.0
        self._negative_current_programming_scale: float = 1.0
        self._voltage_programming_scale: float = 1.0
        self._uses_scaled_programming = False
        self._supports_remote_cp = False
        # Last SCPI error seen; only populated via explicit error queue reads (not in readback).
        self._last_error_code: int = 0
        self._last_error_message: str = ""

    def _endpoint(self) -> str:
        return f"{self.host}:{self.port}"

    def connect(self) -> None:
        timeout_s = getattr(self.transport, "timeout_s", None)
        timeout_text = f"{float(timeout_s):.2f}" if isinstance(timeout_s, (int, float)) else "n/a"
        logger.info(
            "SM15 device connect start endpoint=%s timeout_s=%s verify_remote=%s",
            self._endpoint(),
            timeout_text,
            self.verify_remote,
        )
        try:
            self.transport.connect()
            self.connected = True
            self._write("*CLS")
            self._cached_idn = self._query("*IDN?")
            self.device_max_current_a = self._query_float("SOURce:CURrent:MAXimum?")
            self.device_max_voltage_v = self._query_float("SOURce:VOLtage:MAXimum?")
            if self.allow_negative_current:
                try:
                    self.device_max_negative_current_a = self._query_float("SOURce:CURrent:NEGative:MAXimum?")
                except Exception:
                    logger.warning("SM15 SOURce:CURrent:NEGative:MAXimum? failed; negative current limit unknown")
                    self.device_max_negative_current_a = None
            else:
                self.device_max_negative_current_a = None
            self._configure_programming_scales()

            # Use the documented token "REMote" (not "Ethernet" which is only an
            # explanatory alias in the manual and rejected by stricter firmware).
            self._write("SYSTem:REMote:CV REMote")
            self._write("SYSTem:REMote:CC REMote")

            if self.verify_remote:
                # Only verify the known-good remote channels during connect. CP remote
                # support is firmware/model dependent and must not fail first-pass bring-up.
                channel_results: dict[str, str | None] = {}
                for src, cmd in [
                    ("CV", "SYSTem:REMote:CV?"),
                    ("CC", "SYSTem:REMote:CC?"),
                ]:
                    try:
                        channel_results[src] = self._query(cmd).strip().upper()
                    except PsuCommunicationError as exc:
                        logger.warning(
                            "SM15 verify_remote: %s query failed during connect: %s",
                            cmd, exc,
                        )
                        channel_results[src] = None
                cv = channel_results.get("CV")
                cc = channel_results.get("CC")
                logger.info(
                    "SM15 remote verify endpoint=%s CV=%s CC=%s",
                    self._endpoint(), cv, cc,
                )
                failed = [
                    f"{src}={val}"
                    for src, val in channel_results.items()
                    if val is not None and "REM" not in val
                ]
                if failed:
                    raise RuntimeError(
                        f"Remote source verify failed: {', '.join(failed)}. "
                        "Unit may still be under front-panel control."
                    )

            self._write("SYSTem:RSD OFF")
            self._write(f"SOURce:VOLtage {self._fmt(self._programmed_voltage_limit_v)}")
            self._write("SOURce:CURrent 0.0000")
            if self.allow_negative_current:
                self._write("SOURce:CURrent:NEGative 0.0000")
            self._write("OUTPut OFF")
            self.output_enabled = False
            self.current_setpoint_a = 0.0
            self.negative_current_setpoint_a = 0.0
            if self.watchdog_ms is not None:
                if not (20 <= self.watchdog_ms <= 10000):
                    raise ValueError("watchdog_ms must be in [20, 10000]")
                self._write(f"SYSTem:COMmunicate:WATchdog SET,{self.watchdog_ms}")
            logger.info(
                "SM15 device connected endpoint=%s idn=%s max_current_a=%s max_voltage_v=%s max_negative_current_a=%s",
                self._endpoint(),
                self._cached_idn or "-",
                self.device_max_current_a,
                self.device_max_voltage_v,
                self.device_max_negative_current_a,
            )
        except Exception:
            logger.exception("SM15 device connect failed endpoint=%s", self._endpoint())
            try:
                self.close()
            except Exception:
                pass
            raise

    def close(self) -> None:
        logger.info("SM15 device close endpoint=%s connected=%s", self._endpoint(), self.connected)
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
            logger.info("SM15 device closed endpoint=%s", self._endpoint())

    def enable_output(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self._write(f"OUTPut {'ON' if enabled else 'OFF'}")
        self.output_enabled = enabled
        if not enabled:
            self.current_setpoint_a = 0.0
            self.negative_current_setpoint_a = 0.0
            self._write("SOURce:CURrent 0.0000")
            if self.allow_negative_current:
                self._write("SOURce:CURrent:NEGative 0.0000")

    def set_current_reference(self, amps: float) -> None:
        amps = float(amps)
        if amps < 0.0:
            if not self.allow_negative_current:
                raise ValueError("negative current disabled in first-pass driver")
            negative_amps = abs(amps)
            if self.device_max_negative_current_a is not None and negative_amps > self.device_max_negative_current_a:
                raise ValueError(
                    f"negative current {amps} A exceeds device sink capability "
                    f"{self.device_max_negative_current_a} A"
                )
        if abs(amps) > self.max_output_current_a:
            raise ValueError(f"current exceeds max_output_current_a: {amps}")

        if amps >= 0.0:
            programmed_amps = self._to_programmed_current(amps)
            self._write(f"SOURce:CURrent {self._fmt(programmed_amps)}")
            if self.allow_negative_current:
                self._write("SOURce:CURrent:NEGative 0.0000")
            self.current_setpoint_a = amps
            self.negative_current_setpoint_a = 0.0
        else:
            negative_amps = abs(amps)
            programmed_negative_amps = self._to_programmed_negative_current(negative_amps)
            self._write("SOURce:CURrent 0.0000")
            self._write(f"SOURce:CURrent:NEGative {self._fmt(programmed_negative_amps)}")
            self.current_setpoint_a = 0.0
            self.negative_current_setpoint_a = negative_amps

    def tick(self, dt_s: float) -> None:
        _ = float(dt_s)
        # Do not emit watchdog heartbeat queries in the control loop. Some firmware
        # variants time out on WATchdog?, and the normal command/readback traffic is
        # already sufficient to keep communication active during ramps.

    def readback(self) -> PsuDeviceReadback:
        current_set = self.current_setpoint_a
        output_on = self._query_bool("OUTPut?")
        current_meas = self._query_float("MEASure:CURrent?")
        voltage_meas = self._query_float("MEASure:VOLtage?")
        power_meas = current_meas * voltage_meas

        # Query status registers for real mode information.
        # STATus:REGister:A — operating mode (CV/CC/CP bits) and protection state.
        # STATus:REGister:B — remote control status (Rem CV / Rem CC / Rem CP bits).
        # We include raw values for diagnostics; bit layout per SM15K manual P0151.
        reg_a: int | None = None
        reg_b: int | None = None
        warnings: list[str] = []
        mode = "ON" if output_on else "OFF"

        # Only surface the last explicitly polled error (populated by poll_errors_after_write
        # or _flush_error_queue calls). Never destructively drain SYSTem:ERRor? here.
        comm_log = self.transport.comm_log_snapshot()

        return PsuDeviceReadback(
            output_enabled=output_on,
            current_setpoint_a=current_set,
            current_readback_a=current_meas,
            voltage_readback_v=voltage_meas,
            power_readback_w=power_meas,
            mode=mode,
            status={
                "connected": self.connected,
                "host": self.host,
                "idn": self._cached_idn,
                "output_enabled": output_on,
                "device_max_current_a": self.device_max_current_a,
                "device_max_voltage_v": self.device_max_voltage_v,
                "device_max_negative_current_a": self.device_max_negative_current_a,
                "uses_scaled_programming": self._uses_scaled_programming,
                "current_programming_scale": self._current_programming_scale,
                "voltage_programming_scale": self._voltage_programming_scale,
                "programmed_voltage_limit_v": self._programmed_voltage_limit_v,
                "supports_remote_cp": self._supports_remote_cp,
                "last_error_code": self._last_error_code,
                "last_error_message": self._last_error_message,
                "status_reg_a": reg_a,
                "status_reg_b": reg_b,
                "warnings": warnings,
                "comm_log": comm_log,
            },
        )

    def comm_log_snapshot(self) -> list[str]:
        return self.transport.comm_log_snapshot()

    def _write(self, command: str) -> None:
        self.transport.write(command)
        if self.poll_errors_after_write:
            self._raise_if_error_queued()

    def _query(self, command: str) -> str:
        return self.transport.query(command)

    def _query_bool(self, command: str) -> bool:
        raw = self.transport.query(command)
        return raw.strip() in ("1", "ON", "On", "on")

    def _query_float(self, command: str) -> float:
        raw = self._query(command)
        try:
            return float(raw.strip())
        except ValueError as exc:
            raise PsuProtocolError(f"expected float response for {command!r}, got {raw!r}") from exc

    def _query_int(self, command: str) -> int:
        raw = self._query(command)
        try:
            return int(float(raw.strip()))
        except (ValueError, OverflowError) as exc:
            raise PsuProtocolError(f"expected integer response for {command!r}, got {raw!r}") from exc

    def _raise_if_error_queued(self) -> None:
        code, message = self._query_error_queue()
        if code == 0:
            return
        self._last_error_code = code
        self._last_error_message = message
        raise Sm15CommandError(code, message)

    def _flush_error_queue(self, context: str = "") -> None:
        """Drain up to 10 queued SCPI errors, log them, and store the last one.
        Use immediately after write sequences that may have produced parser errors,
        so errors are attributed to the correct command group and not consumed later
        by an unrelated code path.
        """
        for _ in range(10):
            try:
                code, message = self._query_error_queue()
            except Exception as exc:
                logger.debug("SM15 _flush_error_queue query failed context=%s: %s", context, exc)
                break
            if code == 0:
                break
            self._last_error_code = code
            self._last_error_message = message
            logger.warning(
                "SM15 SCPI error context=%s code=%d message=%s",
                context, code, message,
            )

    def _query_error_queue(self) -> tuple[int, str]:
        raw = self.transport.query("SYSTem:ERRor?")
        return self._parse_error_queue_response(raw)

    @staticmethod
    def _parse_error_queue_response(raw: str) -> tuple[int, str]:
        text = str(raw).strip()
        code_part, separator, msg_part = text.partition(",")
        if not separator:
            raise PsuProtocolError(f"malformed error queue response: {text!r}")
        try:
            code = int(code_part.strip().lstrip("+"))
        except ValueError as exc:
            raise PsuProtocolError(f"malformed error code in response: {text!r}") from exc
        return code, msg_part.strip().strip('"')

    @staticmethod
    def _fmt(value: float) -> str:
        return f"{float(value):.4f}"

    def _configure_programming_scales(self) -> None:
        current_limit = max(0.0, float(self.max_output_current_a))
        voltage_limit = max(0.0, float(self.voltage_compliance_v))
        reported_current_max = max(0.0, float(self.device_max_current_a or 0.0))
        reported_voltage_max = max(0.0, float(self.device_max_voltage_v or 0.0))
        reported_negative_current_max = max(0.0, float(self.device_max_negative_current_a or 0.0))

        if current_limit > 0.0 and reported_current_max > 0.0 and current_limit > (reported_current_max * 1.25):
            self._current_programming_scale = reported_current_max / current_limit
            self._uses_scaled_programming = True
            logger.warning(
                "SM15 endpoint=%s reported current max %.4f below configured current limit %.4f; "
                "using scaled current programming factor %.8f",
                self._endpoint(),
                reported_current_max,
                current_limit,
                self._current_programming_scale,
            )
        else:
            self._current_programming_scale = 1.0

        if (
            self.allow_negative_current
            and current_limit > 0.0
            and reported_negative_current_max > 0.0
            and current_limit > (reported_negative_current_max * 1.25)
        ):
            self._negative_current_programming_scale = reported_negative_current_max / current_limit
            self._uses_scaled_programming = True
        else:
            self._negative_current_programming_scale = self._current_programming_scale

        if voltage_limit > 0.0 and reported_voltage_max > 0.0 and voltage_limit > (reported_voltage_max * 1.25):
            self._voltage_programming_scale = reported_voltage_max / voltage_limit
            self._uses_scaled_programming = True
            logger.warning(
                "SM15 endpoint=%s reported voltage max %.4f below configured compliance %.4f; "
                "using scaled voltage programming factor %.8f",
                self._endpoint(),
                reported_voltage_max,
                voltage_limit,
                self._voltage_programming_scale,
            )
        else:
            self._voltage_programming_scale = 1.0

        if self._voltage_programming_scale == 1.0:
            self._configured_voltage_v = min(voltage_limit, reported_voltage_max) if reported_voltage_max > 0.0 else voltage_limit
            if reported_voltage_max > 0.0 and self._configured_voltage_v < voltage_limit:
                logger.warning(
                    "SM15 requested compliance %.4f V exceeds device maximum %.4f V; clamping",
                    voltage_limit,
                    reported_voltage_max,
                )
            self._programmed_voltage_limit_v = self._configured_voltage_v
        else:
            self._configured_voltage_v = voltage_limit
            self._programmed_voltage_limit_v = voltage_limit * self._voltage_programming_scale

    def _to_programmed_current(self, amps: float) -> float:
        return float(amps) * self._current_programming_scale

    def _to_programmed_negative_current(self, amps: float) -> float:
        return float(amps) * self._negative_current_programming_scale

