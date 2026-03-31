from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterable

from PyQt5 import QtCore

from src.core.services.common.protocol import (
    COMMAND_START_RUN,
    COMMAND_STATUS,
    SupervisorClientError,
    ensure_supervisor_running,
    send_supervisor_command,
)
from src.core.services.common.status_snapshot import service_ready, service_state
from src.core.utilities.csv_verticalize import (
    CsvVerticalizationCancelled,
    verticalize_csv_output,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StartErrorPresentation:
    title: str
    message: str
    details: str | None = None


@dataclass(frozen=True)
class AcquisitionStartResult:
    outcome: str
    status: dict[str, Any] | None = None
    presentation: StartErrorPresentation | None = None
    delayed_ack: bool = False
    status_message: str | None = None


def _sanitize_resource_id_label(resource: str) -> str:
    label = str(resource or "").strip().replace(" ", "")
    if label.upper().endswith("::INSTR"):
        label = label[:-7]
    return label or "UNKNOWN"


def _normalize_driver_id_label(driver_key: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", str(driver_key or "unknown"))
    return (cleaned or "UNKNOWN").upper()


def _parse_tcpip_suffix(resource: str) -> str | None:
    match = re.search(r"(?<!\d)(\d{1,3}(?:\.\d{1,3}){3})(?!\d)", str(resource or ""))
    if not match:
        return None
    octets = match.group(1).split(".")
    if len(octets) != 4:
        return None
    try:
        parts = [int(part) for part in octets]
    except ValueError:
        return None
    if any(part < 0 or part > 255 for part in parts):
        return None
    # DIP-style split: bus byte + device byte (last two bytes of IPv4)
    return f"TCPIP:{parts[2]}.{parts[3]}"


def _parse_gpib_suffix(resource: str) -> str | None:
    # Example: GPIB1::12::INSTR -> GPIB:1:12
    match = re.match(
        r"^\s*GPIB(?P<bus>\d*)::(?P<device>\d+)(?:::.*)?\s*$",
        str(resource or ""),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    bus = int(match.group("bus") or "0")
    device = int(match.group("device"))
    return f"GPIB:{bus}:{device}"


def _build_transport_id_suffix(resource: str) -> str:
    resource_text = str(resource or "").strip()
    upper = resource_text.upper()
    if upper.startswith("TCPIP"):
        parsed = _parse_tcpip_suffix(resource_text)
        return parsed or "TCPIP"
    if upper.startswith("GPIB"):
        parsed = _parse_gpib_suffix(resource_text)
        return parsed or "GPIB"
    return _sanitize_resource_id_label(resource_text)


def _build_default_device_id(driver_key: str, resource: str, used_ids: set[str]) -> str:
    base = f"{_normalize_driver_id_label(driver_key)}_{_build_transport_id_suffix(resource)}"
    candidate = base
    suffix = 2
    while candidate in used_ids:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used_ids.add(candidate)
    return candidate


def _format_preflight_failure_entry(issue: dict) -> str:
    stage = str(issue.get("stage") or "preflight")
    code = str(issue.get("code") or "unknown_issue")
    device_id = str(issue.get("device_id") or "").strip()
    channel = str(issue.get("channel") or "").strip()
    signal_ids = issue.get("signal_ids")
    signal_part = ""
    if isinstance(signal_ids, list):
        normalized_signal_ids = [str(item).strip() for item in signal_ids if str(item).strip()]
        if normalized_signal_ids:
            signal_part = f" signals={','.join(normalized_signal_ids)}"

    location_parts: list[str] = []
    if device_id:
        location_parts.append(f"device={device_id}")
    if channel:
        location_parts.append(f"channel={channel}")
    location_text = f" ({', '.join(location_parts)})" if location_parts else ""
    message = str(issue.get("message") or "Preflight validation issue.")
    details = str(issue.get("details") or "").strip()
    parts = [f"[{stage}/{code}]{location_text}{signal_part} {message}"]
    if details:
        parts.append(f"  details: {details}")
    return "\n".join(parts)


def map_start_error_response(response: dict | None) -> StartErrorPresentation:
    if isinstance(response, dict) and response.get("error") == "preflight_failed":
        preflight = response.get("preflight")
        summary = str(response.get("message") or "").strip()
        details_lines: list[str] = []
        if isinstance(preflight, dict):
            preflight_summary = str(preflight.get("summary") or "").strip()
            if preflight_summary and preflight_summary != summary:
                details_lines.append(preflight_summary)
            issues = preflight.get("issues")
            if isinstance(issues, list):
                for issue in issues[:25]:
                    if isinstance(issue, dict):
                        details_lines.append(_format_preflight_failure_entry(issue))
            if isinstance(issues, list) and len(issues) > 25:
                details_lines.append(f"... {len(issues) - 25} additional issue(s) omitted")
        if not summary:
            summary = "Acquisition startup preflight failed. Fix the reported device/signal issues and retry."
        return StartErrorPresentation(
            title="Acquisition Preflight Failed",
            message=summary,
            details="\n".join(details_lines) if details_lines else None,
        )

    error = response.get("error") if isinstance(response, dict) else None
    return map_start_error(error)


def map_start_error(error: str | None) -> StartErrorPresentation:
    raw = str(error or "").strip()
    lowered = raw.lower()
    if raw == "run_already_active":
        return StartErrorPresentation(
            title="Acquisition Already Running",
            message="An acquisition session is already active. Stop the current run before starting another one.",
            details=raw,
        )
    if raw == "missing_config_path":
        return StartErrorPresentation(
            title="Configuration Error",
            message="The run configuration snapshot path is missing. Save configuration and try again.",
            details=raw,
        )
    if raw.startswith("config_not_found:"):
        path = raw.partition(":")[2]
        return StartErrorPresentation(
            title="Configuration Error",
            message="The run configuration snapshot could not be found. Please retry starting acquisition.",
            details=path or raw,
        )
    if raw == "supervisor_unreachable":
        return StartErrorPresentation(
            title="Supervisor Error",
            message="Could not contact the acquisition supervisor. Ensure supervisor is running and retry.",
            details=raw,
        )
    if raw == "start_ack_timeout":
        return StartErrorPresentation(
            title="Acquisition Startup Delayed",
            message=(
                "Supervisor did not acknowledge startup in time. Slow GPIB instruments may still be "
                "initializing; wait for status to turn RUNNING, then retry only if it remains IDLE."
            ),
            details=raw,
        )
    if "ni-visa preflight failed" in lowered:
        return StartErrorPresentation(
            title="NI-VISA Not Available",
            message=(
                "NI-VISA preflight failed. Verify NI-VISA is installed and no external process "
                "is holding VISA resources."
            ),
            details=raw,
        )
    if raw.startswith("start_failed:"):
        detail = raw.partition(":")[2].strip() or raw
        detail_lower = detail.lower()
        if "duplicate signal ids" in detail_lower or "duplicate device ids" in detail_lower:
            return StartErrorPresentation(
                title="Configuration Error",
                message="Configuration contains duplicate IDs. Resolve duplicates and retry.",
                details=detail,
            )
        if "references unknown" in detail_lower:
            return StartErrorPresentation(
                title="Configuration Error",
                message="Configuration contains broken references. Update device/signal references and retry.",
                details=detail,
            )
        if "not found at resource" in detail_lower or "device not found at" in detail_lower:
            return StartErrorPresentation(
                title="Device Not Found",
                message="One or more configured devices were not found at their VISA resources.",
                details=detail,
            )
        if (
            "timeout connecting to device" in detail_lower
            or "timeout while connecting" in detail_lower
        ):
            return StartErrorPresentation(
                title="Device Connection Timeout",
                message="Connection to a configured device timed out. Verify resource address and power state.",
                details=detail,
            )
        if (
            "failed to connect to device" in detail_lower
            or "session error for device" in detail_lower
        ):
            return StartErrorPresentation(
                title="Device Connection Error",
                message="Failed to open a device session. Verify connection and check resource conflicts.",
                details=detail,
            )
        return StartErrorPresentation(
            title="Acquisition Start Failed",
            message="Supervisor failed to start acquisition due to runtime initialization error.",
            details=detail,
        )
    if raw:
        return StartErrorPresentation(
            title="Acquisition Error",
            message="Failed to start acquisition.",
            details=raw,
        )
    return StartErrorPresentation(
        title="Acquisition Error",
        message="Failed to start acquisition for an unknown reason.",
    )


def _status_indicates_active(status: dict[str, Any] | None) -> bool:
    state = service_state(status, "acquisition", default="unknown")
    alive = service_ready(status, "acquisition")
    if state in {"starting", "running"}:
        return True
    if alive and state not in {"idle", "stopped", "failed"}:
        return True
    return False


def _status_indicates_ready(status: dict[str, Any] | None) -> bool:
    state = service_state(status, "acquisition", default="unknown")
    ready = service_ready(status, "acquisition")
    return bool(ready and state == "running")


class SupervisorBootstrapThread(QtCore.QThread):
    finished_signal = QtCore.pyqtSignal(bool, str)

    def run(self) -> None:
        try:
            ensure_supervisor_running()
        except SupervisorClientError as exc:
            self.finished_signal.emit(False, str(exc))
            return
        self.finished_signal.emit(True, "")


class AcquisitionStartThread(QtCore.QThread):
    progress_signal = QtCore.pyqtSignal(str, float, float)
    finished_signal = QtCore.pyqtSignal(object)

    def __init__(
        self,
        *,
        payload: dict[str, Any],
        start_timeout_s: float,
        reconcile_timeout_s: float,
        poll_interval_s: float,
        parent: QtCore.QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._payload = dict(payload)
        self._start_timeout_s = float(start_timeout_s)
        self._reconcile_timeout_s = float(reconcile_timeout_s)
        self._poll_interval_s = max(0.05, float(poll_interval_s))

    def run(self) -> None:
        try:
            ensure_supervisor_running()
        except SupervisorClientError as exc:
            self.finished_signal.emit(
                AcquisitionStartResult(
                    outcome="error",
                    presentation=StartErrorPresentation(
                        title="Supervisor Error",
                        message=str(exc),
                    ),
                    status_message="Supervisor unavailable",
                )
            )
            return

        try:
            response = send_supervisor_command(
                COMMAND_START_RUN,
                payload=self._payload,
                timeout_s=self._start_timeout_s,
            )
        except SupervisorClientError:
            response = None

        if response is None:
            status = self._wait_for_running_status()
            if _status_indicates_ready(status):
                self.finished_signal.emit(
                    AcquisitionStartResult(
                        outcome="started",
                        status=status,
                        delayed_ack=True,
                        status_message="Acquisition running (startup acknowledgement was delayed).",
                    )
                )
                return
            self.finished_signal.emit(
                AcquisitionStartResult(
                    outcome="error",
                    presentation=map_start_error("start_ack_timeout"),
                    status_message="Acquisition start timed out",
                )
            )
            return

        if not response.get("ok"):
            self.finished_signal.emit(
                AcquisitionStartResult(
                    outcome="error",
                    presentation=map_start_error_response(response),
                    status_message="Failed to start acquisition",
                )
            )
            return

        status = response.get("status", {})
        self.finished_signal.emit(
            AcquisitionStartResult(
                outcome="started",
                status=status if isinstance(status, dict) else {},
                status_message="Acquisition running...",
            )
        )

    def _wait_for_running_status(self) -> dict[str, Any] | None:
        timeout_value = max(0.0, self._reconcile_timeout_s)
        started = time.time()
        deadline = started + timeout_value
        while time.time() < deadline:
            try:
                response = send_supervisor_command(
                    COMMAND_STATUS,
                    timeout_s=max(0.5, min(1.0, self._poll_interval_s * 4.0)),
                )
            except SupervisorClientError:
                response = None
            if response and response.get("ok"):
                status = response.get("status", {})
                if _status_indicates_ready(status):
                    return status if isinstance(status, dict) else None
            if timeout_value > 0:
                elapsed_s = min(timeout_value, max(0.0, time.time() - started))
                self.progress_signal.emit(
                    "Waiting for acquisition startup confirmation",
                    elapsed_s,
                    timeout_value,
                )
            if self.isInterruptionRequested():
                break
            time.sleep(self._poll_interval_s)
        return None


class LogHandler(logging.Handler):
    """Custom logging handler sending logs to a signal."""

    def __init__(self, signal):
        super().__init__()
        self.signal = signal

    def emit(self, record):
        msg = self.format(record)
        self.signal.emit(msg)


class DeviceScanThread(QtCore.QThread):
    finished_signal = QtCore.pyqtSignal(list)
    error_signal = QtCore.pyqtSignal(str)

    def __init__(self, scanner):
        super().__init__()
        self.scanner = scanner

    def run(self):
        try:
            scanned_devices, resources = self.scanner.scan_snapshot()
            fallback_resources = resources if not scanned_devices else ()
            devices = _build_scanned_device_entries(
                scanned_devices,
                resources=fallback_resources,
            )
            self.finished_signal.emit(devices)
        except Exception as exc:
            self.error_signal.emit(str(exc))


class CsvVerticalizeThread(QtCore.QThread):
    finished_signal = QtCore.pyqtSignal(str)
    error_signal = QtCore.pyqtSignal(str)
    progress_signal = QtCore.pyqtSignal(object)
    cancelled_signal = QtCore.pyqtSignal()

    def __init__(self, input_path: str, output_path: str):
        super().__init__()
        self.input_path = str(input_path)
        self.output_path = str(output_path)
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        try:
            output = verticalize_csv_output(
                self.input_path,
                self.output_path,
                progress_callback=self.progress_signal.emit,
                cancel_requested=self._cancel_event.is_set,
            )
        except CsvVerticalizationCancelled:
            self.cancelled_signal.emit()
        except Exception as exc:
            self.error_signal.emit(str(exc))
        else:
            self.finished_signal.emit(str(output))


def format_eta_seconds(seconds: float | None) -> str:
    if seconds is None:
        return "estimating..."
    total_seconds = max(0, int(round(seconds)))
    minutes, secs = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours > 0:
        return f"{hours:d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _build_scanned_device_entries(
    scanned_devices: Iterable[Any],
    *,
    resources: Iterable[str] = (),
) -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    scanned_list = list(scanned_devices or [])

    if not scanned_list:
        for res in resources:
            devices.append(
                {
                    "id": _build_default_device_id("unknown", res, used_ids),
                    "resource": str(res),
                    "driver": "unknown",
                }
            )
        return devices

    from src.drivers.registry import get_driver_class, list_registered_drivers

    class_to_key: dict[str, str] = {}
    for key in list_registered_drivers():
        cls = get_driver_class(key)
        if cls:
            class_to_key[cls.__name__] = key

    for dev in scanned_list:
        resource = str(getattr(dev, "resource", "")).strip()
        driver_name = str(getattr(dev, "driver_name", "")).strip()
        driver_hint = str(getattr(dev, "driver_hint", "")).strip()
        driver_key = class_to_key.get(driver_name, "unknown")
        if driver_key == "unknown" and driver_hint in class_to_key.values():
            driver_key = driver_hint

        devices.append(
            {
                "id": _build_default_device_id(driver_key, resource, used_ids),
                "resource": resource,
                "driver": driver_key,
            }
        )
    return devices
