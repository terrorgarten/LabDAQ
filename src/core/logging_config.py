"""Colored logging configuration for Windows PowerShell."""
from __future__ import annotations

import logging
import sys


class ColoredFormatter(logging.Formatter):
    """
    Custom formatter that adds ANSI color codes for Windows Terminal/PowerShell.

    Colors are chosen for readability in both dark and light terminal themes.
    """

    # ANSI color codes for Windows Terminal/PowerShell
    COLORS = {
        'DEBUG': '\033[36m',      # Cyan
        'INFO': '\033[32m',       # Green
        'WARNING': '\033[33m',    # Yellow/Orange
        'ERROR': '\033[31m',      # Red
        'CRITICAL': '\033[1;31m', # Bold Red
    }
    RESET = '\033[0m'

    def format(self, record: logging.LogRecord) -> str:
        """Format the log record with colors."""
        # Save the original levelname
        original_levelname = record.levelname

        # Add color to the levelname
        if record.levelname in self.COLORS:
            colored_levelname = f"{self.COLORS[record.levelname]}{record.levelname}{self.RESET}"
            record.levelname = colored_levelname

        # Format the message
        result = super().format(record)

        # Restore the original levelname (in case the record is reused)
        record.levelname = original_levelname

        return result


def setup_colored_logging(level: int = logging.DEBUG) -> None:
    """
    Configure colored logging for the application.

    Args:
        level: The logging level (e.g., logging.INFO, logging.DEBUG)
    """
    # Enable ANSI colors in Windows Terminal/PowerShell
    # This works on Windows 10+ with modern terminal
    if sys.platform == 'win32':
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception:
            # If we can't enable colors, just continue without them
            pass

    # Create colored formatter
    formatter = ColoredFormatter(
        fmt='%(asctime)s.%(msecs)03d [%(levelname)s] %(name)s: %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    # Configure the root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    # Remove any existing handlers
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    # Add console handler with colored formatter
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

