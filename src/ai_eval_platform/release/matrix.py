"""Expected Evaluation Matrix and the component completion barrier.

The matrix is the *declaration of expectations* for one execution: which
components must run, for which candidate/baseline version and dataset, and
which metrics the plan expects them to produce. It is built and persisted
**before** the executor is invoked, so a component that never ran cannot be
retro-fitted into the expectation set.

The completion barrier then refuses to let a decision be evaluated until every
required component has produced a usable, evidence-verified result that is
associated with the same execution, version, dataset and policy version.

Only components that actually exist in this platform's dependency graph are
required by default (one evaluation component per version × selected dataset).
Post-deployment checks are deliberately *not* part of this barrier: they run
after a deployment, not before a deployment decision. CI/CD, analysis and RCA
components can be declared by the caller and must be recorded through
``ReleaseEvaluationService.record_component_result``.

Metric names are *enforced*, not merely recorded: a required component must
produce every name in ``ExpectedComponent.required_metric_names``, and that
name must have been really measured, not merely attempted. A metric whose
persisted result rows all carry a non-``success`` status (the evaluator was
unavailable, or raised) is reported as ``unmeasured``, so a plan cannot be
satisfied by rows that exist but measured nothing.

What the barrier deliberately does *not* do is judge the *value* of a metric:
whether a score crossed a threshold is the policy engine's decision, taken
later, from the same evidence. The barrier only guarantees that the evidence
the policy engine will read actually exists.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ai_eval_platform.evaluation.metric_semantics import semantics_for
from ai_eval_platform.planning.domain import EvaluationPlan

from .domain import ReleaseEvaluationError


class MatrixValidationError(ReleaseEvaluationError):
    """Raised when an expected-evaluation matrix cannot be built or verified."""


class CompletionBarrierError(ReleaseEvaluationError):
    """Raised when a decision is attempted before every required component.

    ``unmet_requirements`` is machine-readable so a caller (or a test) can
    assert the *reason* the decision was refused rather than the message text.
    """

    def __init__(
        self,
        unmet_requirements: Sequence[str],
        *,
        execution_id: str | None = None,
    ) -> None:
        self.unmet_requirements = tuple(unmet_requirements)
        self.execution_id = execution_id
        scope = f" for execution '{execution_id}'" if execution_id else ""
        super().__init__(
            "The completion barrier is not satisfied"
            f"{scope}: " + ", ".join(self.unmet_requirements)
        )


@dataclass(frozen=True)
class CompletionBarrierReport:
    """Why an execution may or may not support a decision.

    A read-only view of the same derivation :func:`evaluate_completion_barrier`
    performs, carrying the machine-readable reasons instead of only the text of
    an exception. An operator can ask for it at any time from persisted state,
    so a refusal survives a restart and is not left behind in a log line.

    ``unmet_requirements`` is empty exactly when the barrier is met; the two
    facts are derived from one tuple so they cannot disagree.
    """

    execution_id: str
    unmet_requirements: tuple[str, ...] = ()

    @property
    def satisfied(self) -> bool:
        return not self.unmet_requirements

    def raise_if_unmet(self) -> "CompletionBarrierReport":
        """Convenience for callers that want the enforcement behaviour."""
        if self.unmet_requirements:
            raise CompletionBarrierError(
                self.unmet_requirements, execution_id=self.execution_id
            )
        return self


class ComponentKind(StrEnum):
    """What kind of expected work a component declares.

    ``DETECTOR``, ``RELATIONSHIP_ANALYSIS``, ``STATISTICAL_ANALYSIS``,
    ``MEMORY_GATE`` and ``RCA`` are signal-driven stages; ``CI_CD`` is an
    externally produced result. ``EVALUATION`` remains the only kind whose
    state is derived from persisted evaluation runs rather than recorded by a
    stage.
    """

    EVALUATION = "evaluation"
    ANALYSIS = "analysis"
    DETECTOR = "detector"
    RELATIONSHIP_ANALYSIS = "relationship_analysis"
    STATISTICAL_ANALYSIS = "statistical_analysis"
    MEMORY_GATE = "memory_gate"
    RCA = "rca"
    CI_CD = "ci_cd"


class ComponentStatus(StrEnum):
    """Terminal states are not interchangeable.

    ``SUCCEEDED_NO_FINDINGS`` is a *success*: the component ran and legitimately
    produced no output (an empty detector result, an analysis over zero
    relationships). ``SKIPPED``/``BLOCKED``/``FAILED``/``MISSING`` are not, and
    the barrier never treats them as satisfaction.
    """

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    SUCCEEDED_NO_FINDINGS = "succeeded_no_findings"
    FAILED = "failed"
    SKIPPED = "skipped"
    BLOCKED = "blocked"
    MISSING = "missing"


TERMINAL_STATUSES: frozenset[ComponentStatus] = frozenset(
    {
        ComponentStatus.SUCCEEDED,
        ComponentStatus.SUCCEEDED_NO_FINDINGS,
        ComponentStatus.FAILED,
        ComponentStatus.SKIPPED,
        ComponentStatus.BLOCKED,
        ComponentStatus.MISSING,
    }
)

#: Statuses that satisfy a required component. Anything else blocks the run.
SUCCESS_STATUSES: frozenset[ComponentStatus] = frozenset(
    {
        ComponentStatus.SUCCEEDED,
        ComponentStatus.SUCCEEDED_NO_FINDINGS,
    }
)


_CONFIG = ConfigDict(frozen=True, extra="forbid")


class ExpectedComponent(BaseModel):
    """One component that must produce a result before a decision."""

    model_config = _CONFIG

    component_id: str = Field(min_length=1)
    kind: ComponentKind
    required: bool = True
    agent_version_id: str | None = Field(default=None, min_length=1)
    dataset_version_id: str | None = Field(default=None, min_length=1)
    required_metric_names: tuple[str, ...] = ()
    description: str = Field(min_length=1)
    # Stable identity of the executing instance (e.g. the detector name). The
    # component_id is the matrix key; this records *what* satisfied it so a
    # rerun with a different implementation instance is visible.
    component_instance_key: str | None = Field(default=None, min_length=1)
    # Component ids that must reach a success state before this one may start.
    # Declared before execution so the dependency graph is auditable.
    dependency_keys: tuple[str, ...] = ()
    # Digest of the inputs this component consumed (plan/execution/scope),
    # so a replay with different inputs is distinguishable from a retry.
    input_fingerprint: str | None = Field(default=None, min_length=1)

    @field_validator("dependency_keys")
    @classmethod
    def dependencies_must_be_unique(
        cls, value: tuple[str, ...]
    ) -> tuple[str, ...]:
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(
                    "dependency_keys must contain non-empty strings."
                )
        if len(set(value)) != len(value):
            raise ValueError("dependency_keys must be unique.")
        return value

    @field_validator("required_metric_names")
    @classmethod
    def metrics_must_be_unique(
        cls, value: tuple[str, ...]
    ) -> tuple[str, ...]:
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(
                    "required_metric_names must contain non-empty strings."
                )
        if len(set(value)) != len(value):
            raise ValueError("required_metric_names must be unique.")
        return value


def matrix_content_hash(
    *,
    plan_id: str,
    execution_id: str,
    candidate_version_id: str,
    baseline_version_id: str | None,
    policy_version: str,
    policy_content_hash: str | None,
    components: Sequence[ExpectedComponent],
) -> str:
    """SHA-256 over the matrix content (scope, expectations, policy pin)."""
    payload = {
        "plan_id": plan_id,
        "execution_id": execution_id,
        "candidate_version_id": candidate_version_id,
        "baseline_version_id": baseline_version_id,
        "policy_version": policy_version,
        "policy_content_hash": policy_content_hash,
        "components": [
            component.model_dump(mode="json")
            for component in sorted(
                components, key=lambda item: item.component_id
            )
        ],
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _validate_dependency_graph(
    components: Sequence[ExpectedComponent],
) -> None:
    """Every dependency must exist, and the graph must be acyclic.

    Declaring a dependency on a component that was never expected would let a
    stage order itself behind work that can never run; a cycle would deadlock
    the orchestrator before the barrier is ever reached. Both are rejected at
    matrix construction, i.e. before anything executes.
    """
    declared = {component.component_id for component in components}

    for component in components:
        for dependency in component.dependency_keys:
            if dependency == component.component_id:
                raise MatrixValidationError(
                    f"Component '{component.component_id}' cannot depend on "
                    "itself."
                )
            if dependency not in declared:
                raise MatrixValidationError(
                    f"Component '{component.component_id}' declares unknown "
                    f"dependency '{dependency}'."
                )

    by_id = {component.component_id: component for component in components}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(component_id: str, trail: tuple[str, ...]) -> None:
        if component_id in visited:
            return
        if component_id in visiting:
            cycle = " -> ".join((*trail, component_id))
            raise MatrixValidationError(
                f"Component dependencies contain a cycle: {cycle}"
            )

        visiting.add(component_id)
        for dependency in by_id[component_id].dependency_keys:
            visit(dependency, (*trail, component_id))
        visiting.discard(component_id)
        visited.add(component_id)

    for component in components:
        visit(component.component_id, ())


class ExpectedEvaluationMatrix(BaseModel):
    """The immutable expectation set for one plan execution."""

    model_config = _CONFIG

    matrix_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    execution_id: str = Field(min_length=1)
    candidate_version_id: str = Field(min_length=1)
    baseline_version_id: str | None = None
    policy_version: str = Field(min_length=1)
    # SHA-256 of the ruleset that was pinned before execution started.
    policy_content_hash: str | None = None
    components: tuple[ExpectedComponent, ...] = ()
    created_at: datetime
    content_hash: str = Field(min_length=1)

    @classmethod
    def create(
        cls,
        *,
        plan_id: str,
        execution_id: str,
        candidate_version_id: str,
        baseline_version_id: str | None,
        policy_version: str,
        policy_content_hash: str | None,
        components: Sequence[ExpectedComponent],
        created_at: datetime,
    ) -> "ExpectedEvaluationMatrix":
        ordered = tuple(
            sorted(components, key=lambda item: item.component_id)
        )
        identifiers = [component.component_id for component in ordered]
        if len(set(identifiers)) != len(identifiers):
            raise MatrixValidationError(
                "component_id values must be unique within a matrix."
            )

        _validate_dependency_graph(ordered)

        digest = matrix_content_hash(
            plan_id=plan_id,
            execution_id=execution_id,
            candidate_version_id=candidate_version_id,
            baseline_version_id=baseline_version_id,
            policy_version=policy_version,
            policy_content_hash=policy_content_hash,
            components=ordered,
        )

        return cls(
            matrix_id=f"matrix-{digest[:32]}",
            plan_id=plan_id,
            execution_id=execution_id,
            candidate_version_id=candidate_version_id,
            baseline_version_id=baseline_version_id,
            policy_version=policy_version,
            policy_content_hash=policy_content_hash,
            components=ordered,
            created_at=created_at,
            content_hash=digest,
        )

    @property
    def required_components(self) -> tuple[ExpectedComponent, ...]:
        return tuple(
            component for component in self.components if component.required
        )

    def verify(self) -> None:
        expected = matrix_content_hash(
            plan_id=self.plan_id,
            execution_id=self.execution_id,
            candidate_version_id=self.candidate_version_id,
            baseline_version_id=self.baseline_version_id,
            policy_version=self.policy_version,
            policy_content_hash=self.policy_content_hash,
            components=self.components,
        )
        if self.content_hash != expected:
            raise MatrixValidationError(
                f"Matrix '{self.matrix_id}' content hash mismatch; the "
                "expectation set may have been altered."
            )


def build_expected_matrix(
    plan: EvaluationPlan,
    *,
    execution_id: str,
    created_at: datetime,
    extra_components: Iterable[ExpectedComponent] = (),
    policy_content_hash: str,
) -> ExpectedEvaluationMatrix:
    """Declare the components this plan must execute before a decision.

    One evaluation component per (version, selected dataset version). The
    baseline is included because the deterministic policy compares against it;
    omitting it would silently skip the regression rule. Additional components
    (CI/CD, analysis, RCA) are caller-declared and only required if the caller
    marks them ``required=True``.
    """
    versions: list[str] = []
    for version_id in (
        plan.from_agent_version_id,
        plan.to_agent_version_id,
    ):
        if version_id not in versions:
            versions.append(version_id)

    dataset_version_ids = sorted(plan.selected_dataset_version_ids)

    matched_requirements: dict[str, set[str]] = {}
    for match in plan.dataset_matches:
        matched_requirements.setdefault(
            match.dataset_version_id, set()
        ).add(match.requirement_id)

    required_metrics_by_dataset: dict[str, set[str]] = {}
    for requirement in plan.requirements:
        if not requirement.required_for_release:
            continue
        for dataset_version_id, requirement_ids in (
            matched_requirements.items()
        ):
            if requirement.requirement_id in requirement_ids:
                required_metrics_by_dataset.setdefault(
                    dataset_version_id, set()
                ).update(requirement.required_metrics)

    components: list[ExpectedComponent] = []
    for version_id in versions:
        for dataset_version_id in dataset_version_ids:
            components.append(
                ExpectedComponent(
                    component_id=(
                        f"evaluation:{version_id}:{dataset_version_id}"
                    ),
                    kind=ComponentKind.EVALUATION,
                    required=True,
                    agent_version_id=version_id,
                    dataset_version_id=dataset_version_id,
                    required_metric_names=tuple(
                        sorted(
                            required_metrics_by_dataset.get(
                                dataset_version_id, set()
                            )
                        )
                    ),
                    description=(
                        f"Completed evaluation of version '{version_id}' "
                        f"against dataset version '{dataset_version_id}'."
                    ),
                )
            )

    extras = list(extra_components)
    declared_ids = {component.component_id for component in components}
    for component in extras:
        if component.component_id in declared_ids:
            raise MatrixValidationError(
                "additional component id "
                f"'{component.component_id}' collides with a derived "
                "evaluation component."
            )
        declared_ids.add(component.component_id)
    components.extend(extras)

    return ExpectedEvaluationMatrix.create(
        plan_id=plan.plan_id,
        execution_id=execution_id,
        candidate_version_id=plan.to_agent_version_id,
        baseline_version_id=plan.from_agent_version_id,
        policy_version=plan.policy_version,
        policy_content_hash=policy_content_hash,
        components=components,
        created_at=created_at,
    )


@dataclass(frozen=True)
class ComponentEvidence:
    """What the persisted state says about one expected component."""

    component_id: str
    status: ComponentStatus
    result_ref: str | None = None
    agent_version_id: str | None = None
    dataset_version_id: str | None = None
    metric_names: frozenset[str] = field(default_factory=frozenset)
    #: Metrics that have result rows but whose rows never carry a ``success``
    #: status. They were attempted and did not measure anything, which is not
    #: the same as being absent and is not the same as passing.
    unmeasured_metric_names: frozenset[str] = field(default_factory=frozenset)
    completed: bool = False
    run_in_execution: bool = True
    evidence_hash: str | None = None
    recorded_evidence_hash: str | None = None
    # Signals a stage declared as its output. The service verifies they exist
    # and belong to this agent; the barrier only sees the declared ids.
    signal_ids: frozenset[str] = field(default_factory=frozenset)
    evidence_references: tuple[str, ...] = ()


def evaluate_completion_barrier(
    matrix: ExpectedEvaluationMatrix,
    evidence: Mapping[str, ComponentEvidence],
    *,
    policy_version: str,
    policy_content_hash: str | None,
) -> tuple[str, ...]:
    """Return unmet requirements; an empty tuple means the barrier is met.

    Nothing is inferred from the presence of a row: for evaluation components
    the caller supplies facts re-derived from persisted runs and results, so a
    status recorded by the executor cannot stand in for a real result.
    """
    unmet: list[str] = []

    # A matrix with no required component proves nothing; fail closed.
    if not matrix.required_components:
        unmet.append("matrix.required_components")

    if policy_version != matrix.policy_version:
        unmet.append("matrix.policy_version")

    # The ruleset pinned before execution must still be the ruleset deciding
    # now, and it must be the one persisted in the matrix.
    if not matrix.policy_content_hash:
        unmet.append("matrix.policy_content_hash")
    elif policy_content_hash is None:
        unmet.append("matrix.policy_content_hash")
    elif matrix.policy_content_hash != policy_content_hash:
        unmet.append("matrix.policy_content_hash")

    by_id = {component.component_id: component for component in matrix.components}

    for component in matrix.required_components:
        component_id = component.component_id

        # A *required* dependency that did not succeed means the work this
        # component claims to have consumed cannot have happened. An optional
        # dependency that failed is recorded but does not block.
        for dependency in component.dependency_keys:
            declared = by_id.get(dependency)
            if declared is not None and not declared.required:
                continue
            consumed = evidence.get(dependency)
            if consumed is None or consumed.status not in SUCCESS_STATUSES:
                unmet.append(f"{component_id}.dependency:{dependency}")

        observed = evidence.get(component_id)

        if observed is None:
            unmet.append(f"{component_id}.completed")
            continue

        if observed.status not in SUCCESS_STATUSES:
            unmet.append(f"{component_id}.succeeded")
            continue

        if not observed.completed:
            unmet.append(f"{component_id}.completed")

        if not observed.result_ref:
            unmet.append(f"{component_id}.result")

        if component.kind is ComponentKind.EVALUATION:
            if not observed.run_in_execution:
                unmet.append(f"{component_id}.run")
            if (
                component.agent_version_id is not None
                and observed.agent_version_id != component.agent_version_id
            ):
                unmet.append(f"{component_id}.version")
            if (
                component.dataset_version_id is not None
                and observed.dataset_version_id
                != component.dataset_version_id
            ):
                unmet.append(f"{component_id}.dataset")
            if not observed.metric_names:
                unmet.append(f"{component_id}.results")
            else:
                unmet.extend(
                    _unmet_declared_metrics(component, observed)
                )
            if (
                observed.evidence_hash is None
                or observed.evidence_hash != observed.recorded_evidence_hash
            ):
                unmet.append(f"{component_id}.evidence")
            continue

        # A stage that declares required metrics is held to them too. For a
        # recorded component the barrier can only check that the names were
        # reported; whether the stage really measured them is the stage's own
        # evidence, not something this layer can re-derive.
        if component.required_metric_names:
            unmet.extend(_unmet_declared_metrics(component, observed))

        # Non-evaluation components are recorded by their stage, so the only
        # thing that can be verified here is that the recorded evidence exists
        # and is non-empty for the declared output. An empty output is valid,
        # but it must still be *recorded* as an empty output.
        if not observed.recorded_evidence_hash:
            unmet.append(f"{component_id}.evidence")

    return tuple(unmet)


def _unmet_declared_metrics(
    component: ExpectedComponent,
    observed: ComponentEvidence,
) -> list[str]:
    """Reasons a component did not satisfy its own metric declaration.

    Two distinct failures, reported distinctly:

    * ``.metric:<name>``    — the declared metric was never produced at all;
    * ``.unmeasured:<name>`` — rows exist, but none of them measured it.

    The distinction matters for diagnosis: the first is usually a missing
    evaluator, the second an evaluator that could not run on this data.
    """
    declared = frozenset(component.required_metric_names)
    component_id = component.component_id

    # A metric the registry cannot interpret is never a measurement, even when
    # rows exist for it: a number whose unit and direction nobody declared has
    # established nothing the barrier can stand behind, so it is reported as
    # ``unmeasured`` rather than credited. Today this set is always empty — the
    # executor refuses to configure such an evaluator — but the barrier is the
    # last line before a decision and must not depend on that.
    undefined = {
        metric
        for metric in declared & observed.metric_names
        if semantics_for(metric) is None
    }

    reasons = [
        f"{component_id}.metric:{metric}"
        for metric in sorted(declared - observed.metric_names)
    ]
    reasons.extend(
        f"{component_id}.unmeasured:{metric}"
        for metric in sorted(
            (declared & observed.unmeasured_metric_names) | undefined
        )
    )

    return reasons


__all__ = [
    "ComponentEvidence",
    "ComponentKind",
    "CompletionBarrierReport",
    "ComponentStatus",
    "CompletionBarrierError",
    "ExpectedComponent",
    "ExpectedEvaluationMatrix",
    "MatrixValidationError",
    "SUCCESS_STATUSES",
    "TERMINAL_STATUSES",
    "build_expected_matrix",
    "evaluate_completion_barrier",
    "matrix_content_hash",
]
