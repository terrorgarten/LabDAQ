from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_DIR = PROJECT_ROOT / "plugins"
PLUGIN_SDK_DIR = PROJECT_ROOT / "plugin_sdk"

for path in (PLUGIN_DIR, PLUGIN_SDK_DIR):
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)
