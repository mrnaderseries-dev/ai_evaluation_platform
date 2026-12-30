"""The production transport to the agent under evaluation: one JSON POST.

Why this exists
---------------
``EvaluationPlanExecutor`` invokes the agent through the ``AgentInvoker``
protocol. Until now every deployment had to supply its own invoker, so the
production plan path could not run at all: ``release/fixture`` scripts answers
and is for tests only. This module is the missing adapter — the agent is a
service with a URL, and this class is the only code that knows how to POST to
it.

What it does not do
-------------------
It never invents an answer. There is no default content, no zero-score fallback
and no "best effort" parse: a timeout, an HTTP failure that survives the retry
budget, or a body that is not JSON raises
:class:`EvaluationExecutionError`, and the executor fails the evaluation run.
An unmeasured case must look unmeasured, not like a passing one.

Transport uses the standard library ``urllib``, for the same reason
``openai_compatible`` does: a JSON POST is not worth a new runtime dependency,
and ``pyproject.toml`` asks the dependency list to reflect what the code
imports.

Configuration (environment only)
--------------------------------
``AI_EVAL_AGENT_URL``
    The agent endpoint. Required; there is no default host.
``AI_EVAL_AGENT_TOKEN``
    Optional bearer token. Sent as ``Authorization: Bearer <token>`` and never
    logged or echoed in an error.
``AI_EVAL_AGENT_TIMEOUT_SECONDS``
    Per-attempt timeout, default ``30``.
``AI_EVAL_AGENT_MAX_ATTEMPTS``
    Total attempts per invocation, default ``3``. ``1`` disables retrying.

Nothing is configured by default: ``http_invoker_from_environment()`` returns
``None`` when the URL is absent, so "no agent endpoint" stays a reportable fact
instead of a guessed address.

Retries
-------
``429``, ``5xx`` and connection failures are retried with exponential backoff,
bounded by ``AI_EVAL_AGENT_MAX_ATTEMPTS``. A ``429`` carrying a numeric
``Retry-After`` is honoured up to a ceiling, so a rate limiter's own pacing wins
over the backoff while still staying bounded. Read timeouts are *not* retried:
the agent accepts the request, so repeating it can duplicate work — the
invocation fails instead.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from ai_eval_platform.observability.logging import log_event
from ai_eval_platform.observability.tracing import current_trace_headers
from ai_eval_platform.schemas.events.lifecycle_events import StopReason

from ..agent_failure import (
    AgentFailure,
    DetailCode,
    FailedRequest,
    ReachedAgent,
    RepeatListener,
    choice_problem,
    classify_agent_failure,
    refused_answer,
    text_problem,
)
from ..errors import EvaluationConfigurationError, EvaluationExecutionError
from ..plan_executor import (
    AgentAnswer,
    AgentModelCall,
    AgentRunContext,
    AgentToolCall,
)
from .answer_json import UnreadableAnswer, read_answer_json

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_ATTEMPTS = 3
RETRY_BASE_DELAY_SECONDS = 0.5
MAX_RETRY_DELAY_SECONDS = 8.0

ENV_URL = "AI_EVAL_AGENT_URL"
ENV_TOKEN = "AI_EVAL_AGENT_TOKEN"
ENV_TIMEOUT = "AI_EVAL_AGENT_TIMEOUT_SECONDS"
ENV_MAX_ATTEMPTS = "AI_EVAL_AGENT_MAX_ATTEMPTS"

#: Statuses worth repeating: the request was not processed, or was rejected for
#: a reason that can clear. Every other 4xx is permanent.
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

_MAX_DETAIL_CHARS = 300


def _detail(body: bytes | str) -> str:
    """One line, bounded: an agent's error page is not this platform's log."""
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    text = " ".join(text.split())

    if len(text) > _MAX_DETAIL_CHARS:
        text = text[:_MAX_DETAIL_CHARS] + "…"

    return text or "<empty response body>"


def _content(document: Mapping[str, Any]) -> str | None:
    """The answer text, from any of the shapes agent servers actually emit."""
    for key in ("content", "answer", "text"):
        value = document.get(key)

        if isinstance(value, str):
            return value

    choices = document.get("choices")

    if isinstance(choices, list) and choices:
        first = choices[0]

        if isinstance(first, dict):
            message = first.get("message")

            if isinstance(message, dict):
                value = message.get("content")

                if isinstance(value, str):
                    return value

    return None


def _arguments(value: Any) -> Mapping[str, Any]:
    """Tool arguments, when the agent sent an object or a JSON object string."""
    if isinstance(value, Mapping):
        return dict(value)

    if isinstance(value, str) and value.strip():
        try:
            decoded = read_answer_json(value)
        except json.JSONDecodeError:
            return {}
        except UnreadableAnswer as problem:
            raise refused_answer(
                f"Agent endpoint returned tool arguments that cannot be read: {problem}.",
                DetailCode.OUT_OF_RANGE,
                "tool_calls",
            ) from None

        if isinstance(decoded, Mapping):
            return dict(decoded)

    return {}


def _string_tuple(
    document: Mapping[str, Any],
    key: str,
    *,
    allow_empty: bool = False,
) -> tuple[str, ...]:
    """A string list the agent reported, refused when it is malformed.

    Dropping a field the agent sent would silently make groundedness and
    citation unmeasurable, so a present-but-wrong shape is an error, not an
    absence. ``allow_empty`` keeps ``context_contents`` usable: an agent may
    legitimately have no text for one retrieved resource.
    """
    raw = document.get(key)

    if raw is None:
        return ()

    if not isinstance(raw, list):
        raise refused_answer(
            f"Agent endpoint returned '{key}' that is not a list.",
            DetailCode.WRONG_TYPE, key,
        )

    values: list[str] = []

    for index, entry in enumerate(raw):
        if not isinstance(entry, str):
            raise refused_answer(
                f"Agent endpoint returned {key} entry #{index} that is not a "
                "string.",
                DetailCode.WRONG_TYPE, key,
            )

        if not allow_empty and not entry.strip():
            raise refused_answer(
                f"Agent endpoint returned {key} entry #{index} that is empty.",
                DetailCode.EMPTY_VALUE, key,
            )

        values.append(entry)

    return tuple(values)


def _latency_ms(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None

    return value if value >= 0 else None


def _tool_calls(document: Mapping[str, Any]) -> tuple[AgentToolCall, ...]:
    """Read tool calls in either the flat or the OpenAI-nested shape."""
    raw = document.get("tool_calls")

    if raw is None:
        return ()

    if not isinstance(raw, list):
        raise refused_answer(
            "Agent endpoint returned 'tool_calls' that is not a list.",
            DetailCode.WRONG_TYPE, "tool_calls",
        )

    calls: list[AgentToolCall] = []

    for index, entry in enumerate(raw):
        if not isinstance(entry, Mapping):
            raise refused_answer(
                f"Agent endpoint returned tool call #{index} that is not an "
                "object.",
                DetailCode.WRONG_TYPE, "tool_calls",
            )

        function = entry.get("function")
        nested = function if isinstance(function, Mapping) else {}

        name = sent = entry.get("name")

        if not isinstance(name, str) or not name.strip():
            name = nested.get("name")

        if not isinstance(name, str) or not name.strip():
            raise refused_answer(
                f"Agent endpoint returned tool call #{index} with no name in "
                "'name' or 'function.name'.",
                text_problem(sent if sent is not None else name), "tool_calls.name",
            )

        success = entry.get("success")

        if success is not None and not isinstance(success, bool):
            raise refused_answer(
                f"Agent endpoint returned tool call #{index} whose 'success' "
                "is not a boolean.",
                DetailCode.WRONG_TYPE, "tool_calls.success",
            )

        error_code = entry.get("error_code")

        if error_code is not None and (
            not isinstance(error_code, str) or not error_code.strip()
        ):
            raise refused_answer(
                f"Agent endpoint returned tool call #{index} whose "
                "'error_code' is not a non-empty string.",
                text_problem(error_code), "tool_calls.error_code",
            )

        calls.append(
            AgentToolCall(
                name=name.strip(),
                success=success,
                error_code=error_code.strip() if error_code is not None else None,
                arguments=_arguments(
                    entry.get("arguments", nested.get("arguments"))
                ),
                result=entry.get("result"),
                latency_ms=_latency_ms(entry.get("latency_ms")),
                error=(
                    entry.get("error")
                    if isinstance(entry.get("error"), str)
                    else None
                ),
            )
        )

    return tuple(calls)


REPORTABLE_STOP_REASONS = frozenset({StopReason.AGENT_REFUSED, StopReason.STEP_LIMIT})


def _number_problem(value: Any, kinds: type | tuple[type, ...]) -> DetailCode:
    if isinstance(value, bool) or not isinstance(value, kinds):
        return DetailCode.WRONG_TYPE
    return DetailCode.OUT_OF_RANGE


def _optional_text(entry: Mapping[str, Any], key: str, index: int) -> str | None:
    value = entry.get(key)

    if value is None:
        return None

    if not isinstance(value, str) or not value.strip():
        raise refused_answer(
            f"Agent endpoint returned model call #{index} whose '{key}' is not "
            "a non-empty string.",
            text_problem(value),
            f"model_calls.{key}",
        )

    return value


def _optional_count(entry: Mapping[str, Any], key: str, index: int) -> int | None:
    value = entry.get(key)

    if value is None:
        return None

    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise refused_answer(
            f"Agent endpoint returned model call #{index} whose '{key}' is not "
            "a non-negative whole number.",
            _number_problem(value, int),
            f"model_calls.{key}",
        )

    return value


def _optional_latency(entry: Mapping[str, Any], index: int) -> float | None:
    value = entry.get("latency_ms")

    if value is None:
        return None

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value != value
        or value in (float("inf"), float("-inf"))
        or value < 0
    ):
        raise refused_answer(
            f"Agent endpoint returned model call #{index} whose 'latency_ms' is "
            "not a finite, non-negative number.",
            _number_problem(value, (int, float)),
            "model_calls.latency_ms",
        )

    return value


def _model_calls(document: Mapping[str, Any]) -> tuple[AgentModelCall, ...]:
    raw = document.get("model_calls")

    if raw is None:
        return ()

    if not isinstance(raw, list):
        raise refused_answer(
            "Agent endpoint returned 'model_calls' that is not a list.",
            DetailCode.WRONG_TYPE,
            "model_calls",
        )

    calls: list[AgentModelCall] = []

    for index, entry in enumerate(raw):
        if not isinstance(entry, Mapping):
            raise refused_answer(
                f"Agent endpoint returned model call #{index} that is not an "
                "object.",
                DetailCode.WRONG_TYPE,
                "model_calls",
            )

        model = entry.get("model")

        if not isinstance(model, str) or not model.strip():
            raise refused_answer(
                f"Agent endpoint returned model call #{index} with no 'model'.",
                text_problem(model),
                "model_calls.model",
            )

        calls.append(
            AgentModelCall(
                model=model,
                version=_optional_text(entry, "version", index),
                provider=_optional_text(entry, "provider", index),
                input_tokens=_optional_count(entry, "input_tokens", index),
                output_tokens=_optional_count(entry, "output_tokens", index),
                latency_ms=_optional_latency(entry, index),
            )
        )

    return tuple(calls)


COUNTED_LISTS = ("tool_calls", "model_calls", "context_resources", "citations")


def _events(document: Mapping[str, Any]) -> tuple[Any, ...] | None:
    raw = document.get("events")

    if raw is None:
        return None
    if not isinstance(raw, list):
        raise refused_answer(
            "Agent endpoint returned 'events' that is not a list.",
            DetailCode.WRONG_TYPE,
            "events",
        )

    return tuple(raw)


def _stop_reason(document: Mapping[str, Any]) -> StopReason | None:
    raw = document.get("stop_reason")

    if raw is None:
        return None

    if isinstance(raw, str):
        for reason in REPORTABLE_STOP_REASONS:
            if raw == reason.value:
                return reason

    raise refused_answer(
        "Agent endpoint returned a 'stop_reason' other than AGENT_REFUSED or "
        "STEP_LIMIT.",
        choice_problem(raw),
        "stop_reason",
    )


@dataclass
class _Call:
    repeats: RepeatListener | None = None
    attempts: int = 0
    http_status: int | None = None
    cause: Exception | None = None
    connected: bool = False
    understood: bool = False
    storing_seconds: float = 0.0

    def reached_agent(self) -> ReachedAgent:
        if self.understood:
            return ReachedAgent.YES
        return ReachedAgent.MAYBE if self.connected else ReachedAgent.NO

    def failed_request(self, error: Exception) -> FailedRequest:
        return FailedRequest(
            code=classify_agent_failure(error, http_status=self.http_status),
            http_status=self.http_status,
            reached_agent=self.reached_agent(),
        )


class _AgentRequest(urllib.request.Request):
    call: _Call


class _NotesConnected:
    def __init__(self, *args: Any, call: _Call | None, **options: Any) -> None:
        super().__init__(*args, **options)
        self._call = call

    def connect(self) -> None:
        super().connect()

        if self._call is not None:
            self._call.connected = True


class _HttpConnection(_NotesConnected, http.client.HTTPConnection):
    pass


class _HttpsConnection(_NotesConnected, http.client.HTTPSConnection):
    pass


class _HttpHandler(urllib.request.HTTPHandler):
    def do_open(self, http_class: Any, req: Any, **options: Any) -> Any:
        call = getattr(req, "call", None)
        return super().do_open(_HttpConnection, req, call=call, **options)


class _HttpsHandler(urllib.request.HTTPSHandler):
    def do_open(self, http_class: Any, req: Any, **options: Any) -> Any:
        call = getattr(req, "call", None)
        return super().do_open(_HttpsConnection, req, call=call, **options)


class HttpAgentInvoker:
    """``AgentInvoker`` over one JSON POST per question.

    The request also names the run, and the response may carry ``events``, the
    agent's own steps. The executor validates them; nothing is checked here
    beyond the list itself.

    ``sleep`` is injectable so a retry test does not wait; production keeps the
    real clock.
    """

    accepts_run_context = True
    accepts_repeat_listener = True

    def __init__(
        self,
        *,
        url: str,
        token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if not isinstance(url, str) or not url.strip():
            raise EvaluationConfigurationError(
                "An agent endpoint URL is required (it is empty)."
            )

        if not url.strip().lower().startswith(("http://", "https://")):
            raise EvaluationConfigurationError(
                "The agent endpoint URL must start with http:// or https://."
            )

        if timeout <= 0:
            raise EvaluationConfigurationError(
                "The agent timeout must be a positive number of seconds."
            )

        if max_attempts < 1:
            raise EvaluationConfigurationError(
                "The agent max attempts must be at least 1."
            )

        self._url = url.strip()
        self._timeout = float(timeout)
        self._max_attempts = int(max_attempts)
        # Kept private and never rendered: an error message must not carry it.
        self._token = token.strip() if token and token.strip() else None
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic

    @property
    def endpoint(self) -> str:
        """The configured URL, safe to report (it carries no credential)."""
        return self._url

    @property
    def max_attempts(self) -> int:
        return self._max_attempts

    # -- AgentInvoker ---------------------------------------------------

    def invoke(
        self,
        *,
        agent_id: str,
        agent_version_id: str,
        agent_version: str,
        question: str,
        run: AgentRunContext | None = None,
        repeats: RepeatListener | None = None,
    ) -> AgentAnswer:
        payload: dict[str, Any] = {
            "question": question,
            "context": {
                "agent_id": agent_id,
                "agent_version_id": agent_version_id,
                "agent_version": agent_version,
            },
        }

        if run is not None:
            payload["run"] = {
                "run_id": run.run_id,
                "started_event_id": run.started_event_id,
                "producer_id": run.producer_id,
                "schema_version": run.schema_version,
            }

        call = _Call(repeats=repeats)

        try:
            return self._answer(payload, call)
        except Exception as error:
            failed = call.failed_request(call.cause or error)
            failure = AgentFailure(
                code=failed.code,
                http_status=failed.http_status,
                attempts=call.attempts,
            )
            setattr(error, "agent_failure", failure)
            setattr(error, "failed_request", failed)
            log_event(
                logger,
                logging.WARNING,
                "agent call failed",
                code=failure.code.value,
                status=failure.http_status,
                attempt=failure.attempts,
                max_attempts=self._max_attempts,
                error_type=type(error).__name__,
                component="http_invoker",
            )
            raise

    # -- internals ------------------------------------------------------

    @cached_property
    def _opener(self) -> urllib.request.OpenerDirector:
        return urllib.request.build_opener(_HttpHandler, _HttpsHandler)

    def _answer(self, payload: Mapping[str, Any], call: _Call) -> AgentAnswer:
        started = self._clock()
        document = self._post(payload, call)
        seconds = self._clock() - started - call.storing_seconds
        latency_ms = max(0, int(round(seconds * 1000)))
        call.understood = True

        return AgentAnswer(
            content=_content(document),
            latency_ms=latency_ms,
            tool_calls=_tool_calls(document),
            citations=_string_tuple(document, "citations"),
            context_resources=_string_tuple(document, "context_resources"),
            context_contents=_string_tuple(
                document, "context_contents", allow_empty=True
            ),
            model_calls=_model_calls(document),
            stop_reason=_stop_reason(document),
            claimed_stop_code=document.get("claimed_stop_code"),
            http_status=call.http_status,
            events=_events(document),
            reported_lists=frozenset(
                name for name in COUNTED_LISTS if document.get(name) is not None
            ),
        )

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"

        traceparent = current_trace_headers().get("traceparent")

        if traceparent is not None:
            headers["traceparent"] = traceparent

        return headers

    def _post(self, payload: Mapping[str, Any], call: _Call) -> Mapping[str, Any]:
        request = _AgentRequest(
            self._url,
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        request.call = call

        attempt = 0

        while True:
            attempt += 1
            call.attempts = attempt
            call.http_status = None
            call.connected = False

            try:
                with self._opener.open(
                    request,
                    timeout=self._timeout,
                ) as response:
                    call.http_status = response.status
                    body = response.read()
            except urllib.error.HTTPError as exc:
                call.http_status = exc.code
                body = exc.read() if exc.fp is not None else b""

                if (
                    exc.code in RETRYABLE_STATUSES
                    and attempt < self._max_attempts
                    and self._repeats(call, exc, self._delay(attempt, exc.headers))
                ):
                    continue

                raise EvaluationExecutionError(
                    f"Agent endpoint answered HTTP {exc.code} on attempt "
                    f"{attempt} of {self._max_attempts}: {_detail(body)}",
                    stop_reason=StopReason.AGENT_ERROR,
                ) from None
            except urllib.error.URLError as exc:
                reason = exc.reason

                if isinstance(reason, (TimeoutError, socket.timeout)):
                    call.cause = exc
                    raise EvaluationExecutionError(
                        "Agent endpoint timed out after "
                        f"{self._timeout:g}s; the request was not retried "
                        "because the agent may already be working on it.",
                        stop_reason=StopReason.TIMEOUT,
                    ) from None

                if attempt < self._max_attempts and self._repeats(
                    call, exc, self._delay(attempt)
                ):
                    continue

                call.cause = exc
                raise EvaluationExecutionError(
                    "Agent endpoint is unreachable after "
                    f"{attempt} attempt(s): {type(reason).__name__}.",
                    stop_reason=StopReason.AGENT_ERROR,
                ) from None
            except (TimeoutError, socket.timeout) as exc:
                call.cause = exc
                raise EvaluationExecutionError(
                    "Agent endpoint timed out after "
                    f"{self._timeout:g}s; the request was not retried because "
                    "the agent may already be working on it.",
                    stop_reason=StopReason.TIMEOUT,
                ) from None

            return self._decode(body)

    def _repeats(self, call: _Call, error: Exception, delay: float) -> bool:
        if call.repeats is None:
            self._sleep(delay)
            return True

        call.repeats.request_failed(call.failed_request(error))
        self._sleep(delay)
        started = self._clock()
        allowed = call.repeats.may_repeat()
        call.storing_seconds += self._clock() - started
        return allowed

    def _decode(self, body: bytes) -> Mapping[str, Any]:
        try:
            document = read_answer_json(body.decode("utf-8"))
        except UnreadableAnswer as problem:
            raise refused_answer(
                f"Agent endpoint returned an answer that cannot be read: {problem}.",
                DetailCode.OUT_OF_RANGE,
            ) from None
        except (UnicodeDecodeError, json.JSONDecodeError) as problem:
            raise refused_answer(
                "Agent endpoint returned a non-JSON body: " + _detail(body),
                _body_problem(body, problem),
            ) from None

        if not isinstance(document, Mapping):
            raise refused_answer(
                "Agent endpoint returned JSON that is not an object: "
                + _detail(body),
                DetailCode.NOT_AN_OBJECT,
            )

        return document

    def _delay(
        self,
        attempt: int,
        headers: Mapping[str, str] | None = None,
    ) -> float:
        retry_after = _retry_after(headers)

        if retry_after is not None:
            return min(retry_after, MAX_RETRY_DELAY_SECONDS)

        return min(
            RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1)),
            MAX_RETRY_DELAY_SECONDS,
        )


def _body_problem(body: bytes, problem: ValueError) -> DetailCode:
    if isinstance(problem, UnicodeDecodeError):
        return DetailCode.NOT_UTF8
    return DetailCode.NOT_JSON if body.strip() else DetailCode.EMPTY_BODY


def _retry_after(headers: Mapping[str, str] | None) -> float | None:
    if not headers:
        return None

    value = headers.get("Retry-After")

    if not isinstance(value, str):
        return None

    try:
        seconds = float(value.strip())
    except ValueError:
        return None

    return seconds if seconds >= 0 else None


def _positive_float(environ: Mapping[str, str], name: str, default: float) -> float:
    raw = environ.get(name)

    if raw is None or not raw.strip():
        return default

    try:
        value = float(raw)
    except ValueError:
        raise EvaluationConfigurationError(
            f"{name} must be a number of seconds."
        ) from None

    if value <= 0:
        raise EvaluationConfigurationError(
            f"{name} must be a positive number of seconds."
        )

    return value


def _positive_int(environ: Mapping[str, str], name: str, default: int) -> int:
    raw = environ.get(name)

    if raw is None or not raw.strip():
        return default

    try:
        value = int(raw)
    except ValueError:
        raise EvaluationConfigurationError(
            f"{name} must be a whole number."
        ) from None

    if value < 1:
        raise EvaluationConfigurationError(f"{name} must be at least 1.")

    return value


def http_invoker_from_environment(
    environ: Mapping[str, str] | None = None,
) -> HttpAgentInvoker | None:
    """Build the invoker from ``AI_EVAL_AGENT_*``, or ``None`` when unset.

    ``None`` is the honest answer for a deployment with no configured agent:
    the caller decides whether that is fatal, and no host is guessed. Values are
    never echoed — an error names the variable, not what it contained.
    """
    resolved = os.environ if environ is None else environ
    url = resolved.get(ENV_URL)

    if url is None or not url.strip():
        return None

    return HttpAgentInvoker(
        url=url,
        token=resolved.get(ENV_TOKEN),
        timeout=_positive_float(
            resolved,
            ENV_TIMEOUT,
            DEFAULT_TIMEOUT_SECONDS,
        ),
        max_attempts=_positive_int(
            resolved,
            ENV_MAX_ATTEMPTS,
            DEFAULT_MAX_ATTEMPTS,
        ),
    )


__all__ = [
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_TIMEOUT_SECONDS",
    "HttpAgentInvoker",
    "RETRYABLE_STATUSES",
    "http_invoker_from_environment",
]
