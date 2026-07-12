"""Tests for the file-based error logging module."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from phd_search.core import log


def test_log_error_creates_file_with_context(tmp_path: Path, monkeypatch):
    """log_error must create data/logs/errors.log with a structured context JSON."""
    monkeypatch.setattr(log, "data_dir", lambda: tmp_path)
    # Reset logger cache so the new data_dir is used.
    logger = logging.getLogger("phd_search_test_log_error")
    logger.handlers.clear()
    logger.setLevel(logging.WARNING)

    log.log_error(
        "something went wrong",
        context={"source": "jobs.ac.uk", "url": "https://example.org/x"},
        exc=RuntimeError("boom"),
        logger_name="phd_search_test_log_error",
    )

    log_file = tmp_path / "logs" / "errors.log"
    assert log_file.exists()
    text = log_file.read_text(encoding="utf-8")
    assert "something went wrong" in text
    assert "context={" in text
    # Extract and verify the embedded JSON context.
    ctx_json = text.split("context=")[-1].strip()
    ctx = json.loads(ctx_json)
    assert ctx["source"] == "jobs.ac.uk"
    assert ctx["url"] == "https://example.org/x"
    assert ctx["exception_type"] == "RuntimeError"
    assert "traceback" in ctx


def test_log_warning_creates_file(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(log, "data_dir", lambda: tmp_path)
    logger = logging.getLogger("phd_search_test_log_warning")
    logger.handlers.clear()
    logger.setLevel(logging.WARNING)

    log.log_warning(
        "robots disallowed",
        context={"url": "https://example.org/x"},
        logger_name="phd_search_test_log_warning",
    )

    log_file = tmp_path / "logs" / "errors.log"
    assert log_file.exists()
    assert "robots disallowed" in log_file.read_text(encoding="utf-8")


def test_log_exception_includes_traceback(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(log, "data_dir", lambda: tmp_path)
    logger = logging.getLogger("phd_search_test_log_exception")
    logger.handlers.clear()
    logger.setLevel(logging.WARNING)

    try:
        raise ValueError("intentional failure")
    except Exception:
        log.log_exception(
            "caught exception",
            context={"source": "hei-generic"},
            logger_name="phd_search_test_log_exception",
        )

    log_file = tmp_path / "logs" / "errors.log"
    text = log_file.read_text(encoding="utf-8")
    assert "caught exception" in text
    assert "ValueError" in text
    assert "intentional failure" in text
