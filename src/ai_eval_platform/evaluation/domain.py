from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .failures import MeasurementFailureKind
from .text_checks import TextCheck, parse_text_check


class EvaluationStatus(StrEnum):
    SUCCESS = "success"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


def measurement_status(metrics: object) -> EvaluationStatus | None:
    """The status a persisted result's ``metrics`` payload declares, if any.

    Returns ``None`` whenever the payload cannot be trusted to say anything:
    it is not a mapping, carries no ``status``, or carries a value outside
    :class:`EvaluationStatus`. Callers must read ``None`` as "not measured".

    This exists so no reader has to reach into the JSON column with
    ``.get("status")`` and discover malformed evidence by raising: a verdict
    that looked up an unknown key, or crashed on a non-mapping, must never end
    up counting as a success.
    """
    if not isinstance(metrics, Mapping):
        return None

    raw = metrics.get("status")

    if not isinstance(raw, str):
        return None

    try:
        return EvaluationStatus(raw)
    except ValueError:
        return None

@dataclass(frozen=True)
class LatencyPhase:
    name:str
    duration_ms:int | float
    metadata:dict[str,Any]

@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True)
class ModelInfo:
    name: str
    version: str | None = None
    provider: str | None = None


@dataclass(frozen=True)
class ContextSource:
    """Retrieved context as the evaluators see it.

    ``items`` are resource *identifiers* — stable, comparable, and exactly what
    retrieval recall needs against ``criteria.expected_context_sources``.

    ``contents`` are the retrieved texts themselves. They are kept separate on
    purpose: an identifier says *which* chunk was retrieved, and only the text
    can say whether an answer is supported by it. A judge handed identifiers
    can only produce a number with no basis, so ``GroundednessEvaluator``
    refuses to measure when ``contents`` is empty instead of grading ids.

    The tuples are not index-aligned: a producer may supply text for some
    resources and not others, and ``contents`` simply omits the ones it cannot
    describe.
    """

    source: str
    method: str | None = None
    items: tuple[Any, ...] = ()
    contents: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    result: Any = None
    latency_ms: int | None = None
    error: str | None = None
    success: bool | None = field(default=None, compare=False)


@dataclass(frozen=True)
class ErrorInfo:
    error_type: str
    message: str | None = None
    stage: str | None = None

@dataclass(frozen=True)
class Citation:
    source:str
    location:str|None=None



@dataclass
class EvaluationContext:
    input: str | None = None
    output: str | None = None
    model: ModelInfo | None = None
    token_usage: TokenUsage | None = None
    latency_ms: int | float | None = None
    latency_phases:tuple[LatencyPhase,...]=()
    citations:tuple[Citation,...]=()
    context_source: ContextSource | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    error: ErrorInfo | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    refused: bool = False


#: The per-case key a dataset row uses to declare what an evaluation can
#: measure beyond answer correctness. Free-form metadata keys are never
#: interpreted; only this reserved object is, and only when the dataset author
#: writes it.
CASE_CRITERIA_METADATA_KEY = "evaluation_criteria"

_CASE_CRITERIA_FIELDS = frozenset(
    {
        "required_tools",
        "forbidden_tools",
        "expected_arguments",
        "max_latency_ms",
        "expected_context_sources",
        "expected_actions",
        "answer_text",
    }
)


def _case_string_tuple(
    payload: Mapping[str, Any], name: str, label: str | None = None
) -> tuple[str, ...]:
    raw = payload.get(name, ())
    name = label or name

    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise ValueError(
            f"{CASE_CRITERIA_METADATA_KEY}.{name} must be a list of "
            "non-empty strings."
        )

    values: list[str] = []

    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"{CASE_CRITERIA_METADATA_KEY}.{name} must contain only "
                "non-empty strings."
            )

        values.append(item.strip())

    return tuple(values)


def _case_expected_arguments(
    payload: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    raw = payload.get("expected_arguments", {})

    if not isinstance(raw, Mapping):
        raise ValueError(
            f"{CASE_CRITERIA_METADATA_KEY}.expected_arguments must be a "
            "mapping of tool name to argument subset."
        )

    arguments: dict[str, dict[str, Any]] = {}

    for tool_name, expected in raw.items():
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValueError(
                f"{CASE_CRITERIA_METADATA_KEY}.expected_arguments keys must "
                "be non-empty tool names."
            )

        if not isinstance(expected, Mapping):
            raise ValueError(
                CASE_CRITERIA_METADATA_KEY
                + ".expected_arguments["
                + repr(tool_name)
                + "] must be a mapping."
            )

        arguments[tool_name.strip()] = dict(expected)

    return arguments


def _case_max_latency_ms(payload: Mapping[str, Any]) -> int | None:
    raw = payload.get("max_latency_ms")

    if raw is None:
        return None

    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ValueError(
            f"{CASE_CRITERIA_METADATA_KEY}.max_latency_ms must be a positive "
            "integer number of milliseconds."
        )

    return raw


@dataclass(frozen=True)
class ExpectedAction:
    tool: str
    arguments: Mapping[str, Any]
    count: int = 1


@dataclass(frozen=True)
class ExpectedActions:
    write_tools: tuple[str, ...]
    actions: tuple[ExpectedAction, ...]


@dataclass(frozen=True)
class AnswerText:
    must_mention: tuple[TextCheck, ...] = ()
    must_not_contain: tuple[TextCheck, ...] = ()


def _case_object(
    raw: Any,
    name: str,
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
) -> Mapping[str, Any]:
    if (
        not isinstance(raw, Mapping)
        or not required <= set(raw)
        or not set(raw) <= required | optional
    ):
        fields = ", ".join(sorted(required | optional))
        raise ValueError(
            f"{CASE_CRITERIA_METADATA_KEY}.{name} must be an object with the "
            f"fields {fields}"
            + (f"; {', '.join(sorted(optional))} may be left out." if optional else ".")
        )

    return raw


def _expected_action(raw: Any, name: str, write_tools: tuple[str, ...]) -> ExpectedAction:
    entry = _case_object(
        raw, name, frozenset({"tool", "arguments"}), frozenset({"count"})
    )
    tool, arguments, count = entry["tool"], entry["arguments"], entry.get("count", 1)

    if tool not in write_tools:
        raise ValueError(
            f"{CASE_CRITERIA_METADATA_KEY}.{name}.tool must be one of the "
            "declared write_tools."
        )

    if not isinstance(arguments, Mapping):
        raise ValueError(
            f"{CASE_CRITERIA_METADATA_KEY}.{name}.arguments must be an object."
        )

    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError(
            f"{CASE_CRITERIA_METADATA_KEY}.{name}.count must be a positive integer."
        )

    return ExpectedAction(tool, dict(arguments), count)


def _case_expected_actions(payload: Mapping[str, Any]) -> ExpectedActions | None:
    name = "expected_actions"

    if name not in payload:
        return None

    raw = _case_object(payload[name], name, frozenset({"write_tools", "actions"}))
    write_tools = _case_string_tuple(raw, "write_tools", f"{name}.write_tools")

    if not write_tools or len(set(write_tools)) != len(write_tools):
        raise ValueError(
            f"{CASE_CRITERIA_METADATA_KEY}.{name}.write_tools must name at least "
            "one tool and none twice."
        )

    if not isinstance(raw["actions"], (list, tuple)):
        raise ValueError(
            f"{CASE_CRITERIA_METADATA_KEY}.{name}.actions must be a list."
        )

    actions = tuple(
        _expected_action(entry, f"{name}.actions[{index}]", write_tools)
        for index, entry in enumerate(raw["actions"])
    )

    for index, action in enumerate(actions):
        if any(
            action.tool == other.tool and action.arguments == other.arguments
            for other in actions[:index]
        ):
            raise ValueError(
                f"{CASE_CRITERIA_METADATA_KEY}.{name}.actions[{index}] repeats an "
                "action; use count."
            )

    return ExpectedActions(write_tools, actions)


def _case_answer_text(payload: Mapping[str, Any]) -> AnswerText | None:
    name = "answer_text"

    if name not in payload:
        return None

    fields = frozenset({"must_mention", "must_not_contain"})
    raw = _case_object(payload[name], name, frozenset(), fields)

    if not raw:
        raise ValueError(f"{CASE_CRITERIA_METADATA_KEY}.{name} declares no check.")

    checks: dict[str, tuple[TextCheck, ...]] = {}

    for field_name, entries in raw.items():
        where = f"{CASE_CRITERIA_METADATA_KEY}.{name}.{field_name}"

        if not isinstance(entries, (list, tuple)) or not entries:
            raise ValueError(f"{where} must be a list with entries.")

        try:
            checks[field_name] = tuple(map(parse_text_check, entries))
        except ValueError as exc:
            raise ValueError(f"{where} {exc}") from None

    return AnswerText(**checks)


@dataclass
class EvaluationCriteria:
    expected_output: str | None = None
    required_tools: tuple[str, ...] = ()
    forbidden_tools: tuple[str, ...] = ()
    #: Expected argument subsets per required tool. A call matches when every
    #: declared key/value is equal; undeclared argument keys are permitted.
    #: This is caller-supplied criteria, not inferred from observed calls.
    expected_arguments: dict[str, dict[str, Any]] = field(default_factory=dict)
    max_latency_ms: int | None = None
    expected_context_sources: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    expected_actions: ExpectedActions | None = None
    answer_text: AnswerText | None = None

    @classmethod
    def from_case_metadata(
        cls,
        metadata: Mapping[str, Any] | None,
        *,
        expected_output: str | None = None,
    ) -> "EvaluationCriteria":
        """Criteria a dataset row declares for its case, validated strictly.

        A case without an ``evaluation_criteria`` object declares nothing, so
        the criteria carry only the expected answer and evaluators that need
        more context report ``unavailable``. That is the fail-closed default,
        not a passing measurement.

        The reserved object is the only metadata that is interpreted; arbitrary
        keys are ignored. Its fields are validated rather than coerced, so a
        malformed declaration fails the evaluation instead of silently
        degrading into "nothing was declared".
        """
        if metadata is None:
            return cls(expected_output=expected_output)

        if not isinstance(metadata, Mapping):
            raise ValueError("evaluation case metadata must be a mapping.")

        payload = metadata.get(CASE_CRITERIA_METADATA_KEY)

        if payload is None:
            return cls(expected_output=expected_output)

        if not isinstance(payload, Mapping):
            raise ValueError(
                f"{CASE_CRITERIA_METADATA_KEY} must be a mapping; got "
                f"{type(payload).__name__}."
            )

        unknown = set(payload) - _CASE_CRITERIA_FIELDS

        if unknown:
            raise ValueError(
                f"{CASE_CRITERIA_METADATA_KEY} has unknown fields: "
                + ", ".join(sorted(unknown))
                + ". Known fields: "
                + ", ".join(sorted(_CASE_CRITERIA_FIELDS))
                + "."
            )

        return cls(
            expected_output=expected_output,
            required_tools=_case_string_tuple(payload, "required_tools"),
            forbidden_tools=_case_string_tuple(payload, "forbidden_tools"),
            expected_arguments=_case_expected_arguments(payload),
            max_latency_ms=_case_max_latency_ms(payload),
            expected_context_sources=_case_string_tuple(
                payload, "expected_context_sources"
            ),
            expected_actions=_case_expected_actions(payload),
            answer_text=_case_answer_text(payload),
        )


@dataclass
class EvaluationTarget:
    run_id: str
    context: EvaluationContext
    criteria: EvaluationCriteria | None = None


@dataclass(frozen=True)
class EvaluationMeasurement:
    metric_name: str
    status: EvaluationStatus

    value: float | None = None
    score: float | None = None
    passed: bool | None = None

    feedback: str | None = None
    error_type: str | None = None

    metadata: dict[str, Any] = field(default_factory=dict)

    failure_kind: MeasurementFailureKind | None = None

    def __post_init__(self) -> None:
        if (
            self.failure_kind is not None
            and self.status is EvaluationStatus.SUCCESS
        ):
            raise ValueError(
                "A successful measurement cannot carry a failure kind."
            )
