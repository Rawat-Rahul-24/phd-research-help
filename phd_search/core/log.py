"""File-based error logging with rich context.

Logs are written to ``data/logs/errors.log`` by default. Only errors and warnings are
sent to the log file; normal progress output continues to use ``print`` / Rich so the
CLI stays readable while debugging information is captured for later analysis.
"""
from __future__ import annotations

import json
import logging
import sys
import traceback
from pathlib import Path
from typing import Any

from ..config import data_dir


class _ContextFilter(logging.Filter):
    """Injects a structured context dict into every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.context_json = json.dumps(getattr(record, "context", {}), default=str, ensure_ascii=False)
        return True


def _ensure_handler(logger: logging.Logger, path: Path) -> None:
    """Attach a single file handler if one is not already configured."""
    for h in logger.handlers:
        if isinstance(h, logging.FileHandler) and Path(h.baseFilename) == path:
            return
    log_dir = path.parent
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(message)s | context=%(context_json)s"
        )
    )
    handler.addFilter(_ContextFilter())
    logger.addHandler(handler)


def get_logger(name: str = "phd_search") -> logging.Logger:
    """Return a logger that writes errors/warnings to the configured log file."""
    logger = logging.getLogger(name)
    if logger.level == logging.NOTSET:
        logger.setLevel(logging.WARNING)
    path = Path(data_dir()) / "logs" / "errors.log"
    _ensure_handler(logger, path)
    return logger


def log_error(
    message: str,
    *,
    context: dict[str, Any] | None = None,
    exc: Exception | None = None,
    logger_name: str = "phd_search",
) -> None:
    """Log an error with structured context and optional exception traceback.

    Use this helper instead of bare ``print`` whenever something fails and you want
    the details preserved in ``data/logs/errors.log``.
    """
    logger = get_logger(logger_name)
    extra: dict[str, Any] = {"context": context or {}}
    if exc is not None:
        extra["context"]["exception_type"] = exc.__class__.__name__
        extra["context"]["exception"] = str(exc)
        tb = traceback.format_exception(type(exc), exc, exc.__traceback__)
        extra["context"]["traceback"] = "".join(tb)
    logger.error(message, extra=extra)


def log_warning(
    message: str,
    *,
    context: dict[str, Any] | None = None,
    logger_name: str = "phd_search",
) -> None:
    """Log a warning with structured context."""
    get_logger(logger_name).warning(message, extra={"context": context or {}})


def log_info(
    message: str,
    *,
    context: dict[str, Any] | None = None,
    logger_name: str = "phd_search",
) -> None:
    """Log an info-level line with context (disabled by default; set level to INFO)."""
    get_logger(logger_name).info(message, extra={"context": context or {}})


def log_exception(
    message: str,
    *,
    context: dict[str, Any] | None = None,
    logger_name: str = "phd_search",
) -> None:
    """Log an exception with full traceback context. Call inside an ``except`` block."""
    logger = get_logger(logger_name)
    extra: dict[str, Any] = {"context": context or {}}
    exc_type, exc_value, _ = sys.exc_info()
    if exc_value is not None:
        extra["context"]["exception_type"] = exc_type.__name__ if exc_type else "Unknown"
        extra["context"]["exception"] = str(exc_value)
    logger.exception(message, extra=extra)
