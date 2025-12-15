from __future__ import annotations

import logging
import threading
import time
from typing import Dict, Iterable, Tuple

from src.core.bus.base import AbstractBus
from src.core.models import SampleBatch, SampleChunk
from src.drivers.base import BaseReadDevice
from src.drivers.session.exceptions import SessionError, SessionTimeoutError

SignalMapping = Tuple[str, str]  # (signal_id, channel_id) - NO plugin chain

logger = logging.getLogger(__name__)


class DeviceWorker(threading.Thread):
    """Worker thread for device acquisition.

    Responsibilities:
    - Poll the device at specified intervals
    - Publish raw data to the message bus
    - Handle device errors and enter fault state when needed

    Does NOT run plugins - all processing happens in PluginWorker threads.
    """

    # Maximum consecutive errors before entering fault state
    MAX_CONSECUTIVE_ERRORS = 5
    # Backoff time after entering fault state
    FAULT_BACKOFF_SECONDS = 2.0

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

        # Start acquisition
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
            # Main acquisition loop
            while not self.stop_event.is_set():
                if self._is_faulted:
                    logger.error(
                        "Device %s in FAULT state after %d errors. Stopping worker.",
                        self.device.id,
                        self._consecutive_errors,
                    )
                    break

                try:
                    # Perform read
                    start = time.perf_counter()
                    chunks = self.device.read()
                    elapsed = time.perf_counter() - start

                    # Publish data if available
                    if chunks:
                        self._publish(chunks)
                        self._consecutive_errors = 0  # Reset error counter on success

                    # Smart sleep: use event-based waiting with timeout
                    sleep_for = max(0.0, self.poll_interval - elapsed)
                    if sleep_for > 0:
                        # Event-based wait allows immediate wakeup on stop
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
                    if self._consecutive_errors >= self.MAX_CONSECUTIVE_ERRORS:
                        self._is_faulted = True
                        logger.error("Device %s entered FAULT state due to timeouts", self.device.id)
                    else:
                        time.sleep(self.FAULT_BACKOFF_SECONDS)

                except SessionError as exc:
                    self._consecutive_errors += 1
                    logger.error(
                        "Session error for %s (attempt %d/%d): %s",
                        self.device.id,
                        self._consecutive_errors,
                        self.MAX_CONSECUTIVE_ERRORS,
                        exc,
                    )
                    if self._consecutive_errors >= self.MAX_CONSECUTIVE_ERRORS:
                        self._is_faulted = True
                        logger.error("Device %s entered FAULT state due to session errors", self.device.id)
                    else:
                        time.sleep(self.FAULT_BACKOFF_SECONDS)

                except ValueError as exc:
                    # Configuration or data validation errors - likely not transient
                    logger.error("Data validation error for %s: %s", self.device.id, exc)
                    self._is_faulted = True

                except Exception as exc:
                    # Unexpected errors - be conservative and enter fault state
                    logger.exception("Unexpected error in read loop for %s: %s", self.device.id, exc)
                    self._is_faulted = True

        finally:
            # Cleanup on exit
            try:
                self.device.stop_acquisition()
            except Exception as exc:
                logger.error("Failed to stop acquisition for %s: %s", self.device.id, exc)

            # Do NOT call shutdown() here. The Orchestrator owns the device lifecycle
            # and will call shutdown() when it's ready to close everything.
            # This prevents "Invalid session handle" errors during graceful shutdown.

            logger.info("Worker stopped for device %s", self.device.id)

    def _publish(self, chunks: Dict[str, SampleChunk]) -> None:
        """Publish raw chunks to the bus without any processing."""
        for signal_id, channel_id in self.signal_mappings:
            chunk = chunks.get(channel_id)
            if chunk is None or chunk.values.size == 0:
                continue

            # Update signal ID
            chunk.signal_id = signal_id

            try:
                batch = self._chunk_to_batch(signal_id, chunk)
                self.bus.publish(f"data.{signal_id}", batch)
            except RuntimeError as exc:
                # Expected during shutdown if bus is closed before workers exit.
                logger.debug("Publish skipped for %s (bus closed): %s", signal_id, exc)
            except (TypeError, ValueError) as exc:
                logger.error("Failed to publish %s (invalid payload): %s", signal_id, exc)
            except Exception as exc:
                logger.exception("Unexpected error publishing %s: %s", signal_id, exc)
                # Publishing errors are not fatal - continue processing other signals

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
