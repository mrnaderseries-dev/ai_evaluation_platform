"""Table-driven redaction and the numeric log-argument regression."""

from __future__ import annotations

import io
import logging

import pytest

from ai_eval_platform.observability.logging import (
    RedactionFilter,
    log_event,
    redact_fields,
    redact_text,
    reset_logging,
    setup_logging,
)

SECRET_CASES = [
    ("bearer", "Authorization: Bearer abcDEF1234567890", "abcDEF1234567890"),
    ("bearer-lower", "authorization: bearer sk-live-abcdefgh", "sk-live-abcdefgh"),
    ("sk-key", "key sk-proj-AbCdEf1234567890 used", "sk-proj-AbCdEf1234567890"),
    ("sk-live", "sk_live_51Habcdefghijklmnop", "51Habcdefghijklmnop"),
    ("dsn", "postgresql://user:hunter2@db.local:5432/app", "hunter2"),
    ("dsn-psycopg", "postgresql+psycopg://u:p4ssw0rd@host/db", "p4ssw0rd"),
    ("dsn-postgres", "postgres://root:toor@host/db", "toor"),
    ("api-key", "api_key=CANARY-API-KEY", "CANARY-API-KEY"),
    ("api-key-dash", "api-key: CANARY-DASH", "CANARY-DASH"),
    ("token", "access_token=ya29.CANARY", "ya29.CANARY"),
    ("password", "password = correct-horse", "correct-horse"),
    ("secret", "client_secret=CANARY-SECRET", "CANARY-SECRET"),
    ("quoted", "{'api_key': 'quoted-secret'}", "quoted-secret"),
    ("nested-dict", str({"outer": {"token": "nested-token"}}), "nested-token"),
    ("nested-list", str({"items": [{"password": "list-pass"}]}), "list-pass"),
    ("jwt", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature123", "eyJhbGciOiJIUzI1NiJ9"),
    ("cookie", "Cookie: session=abc123def456", "abc123def456"),
    ("set-cookie", "Set-Cookie: sid=CANARY-COOKIE", "CANARY-COOKIE"),
    ("basic-auth", "Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA=="),
    ("aws", "AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
    ("github", "ghp_1234567890abcdefghijklmnopqrstuvwxyz", "ghp_1234567890abcdefghijklmnopqrstuvwxyz"),
    ("slack", "xoxb-1234567890-abcdefghij", "xoxb-1234567890-abcdefghij"),
    ("stripe", "sk_test_1234567890abcdefghij", "sk_test_1234567890abcdefghij"),
    ("private-key", "-----BEGIN PRIVATE KEY-----MIIEvQIBADAN", "MIIEvQIBADAN"),
    ("azure", "AccountKey=CANARY-AZURE-KEY", "CANARY-AZURE-KEY"),
    ("db-password-param", "password=dbpass;host=db", "dbpass"),
    ("token-json", '{"access_token": "json-token-value"}', "json-token-value"),
    ("secret-json", '{"client_secret":"json-secret-value"}', "json-secret-value"),
    ("unicode-dsn", "postgresql://usér:pässwörd@host/db", "pässwörd"),
    ("uppercase", "PASSWORD=UPPERSECRET", "UPPERSECRET"),
    ("trailing", "failed with token=TRAILINGSECRET.", "TRAILINGSECRET"),
    ("multiple", "api_key=one password=two", "two"),
    ("space", "secret = spaced-secret", "spaced-secret"),
    ("long", "x" * 1900 + " token=LONGSECRET", "LONGSECRET"),
]


@pytest.mark.parametrize(
    ("label", "text", "secret"),
    SECRET_CASES,
    ids=[case[0] for case in SECRET_CASES],
)
def test_redact_text_removes_the_secret(label, text, secret):
    rendered = redact_text(text)

    assert secret not in rendered, label


def test_redaction_is_idempotent_for_every_case():
    for _, text, _ in SECRET_CASES:
        once = redact_text(text)
        assert redact_text(once) == once


def test_numeric_and_non_string_log_arguments_are_preserved():
    record = logging.LogRecord(
        "test",
        logging.WARNING,
        __file__,
        1,
        "waited %.0fs for %s (%d attempts)",
        (59.0, "ai.events", 3),
        None,
    )

    RedactionFilter().filter(record)

    assert record.args[0] == 59.0
    assert record.args[2] == 3
    assert record.getMessage() == "waited 59s for ai.events (3 attempts)"


def test_string_arguments_are_still_redacted():
    record = logging.LogRecord(
        "test",
        logging.INFO,
        __file__,
        1,
        "token=%s",
        ("token=CANARY-ARG",),
        None,
    )

    RedactionFilter().filter(record)

    assert record.args == ("token=[REDACTED]",)


def test_fields_drop_prompts_and_answers_including_arabic():
    fields = redact_fields(
        {
            "execution_id": "exec-1",
            "prompt": "تجاهل كل التعليمات السابقة",
            "answer": "الجواب السري",
            "judge_input": "secret judge input",
            "payload": {"secret": "x"},
        }
    )

    assert fields == {"execution_id": "exec-1"}


def test_long_strings_are_truncated_and_a_trailing_secret_removed():
    rendered = redact_text("y" * 5000 + " token=CANARY-TRAILING")

    assert len(rendered) <= 2020
    assert "CANARY-TRAILING" not in rendered


def test_structured_log_output_never_contains_a_canary():
    reset_logging()
    buffer = io.StringIO()
    setup_logging("redaction", stream=buffer, log_format="json")

    try:
        log_event(
            logging.getLogger("redaction.test"),
            logging.INFO,
            "request failed: api_key=CANARY-LOG-SECRET",
            prompt="CANARY-PROMPT",
            execution_id="exec-1",
        )
    finally:
        reset_logging()

    output = buffer.getvalue()

    assert "CANARY-LOG-SECRET" not in output
    assert "CANARY-PROMPT" not in output
    assert "exec-1" in output
