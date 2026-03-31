from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Dict, Iterable, Tuple

from src.core.contracts import DataSource, SampleBatch, SampleChunk
from src.core.services.acquisition.runtime.bus import AbstractBus
from src.core.services.acquisition.runtime.health import DeviceHealthRegistry
from src.core.services.common.transport import build_data_topic
from src.drivers.base import BaseReadDevice
from src.drivers.session.exceptions import SessionError, SessionTimeoutError

SignalSourceKey = str | tuple[str, ...]
SignalMapping = Tuple[str, SignalSourceKey]

logger = logging.getLogger(__name__)


class DeviceWorker(threading.Thread):
    """Worker thread for device acquisition.

    Polls the device at specified intervals, publishes raw data to the message bus,
    and handles device errors with automatic fault state management.
    """

    MAX_CONSECUTIVE_ERRORS = 5
    FAULT_BACKOFF_SECONDS = 2.0
    MAX_BACKOFF_SECONDS = 10.0
    _CONNECTION_LOSS_HINTS = (
        "vi_error_conn_lost",
        "connection lost",
        "failed to write",
        "failed to read",
        "failed to query",
        "device not found",
        "timeout while connecting",
    )

    @dataclass
    class _RestartPolicy:
        max_attempts: int
        window_s: float
        schedule_s: tuple[float, ...]
        attempts: deque[float]

        @classmethod
        def create(
            cls,
            *,
            max_attempts: int,
            window_s: float,
            schedule_s: Iterable[float],
        ) -> "DeviceWorker._RestartPolicy":
            cleaned = tuple(float(x) for x in schedule_s if float(x) > 0)
            if not cleaned:
                cleaned = (10.0, 20.0, 30.0, 45.0, 60.0)
            return cls(
                max_attempts=max(1, int(max_attempts)),
                window_s=max(1.0, float(window_s)),
                schedule_s=cleaned,
                attempts=deque(),
            )

        def _prune(self, now_s: float) -> None:
            cutoff = now_s - self.window_s
            while self.attempts and self.attempts[0] < cutoff:
                self.attempts.popleft()

        def can_attempt(self, now_s: float) -> bool:
            self._prune(now_s)
            return len(self.attempts) < self.max_attempts

        def record(self, now_s: float) -> int:
            self._prune(now_s)
            self.attempts.append(now_s)
            return len(self.attempts)

        def next_attempt_number(self, now_s: float) -> int:
            self._prune(now_s)
            return len(self.attempts) + 1

        def delay_for_attempt(self, attempt_number: int) -> float:
            idx = max(0, min(len(self.schedule_s) - 1, int(attempt_number) - 1))
            return float(self.schedule_s[idx])

    def __init__(
        self,
        device: BaseReadDevice,
        signal_mappings: Iterable[SignalMapping],
        bus: AbstractBus,
        stop_event: threading.Event,
        poll_interval: float = 0.001,
        *,
        heartbeat_interval_s: float = 1.0,
        progress_timeout_s: float = 30.0,
        max_consecutive_errors_before_restart: int | None = None,
        restart_max_attempts: int = 5,
        restart_window_s: float = 600.0,
        restart_delay_schedule_s: Iterable[float] = (10.0, 20.0, 30.0, 45.0, 60.0),
        health_registry: DeviceHealthRegistry | None = None,
    ) -> None:
        super().__init__(daemon=True, name=f"DeviceWorker-{device.id}")
        self.device = device
        self.signal_mappings = list(signal_mappings)
        self.bus = bus
        self.stop_event = stop_event
        self.poll_interval = poll_interval
        self._consecutive_errors = 0
        self._is_faulted = False
        self._health_registry = health_registry
        self._heartbeat_interval_s = max(0.1, float(heartbeat_interval_s))
        self._progress_timeout_s = max(1.0, float(progress_timeout_s))
        self._restart_on_error_streak = max_consecutive_errors_before_restart is not None
        self._max_errors_before_restart = (
            max(1, int(max_consecutive_errors_before_restart))
            if max_consecutive_errors_before_restart is not None
            else int(self.MAX_CONSECUTIVE_ERRORS)
        )
        self._restart_policy = self._RestartPolicy.create(
            max_attempts=restart_max_attempts,
            window_s=restart_window_s,
            schedule_s=restart_delay_schedule_s,
        )
        self._restart_scheduled_reason: str | None = None
        self._next_restart_allowed_monotonic: float | None = None
        self._device_unavailable = False
        self._last_success_monotonic = time.monotonic()
        self._last_heartbeat_monotonic = 0.0

    def run(self) -> None:
        logger.info(
            "Worker starting device=%s heartbeat_interval_s=%.2f progress_timeout_s=%.1f "
            "restart_on_error_streak=%s max_errors_before_restart=%d restart_budget_max=%d restart_window_s=%.1f",
            self.device.id,
            self._heartbeat_interval_s,
            self._progress_timeout_s,
            self._restart_on_error_streak,
            self._max_errors_before_restart,
            self._restart_policy.max_attempts,
            self._restart_policy.window_s,
        )

        try:
            self.device.start_acquisition()
            self._mark_started()
        except SessionError as exc:
            logger.error(
                "Failed to start acquisition for %s (session error): %s", self.device.id, exc
            )
            self._is_faulted = True
            self._mark_error("start_session_error", str(exc))
            self._mark_unavailable("initial_start_failed")
            return
        except (ValueError, RuntimeError) as exc:
            logger.error(
                "Failed to start acquisition for %s (invalid state/config): %s", self.device.id, exc
            )
            self._is_faulted = True
            self._mark_error("start_runtime_error", str(exc))
            self._mark_unavailable("initial_start_failed")
            return
        except Exception as exc:
            logger.exception(
                "Failed to start acquisition for %s (unexpected): %s", self.device.id, exc
            )
            self._is_faulted = True
            self._mark_error("start_unexpected_error", str(exc))
            self._mark_unavailable("initial_start_failed")
            return

        try:
            while not self.stop_event.is_set():
                self._emit_heartbeat_if_due()
                if self._device_unavailable:
                    self.stop_event.wait(timeout=1.0)
                    continue
                if self._restart_scheduled_reason is not None:
                    if self._next_restart_allowed_monotonic is None:
                        self._next_restart_allowed_monotonic = time.monotonic()
                    if time.monotonic() >= self._next_restart_allowed_monotonic:
                        self._attempt_restart(self._restart_scheduled_reason)
                    self.stop_event.wait(timeout=0.2)
                    continue
                try:
                    start = time.perf_counter()
                    chunks = self.device.read()
                    elapsed = time.perf_counter() - start

                    if chunks:
                        if self._is_faulted:
                            logger.warning(
                                "Device %s recovered after %d consecutive errors",
                                self.device.id,
                                self._consecutive_errors,
                            )
                            self._is_faulted = False
                        published_batches, published_samples, channel_count, rtt_ms = self._publish(
                            chunks
                        )
                        self._consecutive_errors = 0
                        self._last_success_monotonic = time.monotonic()
                        self._mark_success(
                            batch_count=published_batches,
                            sample_count=published_samples,
                            channel_count=channel_count,
                            rtt_ms=rtt_ms,
                        )
                    else:
                        self._evaluate_progress_stall()

                    sleep_for = max(0.0, self.poll_interval - elapsed)
                    if sleep_for > 0:
                        self.stop_event.wait(timeout=sleep_for)

                except SessionTimeoutError as exc:
                    self._consecutive_errors += 1
                    self._mark_error("session_timeout", str(exc))
                    logger.warning(
                        "Read timeout for %s (attempt %d/%d): %s",
                        self.device.id,
                        self._consecutive_errors,
                        self._max_errors_before_restart,
                        exc,
                    )
                    if (
                        self._consecutive_errors >= self._max_errors_before_restart
                        and not self._is_faulted
                    ):
                        self._is_faulted = True
                        logger.error(
                            "Device %s entered FAULT state due to repeated timeouts; will keep retrying",
                            self.device.id,
                        )
                    if (
                        self._restart_on_error_streak
                        and self._consecutive_errors >= self._max_errors_before_restart
                    ):
                        self._schedule_restart("error_streak:session_timeout")
                    if self._restart_scheduled_reason is not None:
                        self.stop_event.wait(timeout=0.1)
                        continue
                    backoff = min(
                        self.MAX_BACKOFF_SECONDS,
                        self.FAULT_BACKOFF_SECONDS * (2 ** max(0, self._consecutive_errors - 1)),
                    )
                    self.stop_event.wait(timeout=max(0.0, backoff))

                except SessionError as exc:
                    self._consecutive_errors += 1
                    self._mark_error("session_error", str(exc))
                    logger.error(
                        "Session error for %s (attempt %d/%d): %s",
                        self.device.id,
                        self._consecutive_errors,
                        self._max_errors_before_restart,
                        exc,
                    )
                    if (
                        self._consecutive_errors >= self._max_errors_before_restart
                        and not self._is_faulted
                    ):
                        self._is_faulted = True
                        logger.error(
                            "Device %s entered FAULT state due to session errors; will keep retrying",
                            self.device.id,
                        )
                    if (
                        self._restart_on_error_streak
                        and self._consecutive_errors >= self._max_errors_before_restart
                    ):
                        self._schedule_restart("error_streak:session_error")
                    if self._restart_scheduled_reason is not None:
                        self.stop_event.wait(timeout=0.1)
                        continue
                    backoff = min(
                        self.MAX_BACKOFF_SECONDS,
                        self.FAULT_BACKOFF_SECONDS * (2 ** max(0, self._consecutive_errors - 1)),
                    )
                    self.stop_event.wait(timeout=max(0.0, backoff))

                except ValueError as exc:
                    logger.error("Data validation error for %s: %s", self.device.id, exc)
                    self._consecutive_errors += 1
                    self._mark_error("value_error", str(exc))
                    if (
                        self._restart_on_error_streak
                        and self._consecutive_errors >= self._max_errors_before_restart
                    ):
                        self._schedule_restart("error_streak:value_error")
                    if self._restart_scheduled_reason is not None:
                        self.stop_event.wait(timeout=0.1)
                        continue
                    backoff = min(
                        self.MAX_BACKOFF_SECONDS,
                        self.FAULT_BACKOFF_SECONDS * (2 ** max(0, self._consecutive_errors - 1)),
                    )
                    self.stop_event.wait(timeout=max(0.0, backoff))

                except Exception as exc:
                    logger.exception(
                        "Unexpected error in read loop for %s: %s", self.device.id, exc
                    )
                    self._consecutive_errors += 1
                    self._mark_error("unexpected_error", str(exc))
                    if (
                        self._restart_on_error_streak
                        and self._consecutive_errors >= self._max_errors_before_restart
                    ):
                        self._schedule_restart("error_streak:unexpected_error")
                    if self._restart_scheduled_reason is not None:
                        self.stop_event.wait(timeout=0.1)
                        continue
                    backoff = min(
                        self.MAX_BACKOFF_SECONDS,
                        self.FAULT_BACKOFF_SECONDS * (2 ** max(0, self._consecutive_errors - 1)),
                    )
                    self.stop_event.wait(timeout=max(0.0, backoff))

        finally:
            try:
                self.device.stop_acquisition()
            except Exception as exc:
                logger.error("Failed to stop acquisition for %s: %s", self.device.id, exc)

            logger.info("Worker stopped for device %s", self.device.id)

    def _publish(self, chunks: Dict[str, SampleChunk]) -> tuple[int, int, int, float | None]:
        """Publish raw chunks to the bus without any processing."""
        published_batches = 0
        published_samples = 0
        observed_channels: set[str] = set()
        rtts: list[float] = []
        for signal_id, source_keys in self.signal_mappings:
            chunk = self._resolve_chunk(chunks, source_keys)
            if chunk is None or chunk.values.size == 0:
                continue

            chunk.signal_id = signal_id

            try:
                batch = self._chunk_to_batch(signal_id, chunk)
                self.bus.publish(build_data_topic(signal_id), batch)
                published_batches += 1
                published_samples += int(batch.values.size)
                observed_channels.add(self._primary_source_key(source_keys))
                if batch.rtt_ms is not None:
                    rtts.append(float(batch.rtt_ms))
            except RuntimeError as exc:
                logger.debug("Publish skipped for %s (bus closed): %s", signal_id, exc)
            except (TypeError, ValueError) as exc:
                logger.error("Failed to publish %s (invalid payload): %s", signal_id, exc)
            except Exception as exc:
                logger.exception("Unexpected error publishing %s: %s", signal_id, exc)
        avg_rtt = (sum(rtts) / len(rtts)) if rtts else None
        return published_batches, published_samples, len(observed_channels), avg_rtt

    @staticmethod
    def _resolve_chunk(
        chunks: Dict[str, SampleChunk],
        source_keys: SignalSourceKey,
    ) -> SampleChunk | None:
        if isinstance(source_keys, str):
            return chunks.get(source_keys)
        for key in source_keys:
            chunk = chunks.get(key)
            if chunk is not None:
                return chunk
        return None

    @staticmethod
    def _primary_source_key(source_keys: SignalSourceKey) -> str:
        if isinstance(source_keys, str):
            return source_keys
        return source_keys[0] if source_keys else ""

    def _chunk_to_batch(self, signal_id: str, chunk: SampleChunk) -> SampleBatch:
        """Convert SampleChunk to SampleBatch for bus publication."""
        data_source = chunk.data_source
        if data_source.kind == "unknown":
            data_source = self._infer_data_source(signal_id)
        return SampleBatch(
            signal_id=signal_id,
            t0=chunk.t0,
            dt=chunk.dt,
            values=chunk.values,
            mode=chunk.mode,
            meta=chunk.meta,
            rtt_ms=chunk.rtt_ms,
            data_source=data_source,
        )

    def _infer_data_source(self, signal_id: str) -> DataSource:
        for mapped_signal_id, source_keys in self.signal_mappings:
            if mapped_signal_id != signal_id:
                continue
            channel = self._primary_source_key(source_keys) or None
            return DataSource.device_channel(
                device_id=self.device.id,
                channel=channel,
                attributes={"signal_id": signal_id},
            )
        return DataSource.device_channel(
            device_id=self.device.id,
            attributes={"signal_id": signal_id},
        )

    def _evaluate_progress_stall(self) -> None:
        age = time.monotonic() - self._last_success_monotonic
        if age > self._progress_timeout_s:
            self._schedule_restart(f"progress_timeout:{age:.1f}s")

    def _schedule_restart(self, reason: str) -> None:
        if self._device_unavailable:
            return
        if self._restart_scheduled_reason is not None:
            return
        now = time.monotonic()
        if not self._restart_policy.can_attempt(now):
            self._device_unavailable = True
            self._mark_unavailable(f"restart_budget_exhausted:{reason}")
            logger.error(
                "Device marked unavailable due to restart budget exhaustion device=%s reason=%s",
                self.device.id,
                reason,
            )
            return
        next_attempt = self._restart_policy.next_attempt_number(now)
        delay_s = self._restart_policy.delay_for_attempt(next_attempt)
        self._restart_scheduled_reason = reason
        self._next_restart_allowed_monotonic = now + delay_s
        self._mark_restart_scheduled(
            restart_attempt=next_attempt,
            delay_s=delay_s,
            reason=reason,
        )
        logger.warning(
            "Scheduled device restart device=%s reason=%s restart_attempt=%d delay_s=%.1f",
            self.device.id,
            reason,
            next_attempt,
            delay_s,
        )

    def _attempt_restart(self, reason: str) -> None:
        now = time.monotonic()
        if not self._restart_policy.can_attempt(now):
            self._device_unavailable = True
            self._restart_scheduled_reason = None
            self._next_restart_allowed_monotonic = None
            self._mark_unavailable(f"restart_budget_exhausted:{reason}")
            return

        attempt_no = self._restart_policy.record(now)
        self._mark_restart_scheduled(
            restart_attempt=attempt_no,
            delay_s=0.0,
            reason=f"restart_inflight:{reason}",
        )

        try:
            self.device.stop_acquisition()
        except Exception as exc:
            logger.warning(
                "Device stop during restart failed device=%s error=%s", self.device.id, exc
            )
        start_error: Exception | None = None
        recovered_via_session_refresh = False
        try:
            self.device.start_acquisition()
        except Exception as exc:
            start_error = exc
            if self._should_attempt_session_refresh(exc):
                recovered_via_session_refresh = self._attempt_session_refresh_for_restart(
                    reason=reason,
                    attempt_no=attempt_no,
                    first_error=exc,
                )
            if not recovered_via_session_refresh:
                self._consecutive_errors += 1
                self._mark_error("restart_failed", str(exc))
                self._restart_scheduled_reason = None
                self._next_restart_allowed_monotonic = None
                self._schedule_restart(f"restart_failed:{reason}")
                logger.error(
                    "Device restart failed device=%s attempt=%d reason=%s error=%s",
                    self.device.id,
                    attempt_no,
                    reason,
                    exc,
                )
                return

        self._restart_scheduled_reason = None
        self._next_restart_allowed_monotonic = None
        self._consecutive_errors = 0
        self._is_faulted = False
        self._last_success_monotonic = time.monotonic()
        self._mark_started()
        if recovered_via_session_refresh:
            logger.warning(
                "Device restart successful after session refresh device=%s attempt=%d reason=%s first_error=%s",
                self.device.id,
                attempt_no,
                reason,
                start_error,
            )
        else:
            logger.warning(
                "Device restart successful device=%s attempt=%d reason=%s",
                self.device.id,
                attempt_no,
                reason,
            )

    def _should_attempt_session_refresh(self, exc: Exception) -> bool:
        if isinstance(exc, SessionError):
            return True
        lowered = str(exc).lower()
        return any(hint in lowered for hint in self._CONNECTION_LOSS_HINTS)

    def _attempt_session_refresh_for_restart(
        self,
        *,
        reason: str,
        attempt_no: int,
        first_error: Exception,
    ) -> bool:
        session = getattr(self.device, "session", None)
        reconnect = getattr(session, "reconnect", None)
        if not callable(reconnect):
            return False

        logger.warning(
            "Restart start failed; attempting session refresh device=%s attempt=%d reason=%s error=%s",
            self.device.id,
            attempt_no,
            reason,
            first_error,
        )
        try:
            reconnect()
        except Exception as reconnect_exc:
            logger.error(
                "Session refresh failed during restart device=%s attempt=%d reason=%s error=%s",
                self.device.id,
                attempt_no,
                reason,
                reconnect_exc,
            )
            return False

        try:
            self.device.start_acquisition()
        except Exception as retry_exc:
            logger.error(
                "Restart still failed after session refresh device=%s attempt=%d reason=%s error=%s",
                self.device.id,
                attempt_no,
                reason,
                retry_exc,
            )
            return False
        return True

    def _emit_heartbeat_if_due(self) -> None:
        now = time.monotonic()
        if now - self._last_heartbeat_monotonic < self._heartbeat_interval_s:
            return
        self._last_heartbeat_monotonic = now
        if self._health_registry is not None:
            self._health_registry.mark_heartbeat(self.device.id, now_s=time.time())

    def _mark_started(self) -> None:
        if self._health_registry is not None:
            self._health_registry.mark_started(self.device.id, now_s=time.time())

    def _mark_success(
        self,
        *,
        batch_count: int,
        sample_count: int,
        channel_count: int,
        rtt_ms: float | None,
    ) -> None:
        if self._health_registry is not None:
            self._health_registry.mark_success(
                self.device.id,
                batch_count=batch_count,
                sample_count=sample_count,
                channel_count=channel_count,
                rtt_ms=rtt_ms,
                now_s=time.time(),
            )

    def _mark_error(self, error_kind: str, error_message: str) -> None:
        if self._health_registry is not None:
            self._health_registry.mark_error(
                self.device.id,
                error_kind=error_kind,
                error_message=error_message,
                now_s=time.time(),
            )

    def _mark_restart_scheduled(self, *, restart_attempt: int, delay_s: float, reason: str) -> None:
        if self._health_registry is not None:
            self._health_registry.mark_restart_scheduled(
                self.device.id,
                restart_attempt=restart_attempt,
                delay_s=delay_s,
                reason=reason,
                now_s=time.time(),
            )

    def _mark_unavailable(self, reason: str) -> None:
        if self._health_registry is not None:
            self._health_registry.mark_unavailable(
                self.device.id,
                reason=reason,
                now_s=time.time(),
            )
