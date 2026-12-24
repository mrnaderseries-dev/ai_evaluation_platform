"""Tool selection measured against declared expectations.

This evaluator can only judge what a case declares. When neither
``EvaluationCriteria.required_tools`` nor ``forbidden_tools`` is populated,
there is no question to answer: observing zero calls, one call or many calls
says nothing about whether the agent selected the right tool. The measurement
is therefore ``unavailable`` rather than a passing score, so a release-required
``tool_usage`` metric cannot be satisfied by evidence that was never declared.

Declared expectations reach the evaluator through ``EvaluationCriteria``, the
``criteria`` argument of ``EvaluationService.evaluate_run``. The platform has
no dataset-level contract for tool expectations: ``EvaluationCase`` carries
``question``, ``expected_answer`` and free-form ``metadata_json`` only, and no
producer populates tool requirements from it. Until that contract exists, the
plan-driven path cannot measure tool selection and fails closed at the
completion barrier when a plan makes ``tool_usage`` release-critical.

Argument correctness is judged only against caller-supplied
``EvaluationCriteria.expected_arguments``, as a subset match per required tool.
Undeclared argument keys are allowed, and expectations for a non-required tool
are rejected as contradictory. Expectations are never inferred from observed
calls. Tool execution errors are observable through ``ToolCall.error`` and
count as a failure for a required tool; a later successful retry can satisfy
the requirement, while repeated calls are not counted as separate actions.
"""

from __future__ import annotations

from ..domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
)
from ..evaluator import Evaluator
from ..failures import MeasurementFailureKind
from ..manifest import EvaluatorManifest


class ToolUsageEvaluator(Evaluator):
    metric_name = "tool_usage"
    implementation_version = "tool_usage/1"

    @property
    def manifest(self) -> EvaluatorManifest:
        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=self.implementation_version,
            engine_kind="deterministic",
            output_schema_version="boolean_pass/1",
        )

    def evaluate(
        self,
        target: EvaluationTarget,
    ) -> EvaluationMeasurement:

        calls = target.context.tool_calls
        tool_names = {call.name for call in calls}
        successful_tool_names = {
            call.name
            for call in calls
            if not call.error
        }

        criteria = target.criteria
        required = set(criteria.required_tools) if criteria is not None else set()
        forbidden = (
            set(criteria.forbidden_tools) if criteria is not None else set()
        )
        expected_arguments = (
            {name: dict(args) for name, args in criteria.expected_arguments.items()}
            if criteria is not None
            else {}
        )

        if not required and not forbidden and not expected_arguments:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                value=float(len(tool_names)),
                feedback=(
                    "No required or forbidden tools were declared for this "
                    "case, so tool selection cannot be evaluated."
                ),
                metadata={"tool_expectations_declared": False},
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        invalid: list[str] = []
        if required & forbidden:
            invalid.append(
                "tools declared both required and forbidden: "
                + ", ".join(sorted(required & forbidden))
            )
        if any(not name.strip() for name in required | forbidden):
            invalid.append("tool names must be non-empty")
        undeclared_arguments = set(expected_arguments) - required
        if undeclared_arguments:
            invalid.append(
                "expected arguments declared for non-required tools: "
                + ", ".join(sorted(undeclared_arguments))
            )

        if invalid:
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                value=float(len(tool_names)),
                feedback="Invalid tool expectations: " + "; ".join(invalid) + ".",
                metadata={
                    "tool_expectations_declared": True,
                    "tool_expectations_valid": False,
                },
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

        missing = required - tool_names
        errored = (required & tool_names) - successful_tool_names
        used_forbidden = forbidden & tool_names

        argument_mismatches: set[str] = set()
        for tool_name, expected in expected_arguments.items():
            matches = any(
                call.name == tool_name
                and not call.error
                and all(
                    call.arguments.get(key) == value
                    for key, value in expected.items()
                )
                for call in calls
            )
            if not matches:
                argument_mismatches.add(tool_name)

        passed = (
            not missing
            and not errored
            and not used_forbidden
            and not argument_mismatches
        )

        feedback = None

        if not passed:
            feedback = (
                f"Missing required tools: {sorted(missing)}; "
                f"Required tools that errored: {sorted(errored)}; "
                f"Required tools with mismatched arguments: "
                f"{sorted(argument_mismatches)}; "
                f"Forbidden tools used: {sorted(used_forbidden)}"
            )

        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            value=float(len(tool_names)),
            score=1.0 if passed else 0.0,
            passed=passed,
            feedback=feedback,
            metadata={
                "tool_expectations_declared": True,
                "tool_expectations_valid": True,
                "argument_mismatch_tools": sorted(argument_mismatches),
            },
        )