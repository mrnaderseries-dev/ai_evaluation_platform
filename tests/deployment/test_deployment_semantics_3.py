from __future__ import annotations

import pytest

from ai_eval_platform.deployment import (
    DeploymentAuthorizationError,
    DeploymentExecutor,
    RecordingDeploymentTarget,
    StaticHealthProbe,
)
from ai_eval_platform.storage.models import PolicyDecision


def _executor(session_factory):
    target = RecordingDeploymentTarget()
    executor = DeploymentExecutor(session_factory=session_factory, target=target, health_probe=StaticHealthProbe())
    return executor, target


def _mutate(session_factory, decision_id, version, rule_id=None, category=None):
    with session_factory() as session:
        decision = session.get(PolicyDecision, decision_id)
        decision.decision_semantics_version = version
        details = dict(decision.details or {})
        details["decision_semantics_version"] = version
        if rule_id is not None:
            decision.rule_id = rule_id
        if category is not None:
            details["rule_category"] = category
        decision.details = details
        session.commit()


def test_a_3_0_0_allowed_decision_is_deployable(session_factory, allowed_decision):
    _mutate(session_factory, allowed_decision.decision_id, "3.0.0")
    executor, _target = _executor(session_factory)

    authorization = executor.authorize(decision_id=allowed_decision.decision_id, environment_name="production")

    assert authorization.authorization_id


def test_a_2_0_0_allowed_decision_stays_deployable(session_factory, allowed_decision):
    executor, _target = _executor(session_factory)

    assert executor.authorize(decision_id=allowed_decision.decision_id, environment_name="production").authorization_id


@pytest.mark.parametrize("rule_id", ["pass_rate_regression", "statistical_metric_regression"])
def test_a_3_0_0_decision_naming_a_retired_rule_is_refused(session_factory, allowed_decision, rule_id):
    _mutate(session_factory, allowed_decision.decision_id, "3.0.0", rule_id=rule_id, category="regression_gate")
    executor, target = _executor(session_factory)

    with pytest.raises(DeploymentAuthorizationError, match="unknown rule"):
        executor.authorize(decision_id=allowed_decision.decision_id, environment_name="production")

    assert target.applied == []


def test_a_2_0_0_decision_naming_a_3_0_0_rule_is_refused(session_factory, allowed_decision):
    _mutate(session_factory, allowed_decision.decision_id, "2.0.0", rule_id="metric_noninferiority_not_shown", category="statistical_evidence")
    executor, target = _executor(session_factory)

    with pytest.raises(DeploymentAuthorizationError, match="unknown rule"):
        executor.authorize(decision_id=allowed_decision.decision_id, environment_name="production")


@pytest.mark.parametrize("version", ["1.0.0", "3.0.1", "9.9.9"])
def test_other_versions_are_still_refused(session_factory, allowed_decision, version):
    _mutate(session_factory, allowed_decision.decision_id, version)
    executor, _target = _executor(session_factory)

    with pytest.raises(DeploymentAuthorizationError, match="unsupported decision semantics version"):
        executor.authorize(decision_id=allowed_decision.decision_id, environment_name="production")
