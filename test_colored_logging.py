"""Test script to demonstrate colored logging."""
from __future__ import annotations

import logging
from src.core.logging_config import setup_colored_logging

# Setup colored logging
setup_colored_logging(level=logging.DEBUG)

logger = logging.getLogger(__name__)

# Test all log levels
logger.debug("This is a DEBUG message (cyan)")
logger.info("This is an INFO message (green)")
logger.warning("This is a WARNING message (yellow/orange)")
logger.error("This is an ERROR message (red)")
logger.critical("This is a CRITICAL message (bold red)")

print("\n--- Testing logger from different modules ---\n")

# Simulate logs from different modules
device_logger = logging.getLogger("src.drivers.dmm6500")
device_logger.info("Device connected successfully")
device_logger.warning("Device temperature high")
device_logger.error("Device communication timeout")

acquisition_logger = logging.getLogger("src.core.acquisition.worker")
acquisition_logger.info("Worker started")
acquisition_logger.debug("Processing batch of 100 samples")

print("\n✓ Colored logging is now active!")

