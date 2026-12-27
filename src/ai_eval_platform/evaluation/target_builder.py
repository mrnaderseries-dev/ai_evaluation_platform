from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.storage.event_order import order_events

from ai_eval_platform.storage.models import Event, EvaluationCase, Run

from .domain import (
    Citation,
    ContextSource,
    ErrorInfo,
    EvaluationContext,
    EvaluationCriteria,
    EvaluationTarget,
    LatencyPhase,
    ModelInfo,
    TokenUsage,
    ToolCall,
)


def _model_name(payload: dict[str, Any]) -> str | None:
    value = payload.get("model_id")
    return value if isinstance(value, str) and value else None


def _call_id(payload: dict[str, Any]) -> str | None:
    value = payload.get("call_id")
    return value if isinstance(value, str) and value else None


def _model_info(payload: dict[str, Any] | None) -> ModelInfo | None:
    if payload is None:
        return None

    name = _model_name(payload)
    if name is None:
        return None

    version = payload.get("model_version")
    provider = payload.get("provider")

    return ModelInfo(
        name=name,
        version=version if isinstance(version, str) else None,
        provider=provider if isinstance(provider, str) else None,
    )


_TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


def _token_total(outputs: Sequence[dict[str, Any]], field: str) -> Any:
    values = [payload.get(field) for payload in outputs]

    if any(value is None for value in values):
        return None

    if len(values) == 1:
        return values[0]

    return sum(values)


def _token_usage(
    model_outputs: Sequence[dict[str, Any]],
    model_called: dict[str, Any] | None,
) -> TokenUsage | None:
    if model_outputs:
        values = {
            field: _token_total(model_outputs, field) for field in _TOKEN_FIELDS
        }

        if any(value is not None for value in values.values()):
            return TokenUsage(**values)

    if model_called is not None:
        input_tokens = model_called.get("input_tokens")

        if input_tokens is not None:
            return TokenUsage(input_tokens=input_tokens)

    return None


def _latency_phase(
    name: str,
    payload: dict[str, Any],
) -> LatencyPhase | None:
    latency_ms = payload.get("latency_ms")

    if not isinstance(latency_ms, (int, float)):
        return None

    if latency_ms < 0:
        return None

    return LatencyPhase(
        name=name,
        duration_ms=latency_ms,
        metadata={},
    )


def _context_source(
    payload: dict[str, Any] | None,
) -> ContextSource | None:
    if payload is None:
        return None

    context_id = payload.get("context_id")

    if not isinstance(context_id, str) or not context_id:
        return None

    resources = payload.get("resources") or []

    items = tuple(
        resource["resource_id"]
        for resource in resources
        if isinstance(resource, dict)
        and isinstance(resource.get("resource_id"), str)
        and resource["resource_id"]
    )

    # The text, when the producer supplied it. A groundedness judgement is only
    # as good as this: ``doc-1`` identifies a chunk, it does not say what the
    # chunk says. Absent content is left absent (not substituted with the id),
    # so the evaluator can report "cannot measure" rather than grade ids.
    contents = tuple(
        resource["content"].strip()
        for resource in resources
        if isinstance(resource, dict)
        and isinstance(resource.get("content"), str)
        and resource["content"].strip()
    )

    return ContextSource(
        source=context_id,
        method=None,
        items=items,
        contents=contents,
    )


def _citations(payload: dict[str, Any]) -> tuple[Citation, ...]:
    """Citations the producer reported alongside the assembled context.

    The platform cannot invent a citation: an answer either cited something or
    it did not, and only the producer knows. An absent list stays absent, which
    the ``citation`` evaluator reports as ``unavailable`` rather than as a
    measured zero.
    """
    entries = payload.get("citations")

    if not isinstance(entries, list):
        return ()

    citations: list[Citation] = []

    for entry in entries:
        if isinstance(entry, str):
            source = entry.strip()

            if source:
                citations.append(Citation(source=source))

            continue

        if not isinstance(entry, dict):
            continue

        source = entry.get("source")

        if not isinstance(source, str) or not source.strip():
            continue

        location = entry.get("location")

        citations.append(
            Citation(
                source=source,
                location=location if isinstance(location, str) else None,
            )
        )

    return tuple(citations)


class EvaluationTargetBuilder:
    @staticmethod
    def criteria_from_case(
        case: EvaluationCase,
    ) -> EvaluationCriteria:
        """The criteria the dataset row declares for this case.

        Only the reserved ``evaluation_criteria`` object in the case metadata
        is read; it is validated by :meth:`EvaluationCriteria.from_case_metadata`
        so an undeclared expectation stays undeclared and a malformed one fails
        loudly. Without it, an evaluator that needs context sources or tool
        expectations reports ``unavailable`` and the completion barrier refuses
        to release on evidence that was never declared.
        """
        return EvaluationCriteria.from_case_metadata(
            case.metadata_json,
            expected_output=case.expected_answer,
        )

    def build(
        self,
        run: Run,
        events: Sequence[Event],
        criteria: EvaluationCriteria | None = None,
        question: str | None = None,
    ) -> EvaluationTarget:
        ordered_events = order_events(events).events

        model_outputs: list[dict[str, Any]] = []
        model_called: dict[str, Any] | None = None
        answer_content: str | None = None
        context_assembled: dict[str, Any] | None = None
        citations: tuple[Citation, ...] = ()

        tool_calls: dict[str, dict[str, Any]] = {}
        tool_order: list[str] = []

        latency_phases: list[LatencyPhase] = []
        refused = False

        for event in ordered_events:
            payload = event.payload or {}
            event_type = event.event_type

            if event_type == EventType.MODEL_OUTPUT.value:
                if _model_name(payload) is not None:
                    model_outputs.append(payload)

                phase = _latency_phase("llm", payload)

                if phase is not None:
                    latency_phases.append(phase)

            elif event_type == EventType.MODEL_CALLED.value:
                if _model_name(payload) is not None:
                    model_called = payload

            elif event_type == EventType.ANSWER_GENERATED.value:
                content = payload.get("content")

                if isinstance(content, str):
                    answer_content = content

            elif event_type == EventType.TOOL_CALLED.value:
                call_id = _call_id(payload)
                tool_name = payload.get("tool_name")

                if (
                    call_id is None
                    or not isinstance(tool_name, str)
                    or not tool_name
                ):
                    continue

                if call_id not in tool_calls:
                    arguments = payload.get("arguments")

                    tool_calls[call_id] = {
                        "name": tool_name,
                        "arguments": (
                            dict(arguments)
                            if isinstance(arguments, dict)
                            else {}
                        ),
                        "result": None,
                        "latency_ms": None,
                        "error": None,
                    }

                    tool_order.append(call_id)
                else:
                    tool_calls[call_id]["success"] = None

            elif event_type == EventType.TOOL_COMPLETED.value:
                call_id = _call_id(payload)
                tool_name = payload.get("tool_name")

                if (
                    call_id is None
                    or not isinstance(tool_name, str)
                    or not tool_name
                ):
                    continue

                call = tool_calls.get(call_id)

                if call is None:
                    call = {
                        "name": tool_name,
                        "arguments": {},
                        "result": None,
                        "latency_ms": None,
                        "error": None,
                    }

                    tool_calls[call_id] = call
                    tool_order.append(call_id)

                call["result"] = payload.get("result")

                success = payload.get("success")
                known = call.get("success", success) is success
                call["success"] = (
                    success if known and isinstance(success, bool) else None
                )

                latency = _latency_phase("tool_call", payload)

                if latency is not None:
                    call["latency_ms"] = latency.duration_ms
                    latency_phases.append(latency)

                error_message = payload.get("error_message")

                if isinstance(error_message, str) and error_message:
                    call["error"] = error_message

            elif event_type == EventType.RUN_COMPLETED.value:
                refused = payload.get("stop_reason") == "AGENT_REFUSED"

            elif event_type == EventType.RETRIEVAL_COMPLETED.value:
                phase = _latency_phase("retrieval", payload)

                if phase is not None:
                    latency_phases.append(phase)

            elif event_type == EventType.CONTEXT_ASSEMBLED.value:
                context_id = payload.get("context_id")

                if isinstance(context_id, str) and context_id:
                    context_assembled = payload
                    citations = _citations(payload)

        error: ErrorInfo | None = None

        if run.error_type:
            error = ErrorInfo(
                error_type=run.error_type,
                message=run.error_message,
            )

        output = (
            run.final_answer
            if run.final_answer is not None
            else answer_content
        )

        context = EvaluationContext(
            input=run.input_text if question is None else question,
            output=output,
            model=(
                _model_info(model_outputs[-1] if model_outputs else None)
                or _model_info(model_called)
            ),
            token_usage=_token_usage(
                model_outputs=model_outputs,
                model_called=model_called,
            ),
            latency_ms=run.duration_ms,
            latency_phases=tuple(latency_phases),
            context_source=_context_source(context_assembled),
            citations=citations,
            tool_calls=tuple(
                ToolCall(
                    name=tool_calls[call_id]["name"],
                    arguments=tool_calls[call_id]["arguments"],
                    result=tool_calls[call_id]["result"],
                    latency_ms=tool_calls[call_id]["latency_ms"],
                    error=tool_calls[call_id]["error"],
                    success=tool_calls[call_id].get("success"),
                )
                for call_id in tool_order
            ),
            error=error,
            metadata=dict(run.metadata_json or {}),
            refused=refused,
        )

        return EvaluationTarget(
            run_id=run.run_id,
            context=context,
            criteria=criteria,
        )