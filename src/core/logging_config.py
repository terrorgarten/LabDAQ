"""Colored logging configuration for Windows PowerShell."""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


class ColoredFormatter(logging.Formatter):
    """Custom formatter that adds ANSI color codes for Windows Terminal/PowerShell.

    Colors are chosen for readability in both dark and light terminal themes.
    """

    COLORS = {
        "DEBUG": "\033[36m",
        "INFO": "\033[32m",
        "WARNING": "\033[33m",
        "ERROR": "\033[31m",
        "CRITICAL": "\033[1;31m",
    }
    RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        """Format the log record with colors."""
        self._ensure_context_fields(record)
        original_levelname = record.levelname

        if record.levelname in self.COLORS:
            colored_levelname = f"{self.COLORS[record.levelname]}{record.levelname}{self.RESET}"
            record.levelname = colored_levelname

        result = super().format(record)
        record.levelname = original_levelname

        return result

    @staticmethod
    def _ensure_context_fields(record: logging.LogRecord) -> None:
        if not hasattr(record, "run_id"):
            record.run_id = "-"  # type: ignore[attr-defined]
        if not hasattr(record, "session_id"):
            record.session_id = "-"  # type: ignore[attr-defined]
        if not hasattr(record, "restart_attempt"):
            record.restart_attempt = "-"  # type: ignore[attr-defined]


class ContextAwareFormatter(logging.Formatter):
    """Formatter variant that tolerates missing runtime context fields."""

    def format(self, record: logging.LogRecord) -> str:
        if not hasattr(record, "run_id"):
            record.run_id = "-"  # type: ignore[attr-defined]
        if not hasattr(record, "session_id"):
            record.session_id = "-"  # type: ignore[attr-defined]
        if not hasattr(record, "restart_attempt"):
            record.restart_attempt = "-"  # type: ignore[attr-defined]
        return super().format(record)


class RuntimeContextFilter(logging.Filter):
    """Inject runtime identifiers into every log record."""

    def __init__(self) -> None:
        super().__init__()
        self._context: dict[str, Any] = {
            "run_id": "-",
            "session_id": "-",
            "restart_attempt": "-",
        }

    def update(self, **kwargs: Any) -> None:
        for key in ("run_id", "session_id", "restart_attempt"):
            if key in kwargs and kwargs[key] is not None:
                self._context[key] = kwargs[key]

    def clear(self) -> None:
        self._context = {
            "run_id": "-",
            "session_id": "-",
            "restart_attempt": "-",
        }

    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in self._context.items():
            setattr(record, key, value)
        return True


_runtime_context_filter = RuntimeContextFilter()


def set_runtime_log_context(
    *,
    run_id: str | None = None,
    session_id: str | None = None,
    restart_attempt: int | None = None,
) -> None:
    """Update contextual identifiers included in all log records."""
    _runtime_context_filter.update(
        run_id=run_id,
        session_id=session_id,
        restart_attempt=restart_attempt,
    )


def clear_runtime_log_context() -> None:
    """Clear contextual identifiers from logs."""
    _runtime_context_filter.clear()


def get_log_directory() -> Path:
    """Get the directory for log files.

    For PyInstaller builds: uses the executable's directory.
    For development: uses the current working directory.
    """
    if hasattr(sys, "_MEIPASS"):
        # Running as PyInstaller bundle - use executable's directory
        exe_dir = Path(sys.executable).parent
        log_dir = exe_dir / "logs"
    else:
        # Development mode - use cwd/logs
        log_dir = Path.cwd() / "logs"

    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def setup_file_logging(level: int = logging.DEBUG) -> Path:
    """Configure file logging for deployed environments.

    Creates a timestamped log file that captures all log output.

    Args:
        level: The logging level for the file handler.

    Returns:
        Path to the created log file.
    """
    log_dir = get_log_directory()
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log_file = log_dir / f"labdaq_{timestamp}.log"

    # Create a plain text formatter for file (no ANSI colors)
    file_formatter = ContextAwareFormatter(
        fmt="%(asctime)s.%(msecs)03d [%(levelname)s] [run=%(run_id)s sess=%(session_id)s att=%(restart_attempt)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(level)
    file_handler.setFormatter(file_formatter)

    root_logger = logging.getLogger()
    root_logger.addHandler(file_handler)

    # Log startup info
    logging.info("=" * 60)
    logging.info("LabDAQ Session Started")
    logging.info(f"Log file: {log_file}")
    logging.info(f"Python: {sys.version}")
    logging.info(f"Platform: {sys.platform}")
    if hasattr(sys, "_MEIPASS"):
        logging.info(f"Running as PyInstaller bundle from: {sys.executable}")
    logging.info("=" * 60)

    return log_file


def setup_colored_logging(
    level: int = logging.DEBUG, enable_file_logging: bool = False
) -> Path | None:
    """Configure colored logging for the application.

    Args:
        level: The logging level (e.g., logging.INFO, logging.DEBUG)
        enable_file_logging: If True, also log to a file (recommended for deployed builds)

    Returns:
        Path to log file if file logging is enabled, otherwise None.
    """
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception:
            pass

    formatter = ColoredFormatter(
        fmt="%(asctime)s.%(msecs)03d [%(levelname)s] [run=%(run_id)s sess=%(session_id)s att=%(restart_attempt)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)
    if _runtime_context_filter not in root_logger.filters:
        root_logger.addFilter(_runtime_context_filter)

    log_file = None
    if enable_file_logging:
        log_file = setup_file_logging(level)

    return log_file
