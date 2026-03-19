from __future__ import annotations

import os
import subprocess
from typing import Any


def spawn_detached_command(command: list[str]) -> subprocess.Popen[Any]:
    kwargs: dict[str, Any] = {
        "close_fds": True,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        creationflags = 0
        creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        creationflags |= getattr(subprocess, "DETACHED_PROCESS", 0)
        creationflags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kwargs["creationflags"] = creationflags
    return subprocess.Popen(command, **kwargs)
