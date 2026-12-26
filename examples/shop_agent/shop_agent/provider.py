from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx2
import openai
from smolagents import ChatMessage, OpenAIModel
from smolagents.monitoring import TokenUsage

from .error_detail import error_detail
from .models import (
    AgentModel,
    AnsweredCall,
    ModelFactory,
    ProviderError,
    RequestLimitReachedError,
)

KEY_VARIABLE = "SHOP_AGENT_API_KEY"
PROVIDER_TIMEOUT_SECONDS = 60.0
MAX_TOTAL_WAIT_SECONDS = 20.0
MAX_RATE_LIMIT_REPEATS = 3
REPEATABLE_STATUSES = frozenset({408, 429})
WIRE_LOGGERS = ("openai", "httpx2", "httpcore2")
KEY_PATTERN = re.compile(r"[!#-\[\]-~]+")


class ProviderConfigurationError(Exception):
    pass


@dataclass(frozen=True)
class ProviderSettings:
    base_url: str
    model_id: str
    max_requests: int
    timeout_seconds: float = PROVIDER_TIMEOUT_SECONDS
    max_total_wait_seconds: float = MAX_TOTAL_WAIT_SECONDS

    def __post_init__(self) -> None:
        try:
            parts = urlsplit(self.base_url)
            host = parts.hostname
            parts.port
        except ValueError:
            raise ProviderConfigurationError("The base URL is not valid.") from None

        if parts.scheme not in ("http", "https") or not host:
            raise ProviderConfigurationError(
                "The base URL must be a complete http or https URL."
            )

        if parts.username is not None or parts.query or parts.fragment:
            raise ProviderConfigurationError(
                "The base URL must not contain credentials, a query or a fragment."
            )

        if not self.model_id.strip():
            raise ProviderConfigurationError("The model id is required.")

        if self.max_requests < 1:
            raise ProviderConfigurationError("The request limit must be at least 1.")

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).hostname or ""


class RequestBudget:
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._used = 0
        self._lock = threading.Lock()

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    def require(self) -> None:
        with self._lock:
            self._refuse_at_limit()

    def take(self) -> None:
        with self._lock:
            self._refuse_at_limit()
            self._used += 1

    def _refuse_at_limit(self) -> None:
        if self._used >= self._limit:
            raise RequestLimitReachedError(
                f"The limit of {self._limit} provider requests for this server "
                "start is reached. No further request was sent."
            )


class BudgetTransport(httpx2.HTTPTransport):
    def __init__(self, budget: RequestBudget) -> None:
        super().__init__(trust_env=False, retries=0)
        self._budget = budget

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self._budget.take()
        return super().handle_request(request)


class ProviderModel(OpenAIModel):
    def __init__(
        self,
        *,
        settings: ProviderSettings,
        client: openai.OpenAI,
        budget: RequestBudget,
        sleep: Callable[[float], None],
    ) -> None:
        super().__init__(model_id=settings.model_id, client=client, retry=False)
        self._budget = budget
        self._sleep = sleep
        self._wait_left = settings.max_total_wait_seconds
        self._repeats_left = MAX_RATE_LIMIT_REPEATS

    def generate(
        self,
        messages: list[ChatMessage | dict],
        stop_sequences: list[str] | None = None,
        response_format: dict[str, str] | None = None,
        tools_to_call_from: list[Any] | None = None,
        **kwargs: Any,
    ) -> ChatMessage:
        arguments = self._prepare_completion_kwargs(
            messages=messages,
            stop_sequences=stop_sequences,
            response_format=response_format,
            tools_to_call_from=tools_to_call_from,
            model=self.model_id,
            custom_role_conversions=self.custom_role_conversions,
            convert_images_to_image_urls=True,
            **kwargs,
        )
        requests = 0

        while True:
            requests += 1
            started = time.perf_counter()
            answer = self._request(arguments)

            if not isinstance(answer, _RateLimited):
                latency_ms = round((time.perf_counter() - started) * 1000, 3)
                return self._message(answer, requests, latency_ms)

            self._wait(answer)

    def _request(self, arguments: dict[str, Any]) -> Any:
        try:
            return self.client.chat.completions.create(**arguments)
        except openai.APIStatusError as error:
            status = error.status_code
            retry_after = _retry_after(error.response.headers.get("retry-after"))
            detail = self._detail(error.body)
        except openai.APITimeoutError:
            status, reason = None, "The provider did not answer in time."
        except openai.APIConnectionError:
            status, reason = None, "The connection to the provider failed."
        except (openai.OpenAIError, ValueError):
            raise _unusable_answer() from None

        if status is None:
            raise ProviderError(reason, repeatable=True)

        if status == 429:
            return _RateLimited(retry_after, detail)

        raise ProviderError(
            f"The provider answered HTTP {status}.",
            repeatable=status in REPEATABLE_STATUSES or status >= 500,
            detail=detail,
        )

    def _detail(self, body: Any) -> str | None:
        if not isinstance(body, dict):
            return None

        return error_detail(body.get("code"), body.get("message"), self.client.api_key)

    def _wait(self, limited: _RateLimited) -> None:
        self._budget.require()
        retry_after = limited.retry_after

        if retry_after is None:
            reason = "without a usable Retry-After"
        elif retry_after > self._wait_left:
            reason = "with a Retry-After beyond the wait that is left"
        elif self._repeats_left == 0:
            reason = f"after {MAX_RATE_LIMIT_REPEATS} repeats"
        else:
            self._repeats_left -= 1
            self._wait_left -= retry_after
            self._sleep(retry_after)
            return

        raise ProviderError(
            f"The provider answered HTTP 429 {reason}.",
            repeatable=True,
            detail=limited.detail,
        )

    def _message(self, answer: Any, requests: int, latency_ms: float) -> ChatMessage:
        try:
            exposed = self.client.api_key in answer.model_dump_json(warnings=False)
            choice = answer.choices[0].message
            message = ChatMessage(
                role=choice.role,
                content=choice.content,
                tool_calls=choice.tool_calls,
                raw=AnsweredCall(
                    model_id=_known_name(getattr(answer, "model", None)),
                    requests=requests,
                    latency_ms=latency_ms,
                ),
                token_usage=_token_usage(getattr(answer, "usage", None)),
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            detail = self._detail(getattr(answer, "error", None))
            raise _unusable_answer(detail) from None

        if exposed:
            raise ProviderError(
                "The provider's answer repeated the API key and was dropped.",
                repeatable=False,
            )

        return message


@dataclass(frozen=True)
class _RateLimited:
    retry_after: float | None
    detail: str | None


def _unusable_answer(detail: str | None = None) -> ProviderError:
    return ProviderError(
        "The provider's answer cannot be read.", repeatable=False, detail=detail
    )


def _known_name(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _token_usage(usage: Any) -> TokenUsage | None:
    counts = [
        value if isinstance(value, int) and value > 0 else 0
        for value in (
            getattr(usage, "prompt_tokens", None),
            getattr(usage, "completion_tokens", None),
        )
    ]
    return TokenUsage(*counts) if any(counts) else None


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None

    try:
        seconds = float(value)
    except ValueError:
        try:
            moment = parsedate_to_datetime(value)
        except ValueError:
            return None

        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)

        return max(0.0, (moment - datetime.now(timezone.utc)).total_seconds())

    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def provider_model_factory(
    settings: ProviderSettings,
    api_key: str | None,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> ModelFactory:
    if not api_key:
        raise ProviderConfigurationError(f"{KEY_VARIABLE} is not set.")

    if not KEY_PATTERN.fullmatch(api_key):
        raise ProviderConfigurationError(
            f"{KEY_VARIABLE} contains a character that a key cannot have."
        )

    for name in WIRE_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    budget = RequestBudget(settings.max_requests)
    client = openai.OpenAI(
        api_key=api_key,
        base_url=settings.base_url,
        max_retries=0,
        http_client=httpx2.Client(
            transport=BudgetTransport(budget),
            timeout=settings.timeout_seconds,
            follow_redirects=False,
            trust_env=False,
        ),
    )

    def build() -> AgentModel:
        return AgentModel(
            model=ProviderModel(
                settings=settings, client=client, budget=budget, sleep=sleep
            ),
            model_id=settings.model_id,
            model_version=None,
            provider=settings.host,
        )

    return build
