from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
    ExpectedAction,
    ToolCall,
)
from ..evaluator import Evaluator
from ..failures import MeasurementFailureKind
from ..manifest import EvaluatorManifest

BASIS = "agent_reported_tool_calls"
BASIS_FEEDBACK = (
    "Judged from the tool calls that the agent reported, not the real state of "
    "the system it changed."
)


def _same(expected: Any, reported: Any) -> bool:
    if isinstance(expected, Mapping) and isinstance(reported, Mapping):
        return expected.keys() == reported.keys() and all(
            _same(value, reported[key]) for key, value in expected.items()
        )

    if isinstance(expected, (list, tuple)) and isinstance(reported, (list, tuple)):
        return len(expected) == len(reported) and all(map(_same, expected, reported))

    if isinstance(expected, bool) or isinstance(reported, bool):
        return expected is reported

    return expected == reported


def _outcome(call: ToolCall) -> bool | None:
    return None if call.success and call.error else call.success


def _grouped(calls: list[ToolCall]) -> list[ExpectedAction]:
    groups: list[ExpectedAction] = []

    for call in calls:
        for index, group in enumerate(groups):
            if group.tool == call.name and _same(group.arguments, call.arguments):
                groups[index] = ExpectedAction(
                    group.tool, group.arguments, group.count + 1
                )
                break
        else:
            groups.append(ExpectedAction(call.name, call.arguments))

    return groups


def _count(action: ExpectedAction, among: tuple[ExpectedAction, ...]) -> int:
    return sum(
        other.count
        for other in among
        if other.tool == action.tool and _same(other.arguments, action.arguments)
    )


def _difference(action: ExpectedAction, expected: int, reported: int) -> dict[str, Any]:
    return {
        "tool": action.tool,
        "argument_names": sorted(action.arguments),
        "expected": expected,
        "reported": reported,
    }


class ExpectedActionsEvaluator(Evaluator):
    metric_name = "expected_actions"
    implementation_version = "expected_actions/1"

    @property
    def manifest(self) -> EvaluatorManifest:
        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=self.implementation_version,
            engine_kind="deterministic",
            output_schema_version="boolean_pass/1",
        )

    def evaluate(self, target: EvaluationTarget) -> EvaluationMeasurement:
        declared = target.criteria.expected_actions if target.criteria else None

        if declared is None:
            return self._unavailable("The case declares no 'expected_actions'.")

        if target.context.error is not None:
            return self._unavailable(
                "The run ended with an error, so its writes may not all be reported."
            )

        calls = target.context.tool_calls
        writes = [call for call in calls if call.name in declared.write_tools]
        unknown = sorted({call.name for call in writes if _outcome(call) is None})

        if unknown:
            return self._unavailable(
                f"The outcome of a write is not known: {', '.join(unknown)}."
            )

        reported = tuple(_grouped([call for call in writes if _outcome(call)]))
        missing = [
            _difference(action, action.count, found)
            for action in declared.actions
            if (found := _count(action, reported)) < action.count
        ]
        extra = [
            _difference(action, wanted, action.count)
            for action in reported
            if (wanted := _count(action, declared.actions)) < action.count
        ]
        passed = not missing and not extra
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=float(passed),
            score=float(passed),
            passed=passed,
            feedback=(
                BASIS_FEEDBACK
                if passed
                else f"{BASIS_FEEDBACK} Missing writes: {missing}; extra or "
                f"repeated writes: {extra}."
            ),
            metadata={
                "basis": BASIS,
                "write_tools": list(declared.write_tools),
                "missing": missing,
                "extra": extra,
                "other_tools": sorted(
                    {call.name for call in calls} - set(declared.write_tools)
                ),
            },
        )

    def _unavailable(self, feedback: str) -> EvaluationMeasurement:
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.UNAVAILABLE,
            feedback=feedback,
            metadata={"basis": BASIS},
            failure_kind=MeasurementFailureKind.MISSING_INPUT,
        )
