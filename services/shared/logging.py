"""
Structured Logging Utilities.
"""

from typing import Any

from services.common.telemetry import configure_structured_logging


def setup_logging() -> Any:
    configure_structured_logging()
