"""Seeded property checks (hypothesis is not installed)."""

from __future__ import annotations

import random
import re
import uuid

from ai_eval_platform.observability.logging import redact_text
from ai_eval_platform.observability.metrics import safe_route_template

ALPHABET = "abcXYZ0123 _-=:/@.'\"{}\\" + "تجاهل"
SECRET_PATTERNS = (
    "api_key=CANARY-SECRET-123",
    "Authorization: Bearer CANARY-TOKEN",
    "postgresql://user:CANARY-PASS@host/db",
    "token=CANARY-TOKEN-456",
)

IDENTIFIER = re.compile(
    r"(?i)([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|[0-9a-f]{16,}"
    r"|[^/@\s]+@[^/@\s]+\.[a-z]{2,}"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b)"
)


def test_redact_text_is_total_and_idempotent_on_random_text():
    rng = random.Random(20261110)

    for _ in range(300):
        body = "".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, 200)))
        secret = rng.choice(SECRET_PATTERNS)
        text = f"{body} {secret} {body}"

        rendered = redact_text(text)

        assert isinstance(rendered, str)
        assert redact_text(rendered) == rendered
        assert len(rendered) <= len(text) + 64
        assert "CANARY-SECRET-123" not in rendered
        assert "CANARY-TOKEN" not in rendered
        assert "CANARY-PASS" not in rendered
        assert "CANARY-TOKEN-456" not in rendered


def test_redact_text_never_raises_on_arbitrary_objects():
    class Broken:
        def __str__(self):
            raise RuntimeError("cannot render")

    for value in (None, 1, 1.5, b"bytes", ["a", 1], {"a": 1}, Broken()):
        assert isinstance(redact_text(value), str)


def test_safe_route_template_never_returns_a_raw_identifier():
    rng = random.Random(7)

    paths = [
        f"/api/v1/release/executions/{uuid.uuid4()}",
        "/api/v1/release/executions/" + uuid.uuid4().hex,
        "/runs/user@example.com/signals",
        "/runs/192.168.1.10/signals",
        "/api/v1/release/executions/12345",
    ]

    for path in paths:
        assert safe_route_template(path) == "unmatched", path

    for _ in range(200):
        suffix = uuid.uuid4().hex[: rng.randint(16, 32)]
        result = safe_route_template(f"/api/v1/things/{suffix}")
        assert not IDENTIFIER.search(result)
        assert result == "unmatched"

    assert (
        safe_route_template("/api/v1/release/executions/{execution_id}")
        == "/api/v1/release/executions/{execution_id}"
    )
    assert safe_route_template(None) == "unmatched"
