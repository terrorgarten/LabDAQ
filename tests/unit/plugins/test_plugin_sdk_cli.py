from __future__ import annotations

import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
SDK_DIR = REPO_ROOT / "plugin_sdk"
VERIFY_SCRIPT = SDK_DIR / "verify_plugin.py"


def test_plugin_sdk_verifier_accepts_example_plugin() -> None:
    result = subprocess.run(
        [sys.executable, str(VERIFY_SCRIPT), str(SDK_DIR / "example_plugin.py")],
        cwd=str(SDK_DIR),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "[OK]" in result.stdout
    assert "Verification passed." in result.stdout


def test_plugin_sdk_verifier_rejects_plugin_without_registration(tmp_path: Path) -> None:
    plugin_file = tmp_path / "bad_plugin.py"
    plugin_file.write_text(
        """
from labdaq_plugin_sdk import BaseSignalPlugin


class MissingDecoratorPlugin(BaseSignalPlugin):
    @classmethod
    def describe(cls):
        return {"description": "Bad plugin", "inputs": [], "outputs": [], "params": []}

    @property
    def input_signals(self):
        return []

    @property
    def output_signals(self):
        return []

    def process(self, inputs):
        return []
""".strip(),
        encoding="utf-8",
    )

    result = subprocess.run(
        [sys.executable, str(VERIFY_SCRIPT), str(plugin_file)],
        cwd=str(SDK_DIR),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "No plugin type was registered" in result.stdout
    assert "Verification failed." in result.stdout
