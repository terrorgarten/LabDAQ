from __future__ import annotations

import logging
import threading
import time
from typing import Dict, Iterable, Tuple

from src.core.bus.base import AbstractBus
from src.core.models import SampleBatch, SampleChunk
from src.drivers.base import BaseReadDevice
from src.drivers.session.exceptions import SessionError, SessionTimeoutError

SignalMapping = Tuple[str, str]

logger = logging.getLogger(__name__)


class DeviceWorker(threading.Thread):
    """Worker thread for device acquisition.

    Polls the device at specified intervals, publishes raw data to the message bus,
    and handles device errors with automatic fault state management.
    """

    MAX_CONSECUTIVE_ERRORS = 5
    FAULT_BACKOFF_SECONDS = 2.0
    MAX_BACKOFF_SECONDS = 10.0

    def __init__(
        self,
        device: BaseReadDevice,
        signal_mappings: Iterable[SignalMapping],
        bus: AbstractBus,
        stop_event: threading.Event,
        poll_interval: float = 0.001,
    ) -> None:
        super().__init__(daemon=True, name=f"DeviceWorker-{device.id}")
        self.device = device
        self.signal_mappings = list(signal_mappings)
        self.bus = bus
        self.stop_event = stop_event
        self.poll_interval = poll_interval
        self._consecutive_errors = 0
        self._is_faulted = False

    def run(self) -> None:
        logger.info("Worker starting for device %s", self.device.id)

        try:
            self.device.start_acquisition()
        except SessionError as exc:
            logger.error("Failed to start acquisition for %s (session error): %s", self.device.id, exc)
            self._is_faulted = True
            return
        except (ValueError, RuntimeError) as exc:
            logger.error("Failed to start acquisition for %s (invalid state/config): %s", self.device.id, exc)
            self._is_faulted = True
            return
        except Exception as exc:
            logger.exception("Failed to start acquisition for %s (unexpected): %s", self.device.id, exc)
            self._is_faulted = True
            return

        try:
            while not self.stop_event.is_set():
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
                        self._publish(chunks)
                        self._consecutive_errors = 0

                    sleep_for = max(0.0, self.poll_interval - elapsed)
                    if sleep_for > 0:
                        self.stop_event.wait(timeout=sleep_for)

                except SessionTimeoutError as exc:
                    self._consecutive_errors += 1
                    logger.warning(
                        "Read timeout for %s (attempt %d/%d): %s",
                        self.device.id,
                        self._consecutive_errors,
                        self.MAX_CONSECUTIVE_ERRORS,
                        exc,
                    )
                    if self._consecutive_errors >= self.MAX_CONSECUTIVE_ERRORS and not self._is_faulted:
                        self._is_faulted = True
                        logger.error(
                            "Device %s entered FAULT state due to repeated timeouts; will keep retrying",
                            self.device.id,
                        )
                    backoff = min(
                        self.MAX_BACKOFF_SECONDS,
                        self.FAULT_BACKOFF_SECONDS * (2 ** max(0, self._consecutive_errors - 1)),
                    )
                    self.stop_event.wait(timeout=max(0.0, backoff))

                except SessionError as exc:
                    self._consecutive_errors += 1
                    logger.error(
                        "Session error for %s (attempt %d/%d): %s",
                        self.device.id,
                        self._consecutive_errors,
                        self.MAX_CONSECUTIVE_ERRORS,
                        exc,
                    )
                    if self._consecutive_errors >= self.MAX_CONSECUTIVE_ERRORS and not self._is_faulted:
                        self._is_faulted = True
                        logger.error(
                            "Device %s entered FAULT state due to session errors; will keep retrying",
                            self.device.id,
                        )
                    backoff = min(
                        self.MAX_BACKOFF_SECONDS,
                        self.FAULT_BACKOFF_SECONDS * (2 ** max(0, self._consecutive_errors - 1)),
                    )
                    self.stop_event.wait(timeout=max(0.0, backoff))

                except ValueError as exc:
                    logger.error("Data validation error for %s: %s", self.device.id, exc)
                    self._consecutive_errors += 1
                    backoff = min(
                        self.MAX_BACKOFF_SECONDS,
                        self.FAULT_BACKOFF_SECONDS * (2 ** max(0, self._consecutive_errors - 1)),
                    )
                    self.stop_event.wait(timeout=max(0.0, backoff))

                except Exception as exc:
                    logger.exception("Unexpected error in read loop for %s: %s", self.device.id, exc)
                    self._consecutive_errors += 1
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

    def _publish(self, chunks: Dict[str, SampleChunk]) -> None:
        """Publish raw chunks to the bus without any processing."""
        for signal_id, channel_id in self.signal_mappings:
            chunk = chunks.get(channel_id)
            if chunk is None or chunk.values.size == 0:
                continue

            chunk.signal_id = signal_id

            try:
                batch = self._chunk_to_batch(signal_id, chunk)
                self.bus.publish(f"data.{signal_id}", batch)
            except RuntimeError as exc:
                logger.debug("Publish skipped for %s (bus closed): %s", signal_id, exc)
            except (TypeError, ValueError) as exc:
                logger.error("Failed to publish %s (invalid payload): %s", signal_id, exc)
            except Exception as exc:
                logger.exception("Unexpected error publishing %s: %s", signal_id, exc)

    def _chunk_to_batch(self, signal_id: str, chunk: SampleChunk) -> SampleBatch:
        """Convert SampleChunk to SampleBatch for bus publication."""
        return SampleBatch(
            signal_id=signal_id,
            t0=chunk.t0,
            dt=chunk.dt,
            values=chunk.values,
            mode=chunk.mode,
            meta=chunk.meta,
            rtt_ms=chunk.rtt_ms,
        )
