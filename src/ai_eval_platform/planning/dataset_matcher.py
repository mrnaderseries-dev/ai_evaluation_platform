
from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Mapping

from .domain import (
    CoverageGap,
    DatasetDescriptor,
    DatasetMatch,
    EvaluationRequirement,
)

#: The only quality statuses a dataset may carry to be eligible at all.
#:
#: This is an **allowlist**, deliberately. The previous rule was a denylist of
#: five bad statuses, which made every unlisted value -- including ``unknown``,
#: ``draft`` and ``pending`` -- eligible, so a dataset whose quality nobody had
#: established could satisfy a release-critical requirement. ``spec.md`` FR-005
#: and SC-005 require the opposite, and so does the general principle that
#: silence is not evidence.
#:
#: ``validated`` is the vocabulary this repository already uses for a dataset
#: that passed validation; ``passed`` and ``approved`` are the equivalents used
#: by the quality assessments. Anything else must be assessed first.
ELIGIBLE_QUALITY_STATUSES: frozenset[str] = frozenset(
    {"validated", "passed", "approved"}
)

#: Statuses recognised as ineligible by name.
#:
#: Retained because callers and documentation refer to it, but it is **not** the
#: eligibility rule: the rule is :data:`ELIGIBLE_QUALITY_STATUSES`, and this set
#: is only a non-exhaustive subset of what that allowlist rejects. Use
#: :func:`is_quality_eligible` rather than testing membership here.
INELIGIBLE_QUALITY_STATUSES: frozenset[str] = frozenset(
    {"invalid", "failed", "rejected", "expired", "deprecated"}
)

def is_quality_eligible(quality_status: str) -> bool:
    """Whether ``quality_status`` permits a dataset to be matched at all.

    Unknown values are ineligible: a status nobody has established, or one this
    module has never heard of, must fail closed rather than be ranked.
    """
    if not isinstance(quality_status, str):
        return False

    return quality_status.strip().lower() in ELIGIBLE_QUALITY_STATUSES


#: Ranking among statuses that already passed the allowlist.
#:
#: ``draft``/``pending``/``unknown`` remain listed so a future policy that
#: admits them still has a rank to sort by; they are unreachable today because
#: :func:`is_quality_eligible` rejects them first.
QUALITY_RANK: Mapping[str, int] = {
    "validated": 0,
    "passed": 1,
    "approved": 2,
    "draft": 3,
    "pending": 4,
    "unknown": 5,
}

FACTOR_WEIGHTS: Mapping[str, float] = {
    "coverage": 0.5,
    "quality": 0.3,
    "cost": 0.1,
    "recency": 0.1,
}


class DatasetMatcher:
    """Matches requirements to dataset versions by declared coverage."""

    def __init__(
        self,
        *,
        coverage_weight: float = 0.5,
        quality_weight: float = 0.3,
        cost_weight: float = 0.1,
        recency_weight: float = 0.1,
    ) -> None:
        self._weights: Mapping[str, float] = {
            "coverage": coverage_weight,
            "quality": quality_weight,
            "cost": cost_weight,
            "recency": recency_weight,
        }

    def match(
        self,
        requirements: Sequence[EvaluationRequirement],
        datasets: Iterable[DatasetDescriptor],
        *,
        agent_type: str | None = None,
        allowed_dataset_version_ids: Sequence[str] | None = None,
    ) -> tuple[tuple[DatasetMatch, ...], tuple[CoverageGap, ...]]:
     
        allowed = (
            tuple(allowed_dataset_version_ids)
            if allowed_dataset_version_ids is not None
            else None
        )
        candidates = self._eligible(datasets, agent_type, allowed)
        matches: list[DatasetMatch] = []
        gaps: list[CoverageGap] = []

        for requirement in sorted(
            requirements, key=lambda item: item.requirement_id
        ):
            scored = [
                (self._score(dataset, requirement), dataset)
                for dataset in candidates
                if self._covers(dataset, requirement)
            ]

            if not scored:
                gaps.append(
                    CoverageGap(
                        requirement_id=requirement.requirement_id,
                        requirement_type=requirement.requirement_type,
                        reason=self._gap_reason(requirement),
                        considered_dataset_version_ids=tuple(
                            sorted(
                                dataset.dataset_version_id
                                for dataset in candidates
                            )
                        ),
                    )
                )
                continue

            scored.sort(key=lambda pair: self._sort_key(pair[0], pair[1]))
            best_score, best = scored[0]

            matches.append(
                DatasetMatch(
                    requirement_id=requirement.requirement_id,
                    dataset_version_id=best.dataset_version_id,
                    rationale=self._rationale(best, requirement, best_score),
                    coverage_score=round(best_score["coverage"], 6),
                    quality_status=best.quality_status,
                    matched_capabilities=frozenset(
                        capability
                        for capability in requirement.required_capabilities
                        if capability in best.capabilities_covered
                    ),
                )
            )

        return (
            tuple(sorted(matches, key=lambda item: item.requirement_id)),
            tuple(sorted(gaps, key=lambda item: item.requirement_id)),
        )

    def _eligible(
        self,
        datasets: Iterable[DatasetDescriptor],
        agent_type: str | None,
        allowed_dataset_version_ids: Sequence[str] | None = None,
    ) -> list[DatasetDescriptor]:
        """Filter out datasets that may never be selected."""
        allowed = (
            set(allowed_dataset_version_ids)
            if allowed_dataset_version_ids is not None
            else None
        )
        eligible: list[DatasetDescriptor] = []

        for dataset in datasets:
            if not dataset.is_active:
                continue

            if not is_quality_eligible(dataset.quality_status):
                continue

            if (
                agent_type is not None
                and dataset.agent_types_supported is not None
                and agent_type not in dataset.agent_types_supported
            ):
                continue

            if allowed is not None and dataset.dataset_version_id not in allowed:
                continue

            eligible.append(dataset)

        return eligible


    @staticmethod
    def _covers(
        dataset: DatasetDescriptor,
        requirement: EvaluationRequirement,
    ) -> bool:
        
        if requirement.requirement_type not in dataset.requirement_types_covered:
            return False

        required_capabilities = requirement.required_capabilities
        if not required_capabilities.issubset(dataset.capabilities_covered):
            return False

        required_metrics = set(requirement.required_metrics)
        if not required_metrics.issubset(dataset.metrics_covered):
            return False

        return True

    def _score(
        self,
        dataset: DatasetDescriptor,
        requirement: EvaluationRequirement,
    ) -> dict[str, float]:
        """Score a candidate dataset against a requirement."""
        declared_types = len(dataset.requirement_types_covered)

        coverage = 0.5

        if declared_types:
            coverage += 0.25 / declared_types

        required_capabilities = requirement.required_capabilities

        if required_capabilities:
            matched = required_capabilities.intersection(
                dataset.capabilities_covered
            )
            coverage += 0.25 * (len(matched) / len(required_capabilities))
        else:
            coverage += 0.25

        quality_rank = QUALITY_RANK.get(dataset.quality_status, 99)
        quality = max(0.0, 1.0 - (quality_rank / 10.0))

        if dataset.estimated_cost is None:
            cost = 0.5
        else:
            cost = 1.0 / (1.0 + dataset.estimated_cost)

        recency = 1.0 if dataset.validation_evidence_refs else 0.5

        return {
            "coverage": min(coverage, 1.0),
            "quality": quality,
            "cost": cost,
            "recency": recency,
        }

    def _total_score(self, scores: Mapping[str, float]) -> float:
        return sum(
            scores[factor] * weight
            for factor, weight in self._weights.items()
        )

    def _sort_key(
        self,
        scores: Mapping[str, float],
        dataset: DatasetDescriptor,
    ) -> tuple[float, str]:
        
        return (-self._total_score(scores), dataset.dataset_version_id)

    def _rationale(
        self,
        dataset: DatasetDescriptor,
        requirement: EvaluationRequirement,
        scores: Mapping[str, float],
    ) -> str:
        """Explain, in one sentence, why this dataset was selected."""
        total = self._total_score(scores)

        metric_note = (
            " and metrics " + ", ".join(sorted(requirement.required_metrics))
            if requirement.required_metrics
            else ""
        )
        return (
            f"Dataset {dataset.dataset_version_id} declares coverage of "
            f"'{requirement.requirement_type}'{metric_note} with quality status "
            f"'{dataset.quality_status}'; matched on coverage="
            f"{scores['coverage']:.2f}, quality={scores['quality']:.2f}, "
            f"cost={scores['cost']:.2f}, recency={scores['recency']:.2f} "
            f"(total={total:.4f})."
        )

    def _gap_reason(self, requirement: EvaluationRequirement) -> str:
        """Explain why a requirement could not be covered."""
        details: list[str] = []
        if requirement.required_capabilities:
            details.append(
                "required capabilities: "
                + ", ".join(sorted(requirement.required_capabilities))
            )
        if requirement.required_metrics:
            details.append(
                "required metrics: " + ", ".join(sorted(requirement.required_metrics))
            )
        suffix = " with " + "; ".join(details) if details else ""
        return (
            f"No eligible dataset version declares coverage of "
            f"'{requirement.requirement_type}'{suffix}."
        )
