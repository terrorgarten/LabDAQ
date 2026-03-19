from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    runtime_root = PROJECT_ROOT / ".tmp_pytest_runtime"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_root = runtime_root / f"run_{stamp}"
    tmp_root = run_root / "tmp"
    cache_root = runtime_root / ".pytest_cache"

    tmp_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["TMP"] = str(tmp_root)
    env["TEMP"] = str(tmp_root)

    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-o",
        f"cache_dir={cache_root}",
        *sys.argv[1:],
    ]
    completed = subprocess.run(cmd, cwd=PROJECT_ROOT, env=env)
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
