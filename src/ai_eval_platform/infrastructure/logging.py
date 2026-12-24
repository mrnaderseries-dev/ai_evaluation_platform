"""Backward-compatible import for the process logging setup.

The implementation moved to :mod:`ai_eval_platform.observability.logging` so
that structured logging, correlation ids and redaction live in one place. This
module stays because existing callers import ``configure_logging`` from here;
it delegates and does not configure a second handler.
"""

from __future__ import annotations

import logging

from ai_eval_platform.observability.logging import setup_logging


def configure_logging(
    level: int | str = logging.INFO,
    *,
    component: str = "app",
    log_format: str | None = None,
) -> logging.Logger:
    """Configure the shared stdout handler and return this component's logger."""
    return setup_logging(component, level=level, log_format=log_format)


__all__ = ["configure_logging"]
