"""A plan that lists only the new metrics is decided without exact_match."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.storage.models import EvaluationResult

from tests.planning.test_requested_metrics import covering, planned
from tests.release.test_gaps_never_change_a_release import SEMANTICS, second_factory
from tests.release.test_requested_metric_decisions import GATED_CASES, NEW, SIX, Cancelling, naming_both, released


def gating_both(rules):
    gate = rules.statistical_gate
    if gate is None:
        return rules
    gated = gate.model_copy(update={"gating_metrics": frozenset(NEW), "margins": dict.fromkeys(NEW, 0.05)})
    return rules.model_copy(update={"statistical_gate": gated})


def decided(session_factory, rules, **options):
    plan = planned(requested=NEW, **covering(*NEW)).model_copy(update={"policy_version": rules.policy_version})
    decision, _rows, _stored = released(session_factory, rules, plan, Cancelling(), **options)
    with session_factory() as session:
        assert set(session.scalars(select(EvaluationResult.metric_name))) == set(NEW)
    return decision.outcome, decision.rule_id


ALLOWED = ("allowed", "all_requirements_satisfied")
EXPECTED = {
    "2.0.0": (ALLOWED, ("inconclusive", "measurement_success_ratio_insufficient")),
    "3.0.0": (ALLOWED, ("inconclusive", "metric_comparison_unmeasurable")),
    "4.0.0": (("inconclusive", "case_risk_coverage_insufficient"), ("inconclusive", "metric_comparison_unmeasurable")),
}


@pytest.mark.parametrize(("rules", "expected"), [
    pytest.param(item.values[0], EXPECTED[item.id], id=item.id) for item in SEMANTICS
])
@pytest.mark.parametrize("undeclared", [(), (3,)], ids=["all declared", "one undeclared"])
def test_the_decision_with_and_without_every_declaration(session_factory, rules, expected, undeclared):
    ruleset = gating_both(rules())
    cases = SIX if ruleset.statistical_gate is None else GATED_CASES
    assert decided(session_factory, ruleset, undeclared=undeclared, cases=cases) == expected[bool(undeclared)]


@pytest.mark.parametrize("rules", [pytest.param(item.values[0], id=item.id) for item in SEMANTICS[1:]])
def test_a_ruleset_that_gates_exact_match_blocks_a_plan_without_it(session_factory, rules):
    assert decided(session_factory, naming_both(rules())) == ("blocked", "statistical_gate_configuration_invalid")
