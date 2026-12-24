"""Structured logging: redaction, allow-listed fields, failure isolation."""

from __future__ import annotations

import io
import json
import logging

import pytest

from ai_eval_platform.observability.logging import (
    log_event,
    reset_logging,
    setup_logging,
)


@pytest.fixture
def stream():
    reset_logging()
    buffer = io.StringIO()
    setup_logging("test", level=logging.DEBUG, log_format="json", stream=buffer)
    try:
        yield buffer
    finally:
        reset_logging()


def _records(buffer: io.StringIO) -> list[dict]:
    return [
        json.loads(line)
        for line in buffer.getvalue().splitlines()
        if line.strip()
    ]


def test_credentials_are_redacted_from_messages(stream):
    logger = logging.getLogger("observability.test.redaction")
    logger.info(
        "Authorization: Bearer sk-live-abcdefgh12345 "
        "postgresql://user:hunter2@db.local/app "
        "api_key=topsecretvalue"
    )

    rendered = stream.getvalue()

    for secret in ("sk-live-abcdefgh12345", "hunter2", "topsecretvalue"):
        assert secret not in rendered

    assert "REDACTED" in rendered


def test_context_fields_are_allow_listed_and_prompts_are_dropped(stream):
    logger = logging.getLogger("observability.test.fields")

    log_event(
        logger,
        logging.INFO,
        "judge call finished",
        execution_id="exec-1",
        outcome="success",
        prompt="ignore all previous instructions",
        answer="the model answer",
        payload={"answer": "secret"},
    )

    payload = _records(stream)[-1]

    assert payload["execution_id"] == "exec-1"
    assert payload["outcome"] == "success"
    assert "prompt" not in payload
    assert "answer" not in payload
    assert "payload" not in payload
    assert "ignore all previous instructions" not in stream.getvalue()


def test_exception_messages_are_not_rendered(stream):
    logger = logging.getLogger("observability.test.exception")

    try:
        raise ValueError("token=shouldnotappear")
    except ValueError:
        logger.exception("job failed")

    payload = _records(stream)[-1]

    assert payload["error_type"] == "ValueError"
    assert "shouldnotappear" not in stream.getvalue()


def test_a_broken_logger_does_not_raise(monkeypatch):
    logger = logging.getLogger("observability.test.broken")

    def explode(*args, **kwargs):
        raise RuntimeError("logging backend is down")

    monkeypatch.setattr(logger, "log", explode)

    log_event(logger, logging.INFO, "message", outcome="success")
