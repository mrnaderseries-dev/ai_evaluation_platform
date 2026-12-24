"""A real model transport for the judge and the embedder, with no new dependency.

Why an OpenAI-compatible client
-------------------------------
The platform is deliberately agent-agnostic and vendor-free: it has no provider
SDK, no vendor model names and no HTTP client for inference. It still has to be
able to *measure* groundedness and semantic similarity in production, which
needs a model.

``/chat/completions`` and ``/embeddings`` are the de-facto wire format for
inference servers, not a vendor: llama.cpp's server, Ollama, vLLM, LM Studio,
and most hosted gateways all expose it. Speaking that format means a deployment
supplies a URL and a model name and this platform can measure — locally, for
free, or against a hosted endpoint — without this package knowing which one.

Transport uses the standard library ``urllib``. That is a deliberate constraint:
adding ``httpx``/``requests``/``openai`` to the runtime dependencies for two JSON
posts would be a dependency the platform's own rules do not justify, and
``pyproject.toml`` explicitly asks for the dependency list to reflect what the
code actually imports.

Configuration (environment only)
--------------------------------
``AI_EVAL_LLM_BASE_URL``
    Base URL of the inference server, e.g. ``http://127.0.0.1:11434/v1`` or
    ``https://host/v1``. Required for either engine.
``AI_EVAL_LLM_API_KEY``
    Optional bearer token. Never logged, never echoed in an error.
``AI_EVAL_JUDGE_MODEL``
    Model name used by the groundedness judge. Required for the judge.
``AI_EVAL_EMBEDDING_MODEL``
    Model name used for embeddings. Required for the embedder.
``AI_EVAL_EMBEDDING_BASE_URL``
    Optional override, for deployments that serve embeddings elsewhere.
``AI_EVAL_LLM_TIMEOUT_SECONDS``
    Per-request timeout, default ``30``.

Nothing is configured by default. ``chat_model_from_environment()`` and
``embedder_from_environment()`` return ``None`` when their settings are absent,
so "no model configured" stays an explicit, reportable fact rather than a
silently degraded measurement.
"""

from __future__ import annotations

import json
import math
import os
import socket
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from typing import Any

from ..failures import MeasurementFailureKind
from ..manifest import provider_host
from .protocols import (
    EngineConfigurationError,
    EngineResponseError,
    EngineTransportError,
)

DEFAULT_TIMEOUT_SECONDS = 30.0

ENV_BASE_URL = "AI_EVAL_LLM_BASE_URL"
ENV_API_KEY = "AI_EVAL_LLM_API_KEY"
ENV_JUDGE_MODEL = "AI_EVAL_JUDGE_MODEL"
ENV_EMBEDDING_MODEL = "AI_EVAL_EMBEDDING_MODEL"
ENV_EMBEDDING_BASE_URL = "AI_EVAL_EMBEDDING_BASE_URL"
ENV_TIMEOUT = "AI_EVAL_LLM_TIMEOUT_SECONDS"

#: Bodies are truncated in error messages: a provider's error page is not this
#: platform's log, and it can be arbitrarily large.
_MAX_DETAIL_CHARS = 300

USER_AGENT = "ai-eval-platform-judge-client/1"


def _join(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def _detail(body: bytes | str) -> str:
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    text = " ".join(text.split())
    if len(text) > _MAX_DETAIL_CHARS:
        text = text[:_MAX_DETAIL_CHARS] + "…"
    return text or "<empty response body>"


def _is_timeout(error: object) -> bool:
    return isinstance(error, (TimeoutError, socket.timeout))


class _JsonClient:
    """POST JSON, decode JSON. The only place that touches the network."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise EngineConfigurationError(
                "An inference endpoint is required (base URL is empty)."
            )
        if timeout <= 0:
            raise EngineConfigurationError("timeout must be positive.")

        self._base_url = base_url.strip()
        self._timeout = float(timeout)
        # Kept private and never rendered: an error message must not carry it.
        self._api_key = api_key.strip() if api_key and api_key.strip() else None

    @property
    def endpoint(self) -> str:
        """The configured base URL, safe to report (it carries no credential)."""
        return self._base_url

    @property
    def provider_host(self) -> str | None:
        return provider_host(self._base_url)

    def post(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        url = _join(self._base_url, path)
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }

        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"

        request = urllib.request.Request(
            url, data=body, headers=headers, method="POST"
        )

        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            # Read then close: the body of a 4xx/5xx is the useful part.
            try:
                detail = _detail(exc.read())
            except Exception:  # pragma: no cover - body already consumed
                detail = "<unreadable error body>"
            error = EngineTransportError(
                f"POST {url} returned HTTP {exc.code}: {detail}"
            )
            error.status_code = exc.code
            error.retry_after = (
                exc.headers.get("Retry-After") if exc.headers is not None else None
            )
            raise error from None
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if _is_timeout(reason):
                raise EngineTransportError(
                    f"request to {url} timed out: {reason}",
                    failure_kind=MeasurementFailureKind.TIMEOUT,
                ) from None
            raise EngineTransportError(
                f"could not reach {url}: {reason}"
            ) from None
        except (TimeoutError, OSError) as exc:
            if _is_timeout(exc):
                raise EngineTransportError(
                    f"request to {url} timed out: {exc}",
                    failure_kind=MeasurementFailureKind.TIMEOUT,
                ) from None
            raise EngineTransportError(
                f"request to {url} failed: {exc}"
            ) from None

        try:
            decoded = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise EngineResponseError(
                f"{url} did not return JSON: {_detail(raw)}"
            ) from exc

        if not isinstance(decoded, dict):
            raise EngineResponseError(
                f"{url} returned {type(decoded).__name__}, expected a JSON object."
            )

        return decoded


class OpenAICompatibleChatModel:
    """A ``ChatModel`` over an OpenAI-compatible ``/chat/completions``."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if not isinstance(model, str) or not model.strip():
            raise EngineConfigurationError(
                "A judge model name is required (model is empty)."
            )

        self.model = model.strip()
        self.last_finish_reason: str | None = None
        self._client = _JsonClient(
            base_url=base_url, api_key=api_key, timeout=timeout
        )

    @property
    def provider_host(self) -> str | None:
        return self._client.provider_host

    def generate(
        self,
        prompt: str,
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> str:
        self.last_finish_reason = None

        if not isinstance(prompt, str) or not prompt.strip():
            raise EngineResponseError("A prompt is required.")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": float(temperature),
            "stream": False,
        }

        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)

        data = self._client.post("chat/completions", payload)

        choices = data.get("choices")

        if not isinstance(choices, list) or not choices:
            raise EngineResponseError(
                "chat completion contained no choices; the model produced no "
                "output to grade."
            )

        first = choices[0]

        if not isinstance(first, Mapping):
            raise EngineResponseError("chat completion choice was not an object.")

        finish_reason = first.get("finish_reason")
        self.last_finish_reason = (
            finish_reason if isinstance(finish_reason, str) else None
        )

        message = first.get("message")

        if not isinstance(message, Mapping):
            raise EngineResponseError(
                "chat completion choice carried no message object."
            )

        content = message.get("content")

        # Some servers return content as a list of parts.
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, Mapping)
            )

        if not isinstance(content, str) or not content.strip():
            raise EngineResponseError(
                "chat completion message was empty; there is nothing to parse."
            )

        return content


class OpenAICompatibleEmbedder:
    """An ``Embedder`` over an OpenAI-compatible ``/embeddings``."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if not isinstance(model, str) or not model.strip():
            raise EngineConfigurationError(
                "An embedding model name is required (model is empty)."
            )

        self.model = model.strip()
        self._client = _JsonClient(
            base_url=base_url, api_key=api_key, timeout=timeout
        )

    @property
    def provider_host(self) -> str | None:
        return self._client.provider_host

    def embed(self, text: str) -> tuple[float, ...]:
        return self.embed_many([text])[0]

    def embed_many(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        items = list(texts)

        if not items:
            return ()

        for item in items:
            if not isinstance(item, str):
                raise ValueError("embeddings can only be requested for strings.")

        data = self._client.post(
            "embeddings", {"model": self.model, "input": items}
        )

        entries = data.get("data")

        if not isinstance(entries, list):
            raise EngineResponseError(
                "embedding response carried no `data` array."
            )

        if len(entries) != len(items):
            raise EngineResponseError(
                f"asked for {len(items)} embedding(s) but received "
                f"{len(entries)}; refusing a misaligned result."
            )

        # The wire format allows any order and an explicit `index`; trust the
        # index when it is present, because pairing text A with text B's vector
        # would silently invert a similarity score.
        ordered: list[Any] = entries

        if all(
            isinstance(entry, Mapping) and isinstance(entry.get("index"), int)
            for entry in entries
        ):
            ordered = sorted(entries, key=lambda entry: entry["index"])
            indexes = [entry["index"] for entry in ordered]
            if indexes != list(range(len(items))):
                raise EngineResponseError(
                    f"embedding indexes were {indexes}, expected "
                    f"0..{len(items) - 1}."
                )

        vectors: list[tuple[float, ...]] = []

        for position, entry in enumerate(ordered):
            if not isinstance(entry, Mapping):
                raise EngineResponseError(
                    f"embedding entry {position} was not an object."
                )

            raw = entry.get("embedding")

            if not isinstance(raw, list) or not raw:
                raise EngineResponseError(
                    f"embedding entry {position} carried no vector."
                )

            vector: list[float] = []

            for value in raw:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise EngineResponseError(
                        f"embedding entry {position} contained a non-numeric "
                        f"value ({type(value).__name__})."
                    )
                number = float(value)
                if not math.isfinite(number):
                    raise EngineResponseError(
                        f"embedding entry {position} contained a non-finite "
                        "value."
                    )
                vector.append(number)

            vectors.append(tuple(vector))

        dimensions = {len(vector) for vector in vectors}

        if len(dimensions) != 1:
            raise EngineResponseError(
                f"embedding response mixed vector dimensions {sorted(dimensions)}."
            )

        return tuple(vectors)


def _timeout_from(environ: Mapping[str, str]) -> float:
    raw = environ.get(ENV_TIMEOUT)

    if raw is None or not raw.strip():
        return DEFAULT_TIMEOUT_SECONDS

    try:
        value = float(raw)
    except ValueError as exc:
        raise EngineConfigurationError(
            f"{ENV_TIMEOUT} must be a number, got {raw!r}."
        ) from exc

    if value <= 0:
        raise EngineConfigurationError(f"{ENV_TIMEOUT} must be positive.")

    return value


def _setting(environ: Mapping[str, str], name: str) -> str | None:
    raw = environ.get(name)
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def chat_model_from_environment(
    environ: Mapping[str, str] | None = None,
) -> OpenAICompatibleChatModel | None:
    """The configured judge model, or ``None`` when nothing is configured."""
    source = os.environ if environ is None else environ

    base_url = _setting(source, ENV_BASE_URL)
    model = _setting(source, ENV_JUDGE_MODEL)

    if base_url is None or model is None:
        return None

    return OpenAICompatibleChatModel(
        base_url=base_url,
        model=model,
        api_key=_setting(source, ENV_API_KEY),
        timeout=_timeout_from(source),
    )


def embedder_from_environment(
    environ: Mapping[str, str] | None = None,
) -> OpenAICompatibleEmbedder | None:
    """The configured embedder, or ``None`` when nothing is configured."""
    source = os.environ if environ is None else environ

    base_url = _setting(source, ENV_EMBEDDING_BASE_URL) or _setting(
        source, ENV_BASE_URL
    )
    model = _setting(source, ENV_EMBEDDING_MODEL)

    if base_url is None or model is None:
        return None

    return OpenAICompatibleEmbedder(
        base_url=base_url,
        model=model,
        api_key=_setting(source, ENV_API_KEY),
        timeout=_timeout_from(source),
    )


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "ENV_API_KEY",
    "ENV_BASE_URL",
    "ENV_EMBEDDING_BASE_URL",
    "ENV_EMBEDDING_MODEL",
    "ENV_JUDGE_MODEL",
    "ENV_TIMEOUT",
    "OpenAICompatibleChatModel",
    "OpenAICompatibleEmbedder",
    "USER_AGENT",
    "chat_model_from_environment",
    "embedder_from_environment",
]
