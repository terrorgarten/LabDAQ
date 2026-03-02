from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime


def _compact_utc(ts: datetime) -> str:
    """Render UTC timestamp in a compact filesystem/log-friendly format."""
    return ts.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")


@dataclass(frozen=True)
class RunContext:
    """Stable identifiers for one acquisition lifecycle.

    `run_id` stays constant across supervisor restart attempts for the same run.
    `session_id` identifies the specific process session that created the context.
    `restart_attempt` is controlled by the supervisor (0 for first launch).
    """

    run_id: str
    session_id: str
    restart_attempt: int = 0
    created_at_utc: datetime | None = None

    @classmethod
    def create(cls, prefix: str = "acq") -> "RunContext":
        now = datetime.now(UTC)
        stamp = _compact_utc(now)
        pid = os.getpid()
        run_id = f"{prefix}-{stamp}-{pid}"
        session_id = f"sess-{stamp}-{pid}"
        return cls(
            run_id=run_id,
            session_id=session_id,
            restart_attempt=0,
            created_at_utc=now,
        )

    def with_restart_attempt(self, attempt: int) -> "RunContext":
        return RunContext(
            run_id=self.run_id,
            session_id=self.session_id,
            restart_attempt=max(0, int(attempt)),
            created_at_utc=self.created_at_utc,
        )

    def as_log_fields(self) -> dict[str, str | int]:
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "restart_attempt": self.restart_attempt,
        }
