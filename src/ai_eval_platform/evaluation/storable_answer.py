from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from math import isfinite
from typing import Any

from .agent_failure import DetailCode, refused_answer
from .errors import EvaluationExecutionError

_SURROGATE = re.compile("[\ud800-\udfff]")
_UNSTORABLE_TEXT = re.compile("[\x00\ud800-\udfff]")


def _leaves(value: Any) -> Iterator[Any]:
    waiting = [value]

    while waiting:
        item = waiting.pop()

        if isinstance(item, Mapping):
            waiting.extend(item.keys())
            waiting.extend(item.values())
        elif isinstance(item, (list, tuple)):
            waiting.extend(item)
        else:
            yield item


def _has_text(value: Any, pattern: re.Pattern[str]) -> bool:
    return any(
        isinstance(leaf, str) and pattern.search(leaf) is not None
        for leaf in _leaves(value)
    )


def _has_endless_number(value: Any) -> bool:
    return any(isinstance(leaf, float) and not isfinite(leaf) for leaf in _leaves(value))


def _refused(field: str) -> EvaluationExecutionError:
    return refused_answer(
        f"The agent sent a value in '{field}' that the platform cannot store.",
        DetailCode.OUT_OF_RANGE,
        field,
    )


def _contract_texts(answer: Any) -> Iterator[tuple[str, Any]]:
    yield "context_resources", answer.context_resources

    for call in answer.model_calls:
        yield "model_calls.model", call.model
        yield "model_calls.version", call.version
        yield "model_calls.provider", call.provider

    if not answer.model_calls:
        yield "model_calls.model", answer.model_name
        yield "model_calls.version", answer.model_version
        yield "model_calls.provider", answer.model_provider

    for call in answer.tool_calls:
        yield "tool_calls.name", call.name
        yield "tool_calls.error_code", call.error_code


def _free_values(answer: Any) -> Iterator[tuple[str, Any]]:
    if answer.context_resources:
        yield "citations", answer.citations
        yield (
            "context_contents",
            answer.context_contents[: len(answer.context_resources)],
        )

    for call in answer.tool_calls:
        yield "tool_calls", (call.arguments, call.result, call.error)


def refuse_unstorable_answer(answer: Any, *, tenant_owned: bool) -> None:
    if _has_text(answer.content, _UNSTORABLE_TEXT):
        raise _refused("content")

    if answer.events is not None:
        return

    contract_pattern = _UNSTORABLE_TEXT if tenant_owned else _SURROGATE

    for field, value in _contract_texts(answer):
        if _has_text(value, contract_pattern):
            raise _refused(field)

    for field, value in _free_values(answer):
        if _has_endless_number(value) or (
            tenant_owned and _has_text(value, _UNSTORABLE_TEXT)
        ):
            raise _refused(field)


def refuse_unstorable_steps(
    documents: Iterable[Mapping[str, Any]], *, tenant_owned: bool
) -> None:
    if tenant_owned and any(
        _has_text((item["payload"], item["derived_from"]), _UNSTORABLE_TEXT)
        for item in documents
    ):
        raise _refused("events")


__all__ = ["refuse_unstorable_answer", "refuse_unstorable_steps"]
