from __future__ import annotations

import http.client
import ssl
import urllib.error
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from ai_eval_platform.schemas.events.lifecycle_events import StopReason

from .errors import EvaluationExecutionError


class AgentFailureCode(StrEnum):
    CONNECTION_FAILED = "CONNECTION_FAILED"
    CONNECTION_LOST = "CONNECTION_LOST"
    AUTH_REJECTED = "AUTH_REJECTED"
    ENDPOINT_NOT_FOUND = "ENDPOINT_NOT_FOUND"
    RATE_LIMITED = "RATE_LIMITED"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    SERVER_ERROR = "SERVER_ERROR"
    REQUEST_REJECTED = "REQUEST_REJECTED"
    PLATFORM_TIMEOUT = "PLATFORM_TIMEOUT"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class AgentFailure:
    code: AgentFailureCode
    http_status: int | None
    attempts: int


class ReachedAgent(StrEnum):
    NO = "NO"
    MAYBE = "MAYBE"
    YES = "YES"


@dataclass(frozen=True)
class FailedRequest:
    code: AgentFailureCode
    http_status: int | None
    reached_agent: ReachedAgent


class DetailCode(StrEnum):
    EMPTY_BODY = "EMPTY_BODY"
    NOT_UTF8 = "NOT_UTF8"
    NOT_JSON = "NOT_JSON"
    NOT_AN_OBJECT = "NOT_AN_OBJECT"
    WRONG_TYPE = "WRONG_TYPE"
    EMPTY_VALUE = "EMPTY_VALUE"
    MISSING_FIELD = "MISSING_FIELD"
    OUT_OF_RANGE = "OUT_OF_RANGE"
    UNKNOWN_VALUE = "UNKNOWN_VALUE"
    CONFLICTING_FIELDS = "CONFLICTING_FIELDS"
    STEP_REFUSED = "STEP_REFUSED"


@dataclass(frozen=True)
class AnswerDetail:
    code: DetailCode
    field: str | None = None


class RepeatListener(Protocol):
    def request_failed(self, failed: FailedRequest) -> bool: ...

    def may_repeat(self) -> bool: ...


_STATUS_CODES = {
    401: AgentFailureCode.AUTH_REJECTED,
    403: AgentFailureCode.AUTH_REJECTED,
    407: AgentFailureCode.AUTH_REJECTED,
    404: AgentFailureCode.ENDPOINT_NOT_FOUND,
    410: AgentFailureCode.ENDPOINT_NOT_FOUND,
    429: AgentFailureCode.RATE_LIMITED,
    502: AgentFailureCode.SERVICE_UNAVAILABLE,
    503: AgentFailureCode.SERVICE_UNAVAILABLE,
    504: AgentFailureCode.SERVICE_UNAVAILABLE,
}
_LOST = (
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
    http.client.IncompleteRead,
    ssl.SSLEOFError,
)
_NOT_HTTP = (
    http.client.BadStatusLine,
    http.client.LineTooLong,
    http.client.UnknownProtocol,
)


def refused_answer(
    message: str, code: DetailCode, field: str | None = None
) -> EvaluationExecutionError:
    error = EvaluationExecutionError(message, stop_reason=StopReason.INVALID_OUTPUT)
    setattr(error, "answer_detail", AnswerDetail(code, field))
    return error


def answer_detail_of(error: BaseException) -> AnswerDetail | None:
    detail = getattr(error, "answer_detail", None)
    return detail if isinstance(detail, AnswerDetail) else None


def text_problem(value: object) -> DetailCode:
    if value is None:
        return DetailCode.MISSING_FIELD
    return DetailCode.EMPTY_VALUE if isinstance(value, str) else DetailCode.WRONG_TYPE


def choice_problem(value: object) -> DetailCode:
    return DetailCode.UNKNOWN_VALUE if isinstance(value, str) else DetailCode.WRONG_TYPE


def failure_code_for_status(status: int) -> AgentFailureCode:
    if status in _STATUS_CODES:
        return _STATUS_CODES[status]
    if 400 <= status < 500:
        return AgentFailureCode.REQUEST_REJECTED
    if 500 <= status < 600:
        return AgentFailureCode.SERVER_ERROR
    return AgentFailureCode.UNKNOWN


def classify_agent_failure(
    error: BaseException, *, http_status: int | None = None
) -> AgentFailureCode:
    if http_status is not None and not 200 <= http_status < 300:
        return failure_code_for_status(http_status)

    before_the_answer = isinstance(error, urllib.error.URLError)
    found = error.reason if before_the_answer else error

    if isinstance(found, TimeoutError):
        return AgentFailureCode.PLATFORM_TIMEOUT
    if isinstance(found, _LOST):
        return AgentFailureCode.CONNECTION_LOST
    if before_the_answer and isinstance(found, OSError):
        return AgentFailureCode.CONNECTION_FAILED
    if isinstance(found, _NOT_HTTP):
        return AgentFailureCode.INVALID_RESPONSE
    if getattr(found, "stop_reason", None) is StopReason.INVALID_OUTPUT:
        return AgentFailureCode.INVALID_RESPONSE
    return AgentFailureCode.UNKNOWN


__all__ = [
    "AgentFailure",
    "AnswerDetail",
    "DetailCode",
    "AgentFailureCode",
    "FailedRequest",
    "ReachedAgent",
    "RepeatListener",
    "answer_detail_of",
    "choice_problem",
    "classify_agent_failure",
    "failure_code_for_status",
    "refused_answer",
    "text_problem",
]
