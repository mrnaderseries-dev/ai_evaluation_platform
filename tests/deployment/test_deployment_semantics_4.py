from __future__ import annotations

import pytest

from ai_eval_platform.deployment import (
    DeploymentAuthorizationError,
    DeploymentExecutor,
    RecordingDeploymentTarget,
    StaticHealthProbe,
)
from ai_eval_platform.policy.rule_catalog import (
    DEPLOYABLE_DECISION_SEMANTICS_VERSIONS,
    PolicyOutcome,
    catalog_for_version,
)
from ai_eval_platform.storage.models import PolicyDecision

from tests.deployment.test_deployment_semantics_3 import _mutate
from tests.release.semantics4_support import plan4, release, rules4, seed, service


def _executor(session_factory):
    target = RecordingDeploymentTarget()
    executor = DeploymentExecutor(session_factory=session_factory, target=target, health_probe=StaticHealthProbe())
    return executor, target


def _refused(session_factory, decision_id, match):
    executor, target = _executor(session_factory)
    with pytest.raises(DeploymentAuthorizationError, match=match):
        executor.authorize(decision_id=decision_id, environment_name="production")
    assert target.applied == []


def test_the_deployable_set_is_2_0_0_to_5_0_0():
    assert DEPLOYABLE_DECISION_SEMANTICS_VERSIONS == frozenset({"2.0.0", "3.0.0", "4.0.0", "5.0.0"})


def test_a_catalog_consistent_4_0_0_allowed_decision_is_deployable(session_factory, allowed_decision):
    _mutate(session_factory, allowed_decision.decision_id, "4.0.0", category="acceptance")

    executor, _target = _executor(session_factory)

    assert executor.authorize(decision_id=allowed_decision.decision_id, environment_name="production").authorization_id


def test_a_real_4_0_0_allowed_release_is_deployable_end_to_end(session_factory):
    seed(session_factory)
    _bundle, decision = release(service(session_factory, rules4()), plan4(), "deploy-v4")
    assert decision.outcome is PolicyOutcome.ALLOWED and decision.decision_semantics_version == "4.0.0"

    executor, _target = _executor(session_factory)

    assert executor.authorize(decision_id=decision.decision_id, environment_name="production").authorization_id


def test_2_0_0_and_3_0_0_allowed_decisions_stay_deployable(session_factory, allowed_decision):
    executor, _target = _executor(session_factory)
    assert executor.authorize(decision_id=allowed_decision.decision_id, environment_name="production").authorization_id

    _mutate(session_factory, allowed_decision.decision_id, "3.0.0")
    assert executor.authorize(decision_id=allowed_decision.decision_id, environment_name="staging").authorization_id


def test_a_4_0_0_decision_naming_the_retired_candidate_case_failures_rule_is_refused(session_factory, allowed_decision):
    _mutate(session_factory, allowed_decision.decision_id, "4.0.0", rule_id="candidate_case_failures", category="human_review")

    _refused(session_factory, allowed_decision.decision_id, "unknown rule")


@pytest.mark.parametrize("rule_id", ["case_outcome_failed", "case_risk_coverage_insufficient", "dataset_not_fully_classified"])
def test_a_4_0_0_allowed_decision_with_a_non_allowed_rule_is_refused(session_factory, allowed_decision, rule_id):
    entry = next(item for item in catalog_for_version("4.0.0") if item.rule_id.value == rule_id)
    _mutate(session_factory, allowed_decision.decision_id, "4.0.0", rule_id=rule_id, category=entry.category.value)

    _refused(session_factory, allowed_decision.decision_id, "outcome does not match catalog")


def test_a_4_0_0_decision_with_a_mismatched_category_is_refused(session_factory, allowed_decision):
    _mutate(session_factory, allowed_decision.decision_id, "4.0.0", category="human_review")

    _refused(session_factory, allowed_decision.decision_id, "rule category does not match catalog")


@pytest.mark.parametrize("version", ["2.0.0", "3.0.0"])
def test_an_earlier_decision_naming_a_4_0_0_rule_is_refused(session_factory, allowed_decision, version):
    _mutate(session_factory, allowed_decision.decision_id, version, rule_id="dataset_not_fully_classified", category="dataset_integrity")

    _refused(session_factory, allowed_decision.decision_id, "unknown rule")


@pytest.mark.parametrize("version", ["1.0.0", "4.0.1", "6.0.0", "9.9.9", ""])
def test_other_versions_are_still_refused(session_factory, allowed_decision, version):
    _mutate(session_factory, allowed_decision.decision_id, version)

    _refused(session_factory, allowed_decision.decision_id, "unsupported decision semantics version")


def test_a_4_0_0_decision_that_is_not_allowed_is_refused(session_factory, allowed_decision):
    with session_factory() as session:
        row = session.get(PolicyDecision, allowed_decision.decision_id)
        row.outcome = "inconclusive"
    _mutate(session_factory, allowed_decision.decision_id, "4.0.0", rule_id="case_outcome_inconclusive", category="measurement_trust")

    _refused(session_factory, allowed_decision.decision_id, "only an 'allowed' decision")
