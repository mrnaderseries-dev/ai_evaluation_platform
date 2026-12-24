"""The two injection points that need a model, and the errors they raise.

``GroundednessEvaluator`` and ``SemanticSimilarityEvaluator`` are the only
evaluators that cannot compute a measurement from the target alone: one needs a
grader model, the other an embedding model. Everything else in this package is
deterministic.

This module is deliberately tiny and dependency-free. It defines the *shape* of
the two dependencies so a deployment can supply any provider — a local
llama.cpp/Ollama server, a vLLM deployment, a hosted API, or a fake in a test —
without this package knowing which. No vendor name, no endpoint, no credential
handling, and no HTTP client lives here; see ``openai_compatible`` for one real
implementation of these protocols.

The failure mode that matters most: an engine that cannot answer must *raise*.
A judge that returns a default score, or an embedder that returns a zero vector,
would turn "we could not measure this" into a passing metric, and the completion
barrier exists precisely to stop that.
"""

from __future__ import annotations

from typing import ClassVar, Protocol, Sequence, runtime_checkable

from ..failures import MeasurementFailureKind


class EngineError(RuntimeError):
    """Base class for every failure raised by an evaluation engine."""

    default_failure_kind: ClassVar[MeasurementFailureKind | None] = None

    def __init__(
        self,
        *args: object,
        failure_kind: MeasurementFailureKind | None = None,
    ) -> None:
        super().__init__(*args)
        self.failure_kind = (
            failure_kind if failure_kind is not None else self.default_failure_kind
        )


class EngineConfigurationError(EngineError):
    """The engine is misconfigured (missing endpoint, model or credential).

    Raised at construction time where possible, so a misconfiguration surfaces
    before an evaluation run starts rather than as a failed metric halfway
    through one.
    """


class EngineTransportError(EngineError):
    """The engine could not be reached, or answered with a non-success status."""

    default_failure_kind = MeasurementFailureKind.PROVIDER_ERROR


class EngineResponseError(EngineError):
    """The engine answered, but not in a shape this platform can use."""

    default_failure_kind = MeasurementFailureKind.INVALID_OUTPUT


@runtime_checkable
class ChatModel(Protocol):
    """A text-completion model, as the groundedness judge consumes it.

    ``generate`` must return the model's raw text. It must raise on failure —
    never return a placeholder — because the caller chooses between measuring
    and failing, and only the caller knows which is safe.

    The signature matches ``ai_eval_platform.memory.gate.LLMAdapter`` so one
    adapter can serve both the Memory Gate and the evaluators.
    """

    def generate(
        self,
        prompt: str,
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> str: ...


@runtime_checkable
class Embedder(Protocol):
    """An embedding model, as the similarity engine consumes it.

    ``embed`` returns one vector per call. Implementations are *encouraged* to
    also provide ``embed_many(texts) -> Sequence[Sequence[float]]``; the
    similarity engine uses it when present so a comparison costs one request
    instead of two. It is optional because a single-text embedder is still a
    correct one.

    Every vector must be non-empty, numeric and finite, and all vectors from one
    embedder must share a dimension. The engine validates what it receives
    rather than trusting the provider.
    """

    def embed(self, text: str) -> Sequence[float]: ...


__all__ = [
    "ChatModel",
    "Embedder",
    "EngineConfigurationError",
    "EngineError",
    "EngineResponseError",
    "EngineTransportError",
]
