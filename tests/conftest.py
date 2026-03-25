from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Iterator
from uuid import uuid4

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

SRC_PATH = PROJECT_ROOT / "src"
if str(SRC_PATH) not in sys.path:
    sys.path.insert(1, str(SRC_PATH))

TEST_TMP_ROOT = Path(__file__).resolve().parent.parent / ".tmp_test_fixtures"


@pytest.fixture()
def tmp_path() -> Iterator[Path]:
    TEST_TMP_ROOT.mkdir(parents=True, exist_ok=True)
    case_dir = TEST_TMP_ROOT / f"case_{uuid4().hex}"
    case_dir.mkdir(parents=True, exist_ok=False)
    try:
        yield case_dir
    finally:
        shutil.rmtree(case_dir, ignore_errors=True)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    unit_marker = pytest.mark.unit
    for item in items:
        if item.get_closest_marker("integration") is not None:
            continue
        item.add_marker(unit_marker)
