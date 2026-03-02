from __future__ import annotations

from src.core.runtime_context import RunContext


def test_create_run_context_has_expected_shape() -> None:
    ctx = RunContext.create(prefix="acq")

    assert ctx.run_id.startswith("acq-")
    assert ctx.session_id.startswith("sess-")
    assert ctx.restart_attempt == 0
    assert ctx.created_at_utc is not None


def test_restart_attempt_does_not_change_run_or_session_ids() -> None:
    ctx = RunContext.create(prefix="acq")
    next_ctx = ctx.with_restart_attempt(3)

    assert next_ctx.run_id == ctx.run_id
    assert next_ctx.session_id == ctx.session_id
    assert next_ctx.restart_attempt == 3


def test_log_fields_contains_runtime_identity() -> None:
    ctx = RunContext.create(prefix="bench").with_restart_attempt(2)
    fields = ctx.as_log_fields()

    assert fields["run_id"] == ctx.run_id
    assert fields["session_id"] == ctx.session_id
    assert fields["restart_attempt"] == 2
