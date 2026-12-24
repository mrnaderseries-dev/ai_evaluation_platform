"""Task 2.1 — a requirement with no measurable path must not look evaluated.

``required_metrics`` drives two things: the Expected Evaluation Matrix's
``required_metric_names`` and the dataset matcher's eligibility constraint. An
empty tuple therefore contributes *nothing* to the completion barrier, so
before this change a requirement such as ``ranking_quality`` (no measuring
evaluator) was indistinguishable from one that had already been evaluated: the
barrier simply had no opinion about it.

The fix keeps the three cases apart without inventing a policy:

* ``measured``       — declares producible metric(s); enforcement is unchanged;
* ``unmeasurable``   — declares a name nothing can produce (a defect);
* ``uninstrumented`` — declares nothing and never said it needs nothing;
* ``not_required``   — declares nothing *and* says it needs no measurement.

Only the last is a decision rather than a gap, and only it is exempt from
flagging. Nothing here blocks a release: whether an uninstrumented requirement
should block is a policy question this task does not answer.
"""

from __future__ import annotations

from ai_eval_platform.evaluation.metrics import (
    Measurability,
    classify_declaration,
)
from ai_eval_platform.planning.domain import EvaluationRequirement
from ai_eval_platform.planning.planner import _unmeasured_requirements
from tests.planning.conftest import make_full_dataset, make_request


def _requirement(**overrides) -> EvaluationRequirement:
    payload = dict(
        requirement_id="agentic_rag.probe",
        requirement_type="probe",
        reason_refs=("change:change-1",),
    )
    payload.update(overrides)
    return EvaluationRequirement(**payload)


# -- classification ------------------------------------------------------


def test_a_producible_declaration_is_measured() -> None:
    verdict = classify_declaration(["exact_match", "latency"])

    assert verdict.status is Measurability.MEASURED
    assert verdict.reason is None
    assert verdict.unresolvable == ()
    assert verdict.measured is True


def test_a_declaration_nothing_can_produce_is_unmeasurable() -> None:
    verdict = classify_declaration(["recall_at_k", "exact_match"])

    assert verdict.status is Measurability.UNMEASURABLE
    assert verdict.unresolvable == ("recall_at_k",)
    assert "recall_at_k" in (verdict.reason or "")
    # The producible name does not rescue the declaration.
    assert verdict.measured is False


def test_an_empty_declaration_defaults_to_uninstrumented() -> None:
    verdict = classify_declaration([])

    assert verdict.status is Measurability.UNINSTRUMENTED
    assert verdict.measured is False
    assert verdict.reason


def test_an_explicit_opt_out_is_not_required_not_uninstrumented() -> None:
    """The two empty declarations are distinguishable *only* via the flag."""
    verdict = classify_declaration([], requires_measurement=False)

    assert verdict.status is Measurability.NOT_REQUIRED
    assert verdict.status is not Measurability.UNINSTRUMENTED


def test_duplicate_names_do_not_change_the_verdict() -> None:
    assert (
        classify_declaration(["exact_match", "exact_match"]).status
        is Measurability.MEASURED
    )


# -- the requirement carries the verdict --------------------------------


def test_the_requirement_exposes_its_measurability() -> None:
    assert _requirement().measurability is Measurability.UNINSTRUMENTED
    assert (
        _requirement(required_metrics=("exact_match",)).measurability
        is Measurability.MEASURED
    )
    assert (
        _requirement(required_metrics=("recall_at_k",)).measurability
        is Measurability.UNMEASURABLE
    )
    assert (
        _requirement(requires_measurement=False).measurability
        is Measurability.NOT_REQUIRED
    )


def test_measurability_does_not_travel_through_the_payload() -> None:
    """It is derived, not declared: a payload cannot claim to be measured."""
    dumped = _requirement(required_metrics=("recall_at_k",)).model_dump()

    assert "measurability" not in dumped
    assert "measurability_reason" not in dumped
    # The input to the derivation *is* persisted, so the verdict is stable.
    assert dumped["required_metrics"] == ("recall_at_k",)
    assert dumped["requires_measurement"] is True


# -- planner flagging ----------------------------------------------------


def test_the_planner_flags_requirements_nothing_measures(
    planner, agent, changes
) -> None:
    plan = planner.plan(
        make_request(agent, changes, datasets=[make_full_dataset("ds-1")])
    )

    flagged = {
        finding["requirement_id"]: finding
        for finding in plan.metadata["unmeasured_requirements"]
    }

    # ``ranking_quality`` declares no metric in the canonical strategy.
    assert "agentic_rag.ranking_quality" in flagged
    finding = flagged["agentic_rag.ranking_quality"]
    assert finding["measurability"] == Measurability.UNINSTRUMENTED.value
    assert finding["required_metrics"] == []
    assert finding["reason"]

    # Everything the plan *can* measure is absent from the findings.
    measured = {
        requirement.requirement_id
        for requirement in plan.requirements
        if requirement.measurability is Measurability.MEASURED
    }
    assert measured
    assert measured.isdisjoint(flagged)


def test_the_flag_is_persisted_and_readable(planner, agent, changes) -> None:
    """A consumer must not have to re-derive the verdict from prose."""
    plan = planner.plan(
        make_request(agent, changes, datasets=[make_full_dataset("ds-1")])
    )

    assert plan.metadata["unmeasured_requirement_count"] == len(
        plan.metadata["unmeasured_requirements"]
    )
    assert plan.metadata["unmeasured_requirement_count"] > 0
    assert plan.metadata["measurable_requirement_count"] == sum(
        1
        for requirement in plan.requirements
        if requirement.measurability is Measurability.MEASURED
    )

    # The limitation text names the requirement, so a reader of the plan alone
    # sees the hole without consulting the metadata.
    assert any(
        "agentic_rag.ranking_quality" in limitation
        and "Requirement without a measurement" in limitation
        for limitation in plan.limitations
    )


def test_the_plan_round_trips_with_the_flag() -> None:
    from ai_eval_platform.planning.domain import EvaluationPlan

    plan = EvaluationPlan(
        plan_id="plan-1",
        agent_id="agent-1",
        agent_type="agentic_rag",
        from_agent_version_id="v1",
        to_agent_version_id="v2",
        strategy_name="agentic_rag",
        strategy_version="1.0.0",
        policy_version="1.0.0",
        requirements=(_requirement(),),
    )

    payload = plan.model_dump()
    restored = EvaluationPlan.model_validate(payload)

    assert (
        restored.requirements[0].measurability
        is Measurability.UNINSTRUMENTED
    )
    assert restored.metadata == {}
    assert payload["requirements"][0]["requires_measurement"] is True


# -- the explicit opt-out is not a gap -----------------------------------


def test_an_opted_out_requirement_is_not_reported_as_a_gap() -> None:
    findings = _unmeasured_requirements(
        [
            _requirement(requirement_id="a.measured", required_metrics=("latency",)),
            _requirement(requirement_id="b.uninstrumented"),
            _requirement(
                requirement_id="c.unmeasurable",
                required_metrics=("recall_at_k",),
            ),
            _requirement(
                requirement_id="d.opted_out", requires_measurement=False
            ),
        ]
    )

    assert [item["requirement_id"] for item in findings] == [
        "b.uninstrumented",
        "c.unmeasurable",
    ]
    assert findings[1]["measurability"] == Measurability.UNMEASURABLE.value
    assert findings[1]["required_metrics"] == ["recall_at_k"]
