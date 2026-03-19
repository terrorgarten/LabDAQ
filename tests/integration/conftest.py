from __future__ import annotations

import multiprocessing as mp
import shutil
from pathlib import Path
from uuid import uuid4

import pytest

from tests.integration.support import (
    SupervisorIntegrationHarness,
    create_supervisor_harness,
)


def _require_real_process_runtime() -> None:
    try:
        queue = mp.Queue(maxsize=1)
        try:
            queue.put({"ok": True}, timeout=1.0)
            queue.get(timeout=1.0)
        finally:
            queue.close()
            queue.join_thread()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"real process integration unavailable: {exc}")


@pytest.fixture()
def supervisor_harness() -> SupervisorIntegrationHarness:
    pytest.importorskip("zmq")
    _require_real_process_runtime()
    run_root = Path(".integration_tmp") / f"pytest_{uuid4().hex}"
    harness = create_supervisor_harness(work_dir=run_root)
    try:
        yield harness
    finally:
        harness.cleanup()
        shutil.rmtree(run_root, ignore_errors=True)
