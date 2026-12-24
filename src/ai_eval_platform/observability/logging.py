"""Structured logging shared by every runtime.

One process is one component. :func:`setup_logging` installs a single stdout
handler whose formatter emits either JSON (the default) or a compact text line,
and every runtime entry point calls it once with its component name.

Correlation
-----------
A correlation id lives in a :mod:`contextvars` variable, so it follows an
asynchronous request or a synchronous job without being threaded through every
function signature. The API generates one per request, or adopts a valid
``X-Request-ID`` supplied by the caller; the worker and the outbox relay open a
new one per job and per batch; the Kafka consumer opens one per record.

Redaction
---------
Nothing here can know which string is a prompt, but it can refuse to log the
fields that carry one and scrub the shapes a credential takes. Two rules apply:

* only allow-listed context fields are emitted, so a caller cannot accidentally
  attach a payload, a prompt, a judge input or a model answer;
* every rendered message and every string value passes through
  :func:`redact_text`, which removes bearer tokens, ``key=value`` credentials
  and the password of a database URL.

The formatter is also total: if anything inside it raises, it emits a minimal
line instead of propagating into the caller.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

COMPONENT_ENV = "AI_EVAL_COMPONENT"
LOG_LEVEL_ENV = "AI_EVAL_LOG_LEVEL"
LOG_FORMAT_ENV = "AI_EVAL_LOG_FORMAT"

DEFAULT_LEVEL = "INFO"
DEFAULT_FORMAT = "json"
TEXT_FORMAT = "text"
SUPPORTED_FORMATS = frozenset({DEFAULT_FORMAT, TEXT_FORMAT})
MAX_MESSAGE_CHARS = 2000
MAX_FIELD_CHARS = 500

REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

ALLOWED_FIELDS = frozenset(
    {
        "attempt",
        "batch_size",
        "cancelled",
        "claim_seconds",
        "code",
        "committed",
        "component",
        "decision",
        "duration_ms",
        "error_type",
        "event_id",
        "event_type",
        "execution_id",
        "job_id",
        "lease_seconds",
        "max_attempts",
        "method",
        "offset",
        "outbox_event_id",
        "outcome",
        "owner",
        "partition",
        "pending",
        "published",
        "released",
        "report_id",
        "route",
        "skipped",
        "stage",
        "status",
        "topic",
    }
)

SENSITIVE_FIELD_PATTERN = re.compile(
    r"(api[_-]?key|authorization|credential|password|secret|token|prompt|"
    r"completion|answer|judge[_-]?input|messages|payload|content|body)",
    re.IGNORECASE,
)

_FAST_TOKENS = (
    "bearer",
    "api_key",
    "api-key",
    "token",
    "password",
    "secret",
    "prompt",
    "postgres",
    "authorization",
    "cookie",
    "accountkey",
    "private key",
    "sk-",
    "sk_",
    "akia",
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "xox",
    "eyj",
)

_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?i)\bauthorization\s*[=:]\s*[a-z]+\s+[^\s,;\"'}]{1,}"
        ),
        "authorization=[REDACTED]",
    ),
    (
        re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{1,}"),
        "bearer [REDACTED]",
    ),
    (
        re.compile(r"(?i)\b(set-)?cookie\s*:\s*[^\s,;]{1,}"),
        "cookie=[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)(['\"]?(?:api[_-]?key|access[_-]?token|client[_-]?secret|"
            r"accountkey|token|password|secret|prompt)['\"]?\s*[=:]\s*['\"]?)"
            r"[^'\"\s,;}]{1,}"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\b(postgres(?:ql)?(?:\+[a-z0-9_]+)?://[^:\s/@]+:)[^@\s]+(@)"
        ),
        r"\1[REDACTED]\2",
    ),
    (
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"
        ),
        "jwt [REDACTED]",
    ),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "gh[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}\b"), "xox[REDACTED]"),
    (re.compile(r"\bsk_(?:live|test)_[A-Za-z0-9]{8,}\b"), "sk_[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "sk-[REDACTED]"),
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*", re.DOTALL),
        "[REDACTED PRIVATE KEY]",
    ),
)

_correlation_id: ContextVar[str | None] = ContextVar(
    "ai_eval_correlation_id", default=None
)

_installed_handler: logging.Handler | None = None
_installed_component = "app"
_installed_format = DEFAULT_FORMAT


def new_correlation_id(prefix: str = "") -> str:
    """A fresh, low-entropy-free correlation id, optionally namespaced."""
    identifier = uuid.uuid4().hex
    return f"{prefix}{identifier}" if prefix else identifier


def valid_request_id(value: str | None) -> bool:
    """Whether an inbound ``X-Request-ID`` is safe to adopt and echo."""
    return bool(value) and bool(REQUEST_ID_PATTERN.fullmatch(value.strip()))


def get_correlation_id() -> str | None:
    return _correlation_id.get()


def set_correlation_id(value: str | None) -> None:
    _correlation_id.set(value)


@contextmanager
def correlation_scope(value: str | None = None, *, prefix: str = "") -> Iterator[str]:
    """Bind a correlation id for the duration of the block."""
    identifier = value or new_correlation_id(prefix)
    token = _correlation_id.set(identifier)
    try:
        yield identifier
    finally:
        _correlation_id.reset(token)


def redact_text(value: Any) -> str:
    """Render a value with credentials removed and its length bounded."""
    try:
        rendered = value if isinstance(value, str) else str(value)
    except Exception:
        return "[unrenderable]"

    if len(rendered) > MAX_MESSAGE_CHARS:
        rendered = rendered[:MAX_MESSAGE_CHARS] + "...[truncated]"

    lowered = rendered.lower()

    if not any(token in lowered for token in _FAST_TOKENS):
        return rendered

    for pattern, replacement in _REDACTIONS:
        rendered = pattern.sub(replacement, rendered)

    return rendered


def redact_fields(fields: Mapping[str, Any] | None) -> dict[str, Any]:
    """Keep allow-listed, non-sensitive context fields, redacted."""
    if not fields:
        return {}

    cleaned: dict[str, Any] = {}

    for key, value in fields.items():
        name = str(key)

        if name not in ALLOWED_FIELDS or SENSITIVE_FIELD_PATTERN.search(name):
            continue

        if isinstance(value, bool) or isinstance(value, (int, float)):
            cleaned[name] = value
        elif value is None:
            continue
        else:
            cleaned[name] = redact_text(value)[:MAX_FIELD_CHARS]

    return cleaned


def _redact_argument(value: Any) -> Any:
    """Redact strings, preserve every other type for %-formatting."""
    return redact_text(value) if isinstance(value, str) else value


class RedactionFilter(logging.Filter):
    """Scrub secrets from the record before any formatter renders it."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if not record.args:
                record.msg = redact_text(record.msg)
            elif isinstance(record.args, dict):
                record.args = {
                    key: _redact_argument(value)
                    for key, value in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    _redact_argument(value) for value in record.args
                )
        except Exception:
            record.msg = "log record could not be redacted"

        return True


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _exception_type(record: logging.LogRecord) -> str | None:
    if not record.exc_info:
        return None

    exception = record.exc_info[1]
    return type(exception).__name__ if exception is not None else None


class JsonFormatter(logging.Formatter):
    """One JSON object per line, with no traceback and no exception message."""

    def __init__(self, component: str) -> None:
        super().__init__()
        self._component = component

    def format(self, record: logging.LogRecord) -> str:
        try:
            payload: dict[str, Any] = {
                "timestamp": _timestamp(),
                "level": record.levelname.lower(),
                "logger": record.name,
                "message": redact_text(record.getMessage()),
                "component": self._component,
            }

            correlation_id = _correlation_id.get()

            if correlation_id:
                payload["correlation_id"] = correlation_id

            fields = getattr(record, "fields", None)
            payload.update(redact_fields(fields))

            error_type = _exception_type(record)

            if error_type:
                payload["error_type"] = error_type

            return json.dumps(payload, default=str, separators=(",", ":"))
        except Exception:
            return json.dumps(
                {
                    "timestamp": _timestamp(),
                    "level": "error",
                    "logger": "ai_eval_platform.observability.logging",
                    "message": "log formatting failed",
                    "component": self._component,
                },
                separators=(",", ":"),
            )


class TextFormatter(logging.Formatter):
    """Compact human-readable fallback for local development."""

    def __init__(self, component: str) -> None:
        super().__init__()
        self._component = component

    def format(self, record: logging.LogRecord) -> str:
        try:
            correlation_id = _correlation_id.get() or "-"
            message = redact_text(record.getMessage())
            fields = redact_fields(getattr(record, "fields", None))
            suffix = " ".join(f"{key}={value}" for key, value in fields.items())
            line = (
                f"{_timestamp()} {record.levelname.lower()} "
                f"[{self._component}] {record.name} cid={correlation_id} "
                f"{message}"
            )
            return f"{line} {suffix}".rstrip()
        except Exception:
            return f"{_timestamp()} error [component] log formatting failed"


def _resolve_level(level: int | str | None) -> int:
    if isinstance(level, int):
        return level

    candidate = level if isinstance(level, str) else os.getenv(LOG_LEVEL_ENV, "")

    if not candidate.strip():
        candidate = DEFAULT_LEVEL

    resolved = logging.getLevelName(candidate.strip().upper())

    return resolved if isinstance(resolved, int) else logging.INFO


def _resolve_format(log_format: str | None) -> str:
    candidate = (
        log_format
        if log_format is not None
        else os.getenv(LOG_FORMAT_ENV, DEFAULT_FORMAT)
    ).strip().lower()

    return candidate if candidate in SUPPORTED_FORMATS else DEFAULT_FORMAT


class _StdoutHandler(logging.StreamHandler):
    """Write to the current ``sys.stdout`` so a replaced stream cannot break logs."""

    def emit(self, record: logging.LogRecord) -> None:
        if self.stream is None or getattr(self.stream, "closed", False):
            self.stream = sys.stdout

        super().emit(record)


def setup_logging(
    component: str = "app",
    *,
    level: int | str | None = None,
    log_format: str | None = None,
    stream: Any = None,
) -> logging.Logger:
    """Configure the root logger once per process.

    Repeated calls are no-ops, matching the previous
    ``infrastructure.logging.configure_logging`` contract. The handler is
    tagged so a process can tell its own handler from one installed by a test
    harness or an ASGI server.
    """
    global _installed_handler, _installed_component, _installed_format

    root = logging.getLogger()

    if _installed_handler is not None and _installed_handler in root.handlers:
        return logging.getLogger(component)

    resolved_level = _resolve_level(level)
    resolved_format = _resolve_format(log_format)
    target = stream if stream is not None else sys.stdout

    handler = (
        logging.StreamHandler(target) if stream is not None else _StdoutHandler(target)
    )
    handler.setLevel(resolved_level)
    handler.addFilter(RedactionFilter())

    if resolved_format == TEXT_FORMAT:
        handler.setFormatter(TextFormatter(component))
    else:
        handler.setFormatter(JsonFormatter(component))

    setattr(handler, "_ai_eval_observability", True)

    root.addHandler(handler)
    root.setLevel(resolved_level)

    _installed_handler = handler
    _installed_component = component
    _installed_format = resolved_format

    return logging.getLogger(component)


def reset_logging() -> None:
    """Remove the handler this module installed. For tests and re-exec only."""
    global _installed_handler

    if _installed_handler is not None:
        root = logging.getLogger()

        if _installed_handler in root.handlers:
            root.removeHandler(_installed_handler)

        _installed_handler = None


def log_event(
    logger: logging.Logger,
    level: int,
    message: str,
    **fields: Any,
) -> None:
    """Log a structured event; an observability failure never propagates."""
    try:
        logger.log(level, message, extra={"fields": fields})
    except Exception:
        pass


__all__ = [
    "ALLOWED_FIELDS",
    "COMPONENT_ENV",
    "DEFAULT_FORMAT",
    "JsonFormatter",
    "LOG_FORMAT_ENV",
    "LOG_LEVEL_ENV",
    "RedactionFilter",
    "TextFormatter",
    "correlation_scope",
    "get_correlation_id",
    "log_event",
    "new_correlation_id",
    "redact_fields",
    "redact_text",
    "reset_logging",
    "set_correlation_id",
    "setup_logging",
    "valid_request_id",
]
