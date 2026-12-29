import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .dataset_matcher import DatasetMatcher, is_quality_eligible
from ai_eval_platform.evaluation.metrics import Measurability, missing_semantics

from .capability_profile import GAPS_KEY, PROFILE_KEY, CapabilityProfileStrategy
from .domain import (
    AgentDescriptor,
    ChangeDescription,
    DatasetDescriptor,
    EvaluationPlan,
    EvaluationRequirement,
    PlanStatus,
    RiskEvidence,
    make_reason_ref,
)
from .requested_metrics import (
    checked_metrics,
    request_limitations,
    with_requested_metrics,
)
from .strategies import StrategyRegistry

# The planning layer pins a policy version into every plan, and the release
# service refuses to execute a plan pinned to a version other than the ruleset
# it is running (``ReleaseEvaluationService._pin_policy_version``). Deriving the
# default from the ruleset itself means a policy change cannot leave plans
# pinned to a version nobody executes.
from ai_eval_platform.schemas.agent_profile import StoredAgentProfile
from ai_eval_platform.policy.engine import DEFAULT_RULES as _DEFAULT_POLICY_RULES

DEFAULT_POLICY_VERSION = _DEFAULT_POLICY_RULES.policy_version

PRIORITY_ORDER: Mapping[str, int] = {
    "low": 0,
    "medium": 1,
    "high": 2,
    "critical": 3,
}

#: Evidence kinds that describe *observed risk* and may add requirements.
OBSERVED_RISK_KINDS: frozenset[str] = frozenset({"signal", "rca_finding"})


class PlanningError(ValueError):
    """Base class for planning failures."""


def _unmeasured_requirements(
    requirements: Sequence[EvaluationRequirement],
) -> list[dict[str, Any]]:
    """Requirements whose declared metrics do not amount to a measurement.

    Only the two states that are *not* a measurement are recorded: a
    requirement promising a metric nothing produces (``unmeasurable``) and one
    promising nothing at all (``uninstrumented``). A requirement that declares
    it needs no metric (``not_required``) is a decision and is not a gap.
    """
    findings: list[dict[str, Any]] = []

    for requirement in requirements:
        status = requirement.measurability
        if status is Measurability.MEASURED or status is Measurability.NOT_REQUIRED:
            continue
        findings.append(
            {
                "requirement_id": requirement.requirement_id,
                "requirement_type": requirement.requirement_type,
                "measurability": status.value,
                "required_metrics": list(requirement.required_metrics),
                "reason": requirement.measurability_reason,
                "required_for_release": requirement.required_for_release,
            }
        )

    return sorted(findings, key=lambda item: item["requirement_id"])


class PlanValidationError(PlanningError):
    """Raised when a plan is internally inconsistent."""


def validate_plan(plan: EvaluationPlan) -> None:
 
    requirement_ids = {item.requirement_id for item in plan.requirements}

    if len(requirement_ids) != len(plan.requirements):
        raise PlanValidationError("requirement_id values must be unique.")

    for match in plan.dataset_matches:
        if match.requirement_id not in requirement_ids:
            raise PlanValidationError(
                "dataset match references unknown requirement "
                f"{match.requirement_id!r}."
            )

    for gap in plan.coverage_gaps:
        if gap.requirement_id not in requirement_ids:
            raise PlanValidationError(
                "coverage gap references unknown requirement "
                f"{gap.requirement_id!r}."
            )

    matched = {match.requirement_id for match in plan.dataset_matches}
    gapped = {gap.requirement_id for gap in plan.coverage_gaps}
    overlap = matched.intersection(gapped)

    if overlap:
        raise PlanValidationError(
            "requirements cannot be both covered and uncovered: "
            + ", ".join(sorted(overlap))
        )

    # Registry coverage is an enforced dependency of a plan, not documentation.
    # A metric an evaluator *can* produce must have declared semantics — unit,
    # direction, bounds — otherwise it could be measured, persisted, and then
    # compared against a threshold nobody can justify. Declarations no evaluator
    # produces are deliberately NOT rejected here: the planner records them as
    # ``unmeasurable`` so they are flagged rather than silently dropped
    # (FR-003/SC-002), which is a different problem with a different owner.
    for requirement in plan.requirements:
        undefined = missing_semantics(requirement.required_metrics)

        if undefined:
            raise PlanValidationError(
                "requirement "
                f"{requirement.requirement_id!r} requires metric(s) with no "
                "registered semantics: "
                + ", ".join(undefined)
                + ". Declare them in evaluation.metric_semantics."
                "METRIC_SEMANTICS first."
            )


@dataclass(frozen=True)
class PlanRequest:
   

    agent: AgentDescriptor
    changes: ChangeDescription
    datasets: Sequence[DatasetDescriptor] = ()
    evidence: Sequence[RiskEvidence] = ()
    advisory_suggestions: Sequence[str] = ()
    # None means routing imposed no dataset restriction; an empty tuple means
    # routing imposed a restriction but no supplied version satisfied it.
    allowed_dataset_version_ids: Sequence[str] | None = None
    policy_version: str = DEFAULT_POLICY_VERSION
    profile: StoredAgentProfile | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "datasets", tuple(self.datasets))
        object.__setattr__(self, "evidence", tuple(self.evidence))
        object.__setattr__(
            self, "advisory_suggestions", tuple(self.advisory_suggestions)
        )
        if self.allowed_dataset_version_ids is not None:
            object.__setattr__(
                self,
                "allowed_dataset_version_ids",
                tuple(self.allowed_dataset_version_ids),
            )

        if self.agent.requested_metrics is not None:
            checked_metrics(self.agent.requested_metrics)

        if self.changes.agent_id != self.agent.agent_id:
            raise PlanningError(
                "Change description belongs to agent "
                f"{self.changes.agent_id!r}, not {self.agent.agent_id!r}."
            )

        if (
            self.changes.from_agent_version_id
            == self.changes.to_agent_version_id
        ):
            raise PlanningError(
                "Change description must compare two different versions of "
                "the same agent."
            )


def _priority_rank(priority: str) -> int:
    return PRIORITY_ORDER.get(priority, PRIORITY_ORDER["medium"])


def _max_priority(priorities: Iterable[str]) -> str:
    """Return the highest priority in ``priorities`` (ties broken by name)."""
    ordered = sorted(priorities, key=lambda item: (-_priority_rank(item), item))

    if not ordered:
        return "medium"

    return ordered[0]


def _requirement_id_for(agent_type: str, requirement_type: str) -> str:
   
    return f"{agent_type}.{requirement_type}"


def _merge_requirements(
    requirements: Sequence[EvaluationRequirement],
) -> tuple[EvaluationRequirement, ...]:
   
    groups: dict[str, list[EvaluationRequirement]] = {}

    for requirement in requirements:
        groups.setdefault(requirement.requirement_type, []).append(
            requirement
        )

    merged: list[EvaluationRequirement] = []

    for requirement_type in sorted(groups):
        members = sorted(
            groups[requirement_type],
            key=lambda item: (
                0 if item.reason_refs else 1,
                item.requirement_id,
            ),
        )
        chosen = members[0]

        reason_refs = tuple(
            sorted({ref for member in members for ref in member.reason_refs})
        )
        required_capabilities = frozenset().union(
            *(member.required_capabilities for member in members)
        )
        required_metrics = tuple(
            sorted(
                {
                    metric
                    for member in members
                    for metric in member.required_metrics
                }
            )
        )

        acceptance_criteria: dict[str, Any] = {}

        for member in members:
            for key, value in member.acceptance_criteria.items():
                acceptance_criteria.setdefault(key, value)

        policy_ref = next(
            (
                member.policy_ref
                for member in members
                if member.policy_ref is not None
            ),
            None,
        )

        merged.append(
            EvaluationRequirement(
                requirement_id=chosen.requirement_id,
                requirement_type=requirement_type,
                priority=_max_priority(
                    member.priority for member in members
                ),
                reason_refs=reason_refs,
                required_capabilities=required_capabilities,
                required_metrics=required_metrics,
                acceptance_criteria=acceptance_criteria,
                policy_ref=policy_ref,
            )
        )

    return tuple(merged)


def _ensure_unique_ids(
    requirements: Sequence[EvaluationRequirement],
) -> tuple[EvaluationRequirement, ...]:
    """Guarantee unique requirement ids, deterministically.

    Merging is done per requirement type, so a collision can only happen
    when two different types share an id. The first occurrence keeps the id
    and later ones are suffixed with their requirement type.
    """
    seen: set[str] = set()
    result: list[EvaluationRequirement] = []

    for requirement in requirements:
        requirement_id = requirement.requirement_id

        if requirement_id in seen:
            requirement_id = f"{requirement_id}.{requirement.requirement_type}"

        if requirement_id in seen:
            raise PlanValidationError(
                "requirement ids cannot be made unique: "
                f"{requirement.requirement_id!r}."
            )

        seen.add(requirement_id)

        if requirement_id == requirement.requirement_id:
            result.append(requirement)
        else:
            result.append(
                requirement.model_copy(
                    update={"requirement_id": requirement_id}
                )
            )

    return tuple(result)


def _evidence_requirements(
    agent: AgentDescriptor,
    evidence: Sequence[RiskEvidence],
) -> tuple[EvaluationRequirement, ...]:
    requirements: list[EvaluationRequirement] = []

    for item in sorted(evidence, key=lambda entry: entry.evidence_id):
        if item.kind not in OBSERVED_RISK_KINDS:
            continue

        if item.agent_id is not None and item.agent_id != agent.agent_id:
            continue

        capabilities = (
            frozenset({item.capability})
            if item.capability is not None
            else frozenset()
        )

        requirements.append(
            EvaluationRequirement(
                requirement_id=_requirement_id_for(
                    agent.agent_type, item.requirement_type
                ),
                requirement_type=item.requirement_type,
                priority=item.priority,
                reason_refs=(make_reason_ref(item.kind, item.evidence_id),),
                required_capabilities=capabilities,
                acceptance_criteria={"rationale": item.rationale},
            )
        )

    return tuple(requirements)


def _canonical_json(payload: Any) -> str:
    """Serialize a payload deterministically for hashing."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _plan_id(
    request: PlanRequest,
    strategy_name: str,
    strategy_version: str,
    requirements: Sequence[EvaluationRequirement],
    matches: Sequence[Any],
    gaps: Sequence[Any],
    profile_identity: Mapping[str, str] | None,
) -> str:
     
    
    payload = {
        "agent_id": request.agent.agent_id,
        "agent_type": request.agent.agent_type,
        "from_agent_version_id": request.changes.from_agent_version_id,
        "to_agent_version_id": request.changes.to_agent_version_id,
        "change_id": request.changes.change_id,
        "change_completeness": request.changes.completeness,
        "strategy_name": strategy_name,
        "strategy_version": strategy_version,
        "policy_version": request.policy_version,
        "requirements": [
            {
                "requirement_id": item.requirement_id,
                "requirement_type": item.requirement_type,
                "priority": item.priority,
                "reason_refs": list(item.reason_refs),
                "required_capabilities": sorted(item.required_capabilities),
                "required_metrics": list(item.required_metrics),
                "acceptance_criteria": item.acceptance_criteria,
                "policy_ref": item.policy_ref,
            }
            for item in requirements
        ],
        "dataset_matches": [
            {
                "requirement_id": item.requirement_id,
                "dataset_version_id": item.dataset_version_id,
                "coverage_score": item.coverage_score,
                "quality_status": item.quality_status,
                "matched_capabilities": sorted(item.matched_capabilities),
            }
            for item in matches
        ],
        "coverage_gaps": [
            {
                "requirement_id": item.requirement_id,
                "requirement_type": item.requirement_type,
                "reason": item.reason,
                "considered_dataset_version_ids": list(
                    item.considered_dataset_version_ids
                ),
            }
            for item in gaps
        ],
    }

    if profile_identity is not None:
        payload[PROFILE_KEY] = dict(profile_identity)

    digest = hashlib.sha256(
        _canonical_json(payload).encode("utf-8")
    ).hexdigest()

    return f"plan_{digest[:32]}"


class EvaluationPlanner:
    

    def __init__(
        self,
        registry: StrategyRegistry,
        matcher: DatasetMatcher | None = None,
    ) -> None:
        self._registry = registry
        self._matcher = matcher if matcher is not None else DatasetMatcher()

    @property
    def registry(self) -> StrategyRegistry:
        return self._registry

    def plan(self, request: PlanRequest) -> EvaluationPlan:
      
        strategy = self._strategy_for(request)

        requirements = with_requested_metrics(
            self._collect_requirements(request, strategy),
            request.agent.requested_metrics,
            agent_type=request.agent.agent_type,
            strategy_name=strategy.name,
        )
        requirements = _merge_requirements(requirements)
        requirements = _ensure_unique_ids(requirements)

        matches, gaps = self._matcher.match(
            requirements,
            request.datasets,
            agent_type=request.agent.agent_type,
            allowed_dataset_version_ids=request.allowed_dataset_version_ids,
        )

        plan = self._build_plan(
            request=request,
            strategy_name=strategy.name,
            strategy_version=strategy.version,
            requirements=requirements,
            matches=matches,
            gaps=gaps,
            profile_strategy=(
                strategy if isinstance(strategy, CapabilityProfileStrategy) else None
            ),
        )

        validate_plan(plan)

        return plan

    def _strategy_for(self, request: PlanRequest) -> Any:
        if request.profile is not None and not self._registry.supports(
            request.agent.agent_type
        ):
            return CapabilityProfileStrategy(request.profile)
        return self._registry.get(request.agent.agent_type)

    def _collect_requirements(
        self,
        request: PlanRequest,
        strategy: Any,
    ) -> tuple[EvaluationRequirement, ...]:
        """Gather every requirement that applies, in a deterministic order."""
        change_requirements = tuple(
            strategy.requirements_for_changes(
                request.agent, request.changes
            )
        )
        baseline_requirements = tuple(
            strategy.baseline_requirements(request.agent)
        )
        evidence_requirements = _evidence_requirements(
            request.agent, request.evidence
        )

        return (
            baseline_requirements
            + change_requirements
            + evidence_requirements
        )

    def _build_plan(
        self,
        *,
        request: PlanRequest,
        strategy_name: str,
        strategy_version: str,
        requirements: Sequence[EvaluationRequirement],
        matches: Sequence[Any],
        gaps: Sequence[Any],
        profile_strategy: CapabilityProfileStrategy | None = None,
    ) -> EvaluationPlan:
        """Assemble the plan and its explanations."""
        selected_dataset_version_ids = tuple(
            sorted({match.dataset_version_id for match in matches})
        )

        limitations = [
            *request.changes.limitations,
            *request_limitations(request.agent.requested_metrics),
        ]

        capability_gaps = (
            [] if profile_strategy is None else profile_strategy.capability_gaps()
        )
        limitations.extend(gap["message"] for gap in capability_gaps)

        for gap in gaps:
            limitations.append(
                f"Coverage gap: {gap.requirement_type} "
                f"({gap.requirement_id}) is not covered by any eligible "
                "dataset version."
            )

        for suggestion in request.advisory_suggestions:
            limitations.append(
                "Advisory suggestion recorded for review only, not applied "
                f"as a requirement: {suggestion}"
            )

        # A requirement nothing can measure must not read as "evaluated": it
        # contributes no declared metric, so the completion barrier has nothing
        # to enforce for it and would otherwise pass it silently.
        unmeasured = _unmeasured_requirements(requirements)
        for finding in unmeasured:
            limitations.append(
                "Requirement without a measurement: "
                f"{finding['requirement_id']} "
                f"({finding['measurability']}) — {finding['reason']}"
            )

        rationale = self._selection_rationale(
            requirements=requirements,
            matches=matches,
            gaps=gaps,
            strategy_name=strategy_name,
            strategy_version=strategy_version,
            policy_version=request.policy_version,
        )

        metadata: dict[str, Any] = {
            "allowed_dataset_version_ids": list(
                request.allowed_dataset_version_ids or ()
            ),
            "dataset_selection_restricted": (
                request.allowed_dataset_version_ids is not None
            ),
            "change_id": request.changes.change_id,
            "change_completeness": request.changes.completeness,
            "change_count": len(request.changes.changes),
            "requirement_count": len(requirements),
            "covered_requirement_count": len(matches),
            "coverage_gap_count": len(gaps),
            "evidence_count": len(request.evidence),
            "advisory_suggestion_count": len(request.advisory_suggestions),
            # Must use the same predicate as the matcher, or the count would
            # disagree with the filter it claims to report (an unknown-quality
            # dataset used to be counted as eligible here and matched there).
            "ineligible_dataset_count": sum(
                1
                for dataset in request.datasets
                if not dataset.is_active
                or not is_quality_eligible(dataset.quality_status)
            ),
            # Machine-readable form of the same findings, so a consumer can act
            # on them without parsing prose limitations.
            "unmeasured_requirement_count": len(unmeasured),
            "unmeasured_requirements": unmeasured,
            "measurable_requirement_count": sum(
                1
                for requirement in requirements
                if requirement.measurability is Measurability.MEASURED
            ),
        }

        if profile_strategy is not None:
            metadata[GAPS_KEY] = capability_gaps
            metadata[PROFILE_KEY] = profile_strategy.identity

        return EvaluationPlan(
            plan_id=_plan_id(
                request,
                strategy_name,
                strategy_version,
                requirements,
                matches,
                gaps,
                None if profile_strategy is None else profile_strategy.identity,
            ),
            agent_id=request.agent.agent_id,
            agent_type=request.agent.agent_type,
            from_agent_version_id=request.changes.from_agent_version_id,
            to_agent_version_id=request.changes.to_agent_version_id,
            requirements=tuple(requirements),
            dataset_matches=tuple(matches),
            coverage_gaps=tuple(gaps),
            selected_dataset_version_ids=selected_dataset_version_ids,
            selection_rationale=rationale,
            strategy_name=strategy_name,
            strategy_version=strategy_version,
            policy_version=request.policy_version,
            change_completeness=request.changes.completeness,
            status=self._status(request, gaps),
            limitations=tuple(limitations),
            metadata=metadata,
        )

    @staticmethod
    def _status(
        request: PlanRequest,
        gaps: Sequence[Any],
    ) -> PlanStatus:
        
        if gaps:
            return "blocked"

        if request.changes.completeness != "complete":
            return "draft"

        return "ready"

    @staticmethod
    def _selection_rationale(
        *,
        requirements: Sequence[EvaluationRequirement],
        matches: Sequence[Any],
        gaps: Sequence[Any],
        strategy_name: str,
        strategy_version: str,
        policy_version: str,
    ) -> tuple[str, ...]:
        
        reasons_by_requirement: dict[str, list[str]] = {}

        for requirement in requirements:
            reasons_by_requirement[requirement.requirement_id] = [
                f"{requirement.requirement_type} "
                f"[{requirement.priority}] -> "
                + ", ".join(requirement.reason_refs)
            ]

        match_by_requirement = {
            match.requirement_id: match for match in matches
        }
        gap_by_requirement = {gap.requirement_id: gap for gap in gaps}

        lines: list[str] = [
            f"Strategy '{strategy_name}' version '{strategy_version}' "
            f"with policy version '{policy_version}' produced "
            f"{len(requirements)} requirement(s)."
        ]

        for requirement in requirements:
            lines.extend(reasons_by_requirement.get(requirement.requirement_id, []))

            match = match_by_requirement.get(requirement.requirement_id)

            if match is not None:
                lines.append(
                    f"  {requirement.requirement_id}: covered by dataset "
                    f"version '{match.dataset_version_id}' "
                    f"(coverage score {match.coverage_score:.2f}, quality "
                    f"'{match.quality_status}')."
                )
                continue

            gap = gap_by_requirement.get(requirement.requirement_id)

            if gap is not None:
                considered = (
                    ", ".join(gap.considered_dataset_version_ids)
                    if gap.considered_dataset_version_ids
                    else "no eligible dataset versions"
                )
                lines.append(
                    f"  {requirement.requirement_id}: coverage gap — "
                    f"{gap.reason} Considered: {considered}."
                )

        return tuple(lines)


def explain_plan(plan: EvaluationPlan) -> str:
    """Render a plan as a human-readable explanation.

    The explanation is derived entirely from the plan, so it never adds
    information the plan does not contain.
    """
    lines: list[str] = [
        f"Plan {plan.plan_id}",
        f"  Agent: {plan.agent_id} (type '{plan.agent_type}')",
        f"  Versions: {plan.from_agent_version_id} -> "
        f"{plan.to_agent_version_id}",
        f"  Strategy: {plan.strategy_name} v{plan.strategy_version}",
        f"  Policy version: {plan.policy_version}",
        f"  Change completeness: {plan.change_completeness}",
        f"  Status: {plan.status}",
        "",
        "Requirements:",
    ]

    for requirement in plan.requirements:
        lines.append(
            f"  - {requirement.requirement_id} "
            f"({requirement.requirement_type}, priority "
            f"{requirement.priority})"
        )
        lines.append(
            "      reasons: " + ", ".join(requirement.reason_refs)
        )

        if requirement.required_capabilities:
            lines.append(
                "      required capabilities: "
                + ", ".join(sorted(requirement.required_capabilities))
            )

        if requirement.required_metrics:
            lines.append(
                "      required metrics: "
                + ", ".join(requirement.required_metrics)
            )

    lines.append("")
    lines.append("Dataset matches:")

    if not plan.dataset_matches:
        lines.append("  (none)")

    for match in plan.dataset_matches:
        lines.append(
            f"  - {match.requirement_id} -> "
            f"{match.dataset_version_id} "
            f"(coverage {match.coverage_score:.2f}, quality "
            f"'{match.quality_status}')"
        )
        lines.append(f"      {match.rationale}")

    lines.append("")
    lines.append("Coverage gaps:")

    if not plan.coverage_gaps:
        lines.append("  (none)")

    for gap in plan.coverage_gaps:
        lines.append(
            f"  - {gap.requirement_id} ({gap.requirement_type}): "
            f"{gap.reason}"
        )

    if plan.selected_dataset_version_ids:
        lines.append("")
        lines.append(
            "Selected dataset versions: "
            + ", ".join(plan.selected_dataset_version_ids)
        )

    if plan.limitations:
        lines.append("")
        lines.append("Limitations:")

        for limitation in plan.limitations:
            lines.append(f"  - {limitation}")

    return "\n".join(lines)
