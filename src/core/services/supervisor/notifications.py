from __future__ import annotations

import logging
import queue
import smtplib
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from email.message import EmailMessage

from src.core.config.models import NotificationsConfig

logger = logging.getLogger(__name__)

EVENT_ACQUISITION_ERROR = "acquisition_error"
EVENT_ACQUISITION_HALTED = "acquisition_halted"
EVENT_DEVICE_STOPPED_RESPONDING = "device_stopped_responding"
EVENT_DEVICE_UNABLE_TO_RESTART = "device_unable_to_restart"


@dataclass(slots=True)
class _PendingNotification:
    event: str
    subject: str
    body: str
    dedupe_key: str


@dataclass(frozen=True)
class NotificationStats:
    enabled: bool
    queue_size: int
    queued_total: int
    deduped_total: int
    dropped_total: int
    sent_total: int
    failed_total: int
    last_error: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "queue_size": self.queue_size,
            "queued_total": self.queued_total,
            "deduped_total": self.deduped_total,
            "dropped_total": self.dropped_total,
            "sent_total": self.sent_total,
            "failed_total": self.failed_total,
            "last_error": self.last_error,
        }


class NotificationManager:
    def __init__(self, config: NotificationsConfig, *, smtp_password: str | None = None) -> None:
        self._config = config
        self._smtp_password = str(smtp_password) if smtp_password is not None else None
        self._queue: queue.Queue[_PendingNotification | None] = queue.Queue(maxsize=128)
        self._last_submitted_monotonic: dict[str, float] = {}
        self._queued_total = 0
        self._deduped_total = 0
        self._dropped_total = 0
        self._sent_total = 0
        self._failed_total = 0
        self._last_error: str | None = None
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="notification-email-worker",
            daemon=True,
        )
        self._worker.start()

    @classmethod
    def from_config(
        cls,
        config: NotificationsConfig | None,
        *,
        smtp_password: str | None = None,
    ) -> "NotificationManager | None":
        if config is None or not config.enabled:
            return None
        if config.smtp.username and not smtp_password:
            logger.warning(
                "Notification SMTP username is configured but no runtime password was provided",
            )
        return cls(config, smtp_password=smtp_password)

    def close(self) -> None:
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._worker.is_alive():
            self._worker.join(timeout=2.0)

    def submit(self, *, event: str, subject: str, body: str, dedupe_key: str) -> bool:
        if not self.is_event_enabled(event):
            return False

        now = time.monotonic()
        last_sent = self._last_submitted_monotonic.get(dedupe_key)
        if last_sent is not None and (now - last_sent) < float(self._config.cooldown_s):
            self._deduped_total += 1
            return False

        pending = _PendingNotification(
            event=str(event),
            subject=str(subject),
            body=str(body),
            dedupe_key=str(dedupe_key),
        )
        try:
            self._queue.put_nowait(pending)
        except queue.Full:
            self._dropped_total += 1
            logger.error(
                "Notification queue is full; dropping email event=%s subject=%s", event, subject
            )
            return False

        self._last_submitted_monotonic[dedupe_key] = now
        self._queued_total += 1
        logger.info(
            "Queued notification email event=%s subject=%s recipients=%s",
            event,
            subject,
            ",".join(self._config.recipients),
        )
        return True

    def stats(self) -> NotificationStats:
        try:
            queue_size = int(self._queue.qsize())
        except Exception:
            queue_size = 0
        return NotificationStats(
            enabled=bool(self._config.enabled),
            queue_size=queue_size,
            queued_total=int(self._queued_total),
            deduped_total=int(self._deduped_total),
            dropped_total=int(self._dropped_total),
            sent_total=int(self._sent_total),
            failed_total=int(self._failed_total),
            last_error=self._last_error,
        )

    def is_event_enabled(self, event: str) -> bool:
        events = self._config.events
        enabled_flags = {
            EVENT_ACQUISITION_ERROR: bool(events.acquisition_error),
            EVENT_ACQUISITION_HALTED: bool(events.acquisition_halted),
            EVENT_DEVICE_STOPPED_RESPONDING: bool(events.device_stopped_responding),
            EVENT_DEVICE_UNABLE_TO_RESTART: bool(events.device_unable_to_restart),
        }
        return bool(enabled_flags.get(str(event), False))

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            try:
                self._send_email(item)
            except Exception:
                self._failed_total += 1
                self._last_error = f"send_failed:{item.event}"
                logger.exception("Failed to send notification email event=%s", item.event)
            finally:
                self._queue.task_done()

    def _send_email(self, item: _PendingNotification) -> None:
        smtp_cfg = self._config.smtp
        logger.info(
            "Sending notification email event=%s subject=%s host=%s port=%s recipients=%s",
            item.event,
            item.subject,
            smtp_cfg.host,
            smtp_cfg.port,
            ",".join(self._config.recipients),
        )
        msg = EmailMessage()
        msg["Subject"] = self._prefixed_subject(item.subject)
        msg["From"] = str(smtp_cfg.from_addr or "")
        msg["To"] = ", ".join(self._config.recipients)
        msg["X-LabDAQ-Host"] = socket.gethostname()
        msg["X-LabDAQ-Event"] = item.event
        msg.set_content(item.body)

        with smtplib.SMTP(
            str(smtp_cfg.host),
            int(smtp_cfg.port),
            timeout=float(smtp_cfg.timeout_s),
        ) as smtp:
            smtp.ehlo()
            if smtp_cfg.use_starttls:
                context = ssl.create_default_context()
                smtp.starttls(context=context)
                smtp.ehlo()
            if smtp_cfg.username:
                smtp.login(str(smtp_cfg.username), str(self._smtp_password or ""))
            smtp.send_message(msg)
        self._sent_total += 1
        self._last_error = None
        logger.info("Notification email sent event=%s subject=%s", item.event, item.subject)

    def _prefixed_subject(self, subject: str) -> str:
        prefix = str(self._config.subject_prefix or "").strip()
        if not prefix:
            return subject
        return f"{prefix} {subject}"


def build_notification_manager(
    config: NotificationsConfig | None,
    *,
    smtp_password: str | None = None,
) -> NotificationManager | None:
    return NotificationManager.from_config(config, smtp_password=smtp_password)
