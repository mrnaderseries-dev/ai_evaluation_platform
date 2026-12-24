"""Cosine similarity over embeddings supplied by a deployment-provided model.

This module does not embed anything itself. The embedding model is an injected
dependency (``protocols.Embedder``), because a real one is either a downloaded
model or a hosted API — neither of which belongs in a pure-Python evaluation
core, and both of which are the deployment's decision.

The cosine implementation is deliberately strict. An embedder that returns
vectors of different lengths, or values that are not finite numbers, has not
produced a comparable pair; folding that into a number via ``zip`` truncation
would silently report a similarity that nobody measured.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from ..failures import MeasurementFailureKind


def _classified(
    error: Exception, kind: MeasurementFailureKind
) -> Exception:
    setattr(error, "failure_kind", kind)
    return error


def _invalid(error: Exception) -> Exception:
    return _classified(error, MeasurementFailureKind.INVALID_OUTPUT)


def _vector(values: object, *, role: str) -> tuple[float, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise _invalid(
            TypeError(
                f"{role} embedding must be a sequence of numbers, "
                f"got {type(values).__name__}."
            )
        )

    numbers: list[float] = []

    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _invalid(
                TypeError(
                    f"{role} embedding contains a non-numeric value "
                    f"({type(value).__name__})."
                )
            )
        number = float(value)
        if not math.isfinite(number):
            raise _invalid(
                ValueError(f"{role} embedding contains a non-finite value.")
            )
        numbers.append(number)

    if not numbers:
        raise _invalid(ValueError(f"{role} embedding is empty."))

    return tuple(numbers)


def cosine_similarity(embedding_a: object, embedding_b: object) -> float:
    """Cosine similarity of two non-zero vectors of the same dimension."""
    vector_a = _vector(embedding_a, role="first")
    vector_b = _vector(embedding_b, role="second")

    if len(vector_a) != len(vector_b):
        raise _invalid(
            ValueError(
                f"embeddings have different dimensions ({len(vector_a)} and "
                f"{len(vector_b)}); they are not comparable."
            )
        )

    dot = sum(a * b for a, b in zip(vector_a, vector_b))
    norm_a = math.sqrt(sum(a * a for a in vector_a))
    norm_b = math.sqrt(sum(b * b for b in vector_b))

    if norm_a == 0 or norm_b == 0:
        raise _invalid(ValueError("Embeddings must not be zero vectors."))

    similarity = dot / (norm_a * norm_b)

    # Floating point can land a hair outside the range for identical vectors.
    return max(-1.0, min(1.0, similarity))


class EmbeddingSimilarityEngine:
    """Compare two texts by the cosine of their embeddings."""

    def __init__(self, embedder) -> None:
        if embedder is None or not callable(getattr(embedder, "embed", None)):
            raise TypeError(
                "EmbeddingSimilarityEngine needs an embedder with an "
                "embed(text) method."
            )

        self._embedder = embedder

    @property
    def embedder(self) -> object:
        return self._embedder

    def compare(self, text_a: str, text_b: str) -> float:
        """One similarity in [-1, 1]; raises if either text cannot be embedded."""
        if not isinstance(text_a, str) or not isinstance(text_b, str):
            raise _classified(
                TypeError("similarity is only defined for text."),
                MeasurementFailureKind.MISSING_INPUT,
            )
        if not text_a.strip() or not text_b.strip():
            raise _classified(
                ValueError("cannot compare an empty text."),
                MeasurementFailureKind.MISSING_INPUT,
            )

        batch = getattr(self._embedder, "embed_many", None)

        if callable(batch):
            # One request instead of two: cheaper, and the pair is embedded
            # under the same model call.
            vectors = list(batch([text_a, text_b]))
            if len(vectors) != 2:
                raise _invalid(
                    ValueError(
                        f"embedder returned {len(vectors)} vector(s) for 2 texts."
                    )
                )
            first, second = vectors
        else:
            first = self._embedder.embed(text_a)
            second = self._embedder.embed(text_b)

        return cosine_similarity(first, second)


__all__ = ["EmbeddingSimilarityEngine", "cosine_similarity"]
