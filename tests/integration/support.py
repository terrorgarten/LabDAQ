from __future__ import annotations

import csv
import json
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from src.core.services.common.status_snapshot import first_service_payload, service_state
from src.core.services.supervisor.service import SupervisorRuntime


def reserve_tcp_endpoint() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
    return f"tcp://{host}:{port}"


def build_mock_system_config(*, output_dir: Path, stream_endpoint: str) -> dict[str, Any]:
    return {
        "devices": [
            {
                "id": "mock_meter",
                "resource": "MOCK_DMM6500::SIM",
                "driver_hint": "mock_dmm6500",
                "session_backend": "mock",
                "options": {
                    "transport_latency_ms": 0.0,
                    "transport_jitter_ms": 0.0,
                },
            }
        ],
        "signals": [
            {
                "id": "sig.voltage",
                "device": "mock_meter",
                "channel": "ch1",
                "unit": "V",
                "read": {
                    "mode": "single",
                    "rate_hz": 25.0,
                    "batch_size": 1,
                    "options": {
                        "channel": "ch1",
                        "mode": "DCV",
                        "waveform": "sine",
                        "frequency_hz": 0.5,
                        "amplitude": 1.5,
                        "offset": 2.0,
                        "noise_rms": 0.0,
                    },
                },
            }
        ],
        "stream": {
            "enabled": True,
            "endpoint": stream_endpoint,
            "topic_prefix": "data.",
            "bind": True,
            "sndhwm": 256,
            "linger_ms": 0,
            "subscriber_queue_size": 256,
        },
        "csv_sink": {
            "enabled": True,
            "directory": str(output_dir),
            "filename": "integration.csv",
            "flush_every": 1,
            "flush_interval_s": 0.2,
            "fsync_interval_s": 0.2,
            "topic_prefix": "data.",
            "auto_timestamp": False,
        },
        "ui": {
            "enabled": False,
            "plots": [],
            "groups": [],
        },
    }


def create_supervisor_harness(
    *,
    work_dir: Path,
    config: dict[str, Any] | None = None,
) -> "SupervisorIntegrationHarness":
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir = work_dir / "data"
    output_dir.mkdir(parents=True, exist_ok=True)
    config_path = work_dir / "integration.system.yaml"
    payload = config or build_mock_system_config(
        output_dir=output_dir,
        stream_endpoint=reserve_tcp_endpoint(),
    )
    write_config(config_path, payload)
    runtime = SupervisorRuntime(
        control_endpoint=reserve_tcp_endpoint(),
        observability_endpoint=reserve_tcp_endpoint(),
        observability_ingest_endpoint=reserve_tcp_endpoint(),
        watchdog_endpoint=reserve_tcp_endpoint(),
    )
    runtime.start()
    return SupervisorIntegrationHarness(
        runtime=runtime,
        config_path=config_path,
        output_dir=output_dir,
    )


@dataclass
class SupervisorIntegrationHarness:
    runtime: SupervisorRuntime
    config_path: Path
    output_dir: Path

    def start_run(self) -> dict[str, Any]:
        response = self.runtime.handle_command(
            "start_run",
            {
                "config_path": str(self.config_path),
                "ui_pid": None,
                "track_ui_lease": False,
            },
        )
        assert response["ok"] is True, response
        return response

    def stop_run(self, *, reason: str = "integration_test_stop") -> dict[str, Any]:
        return self.runtime.handle_command("stop_run", {"reason": reason})

    def status(self) -> dict[str, Any]:
        self.pump()
        return self.runtime.status_snapshot()

    def pump(self) -> None:
        now_s = time.time()
        with self.runtime._lock:  # type: ignore[attr-defined]
            self.runtime._monitor_recorder_locked(now_s=now_s)  # type: ignore[attr-defined]
            self.runtime._monitor_acquisition_locked(now_s=now_s)  # type: ignore[attr-defined]
            self.runtime._monitor_live_plot_processes_locked(now_s=now_s)  # type: ignore[attr-defined]
            self.runtime._monitor_ui_lease_locked()  # type: ignore[attr-defined]
            self.runtime._write_metrics_locked(now_s=now_s)  # type: ignore[attr-defined]

    def wait_for(
        self,
        predicate: Callable[[], bool],
        *,
        timeout_s: float = 10.0,
        interval_s: float = 0.1,
    ) -> None:
        deadline = time.time() + max(0.1, float(timeout_s))
        last_error: Exception | None = None
        while time.time() < deadline:
            try:
                self.pump()
                if predicate():
                    return
            except Exception as exc:
                last_error = exc
            time.sleep(max(0.01, float(interval_s)))
        if last_error is not None:
            raise AssertionError(f"Condition not met before timeout: {last_error}") from last_error
        raise AssertionError("Condition not met before timeout")

    def recorder_output_path(self) -> Path:
        recorder = self.service_payload("recorder")
        output_path = recorder.get("status", {}).get("output_path")
        assert output_path, recorder
        return Path(str(output_path))

    def service_payload(self, kind: str) -> dict[str, Any]:
        status = self.status()
        payload = first_service_payload(status, kind)
        assert isinstance(payload, dict), status
        return payload

    def acquisition_device_health(self, device_id: str) -> dict[str, Any]:
        acquisition = self.service_payload("acquisition")
        device_health = acquisition.get("status", {}).get("device_health", {})
        assert isinstance(device_health, dict), acquisition
        payload = device_health.get(str(device_id))
        assert isinstance(payload, dict), acquisition
        return payload

    def wait_for_device_state(
        self,
        device_id: str,
        expected_states: str | set[str] | list[str] | tuple[str, ...],
        *,
        timeout_s: float = 10.0,
        interval_s: float = 0.1,
    ) -> dict[str, Any]:
        if isinstance(expected_states, str):
            normalized = {expected_states.strip().lower()}
        else:
            normalized = {str(item).strip().lower() for item in expected_states}
        self.wait_for(
            lambda: str(self.acquisition_device_health(device_id).get("state") or "").strip().lower()
            in normalized,
            timeout_s=timeout_s,
            interval_s=interval_s,
        )
        return self.acquisition_device_health(device_id)

    def metrics_dir(self) -> Path:
        return self.output_dir / "metrics"

    def supervisor_events(self) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for path in sorted(self.metrics_dir().glob("*_supervisor_events.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                records.append(json.loads(line))
        return records

    def recorder_row_count(self) -> int:
        path = self.recorder_output_path()
        if not path.exists():
            return 0
        with path.open("r", encoding="utf-8", newline="") as fh:
            return max(0, sum(1 for _ in csv.DictReader(fh)))

    def wait_for_recorder_rows(self, *, min_rows: int, timeout_s: float = 10.0) -> Path:
        self.wait_for(lambda: self.recorder_row_count() >= min_rows, timeout_s=timeout_s)
        return self.recorder_output_path()

    def cleanup(self) -> None:
        try:
            status = self.runtime.status_snapshot()
            if service_state(status, "acquisition", default="idle") not in {"idle", "stopped", "failed"}:
                self.stop_run(reason="integration_cleanup")
                self.wait_for(
                    lambda: service_state(self.runtime.status_snapshot(), "acquisition", default="idle")
                    in {"stopped", "idle", "failed"},
                    timeout_s=5.0,
                )
        finally:
            self.runtime.shutdown()


def write_config(path: Path, payload: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path
