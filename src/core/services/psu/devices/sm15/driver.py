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
            try:
                self.device_max_negative_current_a = self._query_float("SOURce:CURrent:NEGative:MAXimum?")
            except Exception:
                logger.warning("SM15 SOURce:CURrent:NEGative:MAXimum? failed; negative current limit unknown")
                self.device_max_negative_current_a = None

            # Use the documented token "REMote" (not "Ethernet" which is only an
            # explanatory alias in the manual and rejected by stricter firmware).
            self._write("SYSTem:REMote:CV REMote")
            self._write("SYSTem:REMote:CC REMote")
            self._write("SYSTem:REMote:CP REMote")
            # Flush any parser errors produced by the remote-source commands immediately
            # so they don't pollute later readback error checks.
            self._flush_error_queue("after SYSTem:REMote:* setup")

            if self.verify_remote:
                # Query each remote-source channel independently.  On the SM15 (non-K)
                # not all channels may be supported; a timeout or communication error on
                # a query means the channel is absent - log a warning and skip.
                # Only raise if a response is received but does not contain "REM".
                channel_results: dict[str, str | None] = {}
                for src, cmd in [
                    ("CV", "SYSTem:REMote:CV?"),
                    ("CC", "SYSTem:REMote:CC?"),
                    ("CP", "SYSTem:REMote:CP?"),
                ]:
                    try:
                        channel_results[src] = self._query(cmd).strip().upper()
                    except PsuCommunicationError as exc:
                        logger.warning(
                            "SM15 verify_remote: %s query failed (channel may be unsupported on this model): %s",
                            cmd, exc,
                        )
                        channel_results[src] = None
                cv = channel_results.get("CV")
                cc = channel_results.get("CC")
                cp = channel_results.get("CP")
                logger.info(
                    "SM15 remote verify endpoint=%s CV=%s CC=%s CP=%s",
                    self._endpoint(), cv, cc, cp,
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
        # Any valid command resets the watchdog timer; use WATchdog? as a low-noise
        # heartbeat rather than re-sending SET,<ms> on every tick (which adds parser
        # exposure and is redundant per the manual).
        if self.watchdog_ms is not None and self.connected:
            self._query("SYSTem:COMmunicate:WATchdog?")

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
        try:
            reg_a = self._query_int("STATus:REGister:A?")
            reg_b = self._query_int("STATus:REGister:B?")
        except Exception as exc:
            logger.debug("SM15 status register query failed: %s", exc)

        # Derive mode from register A when available (bits 0=CV, 1=CC, 2=CP).
        if not output_on:
            mode = "OFF"
        elif reg_a is not None:
            if reg_a & 0x02:
                mode = "CC"
            elif reg_a & 0x01:
                mode = "CV"
            elif reg_a & 0x04:
                mode = "CP"
            else:
                mode = "ON"
        else:
            mode = "CC"

        # Warn if remote control bits in Reg B are not set (CV=bit0, CC=bit1, CP=bit2).
        if reg_b is not None and output_on:
            if not (reg_b & 0x07):
                warnings.append("Remote control not active (STATus:REGister:B bits 0-2 clear)")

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

