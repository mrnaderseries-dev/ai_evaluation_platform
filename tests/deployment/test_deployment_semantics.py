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
    return (
        DeploymentExecutor(
            session_factory=session_factory,
            target=target,
            health_probe=StaticHealthProbe(),
        ),
        target,
    )


def _mutate(session_factory, decision_id, mutate):
    with session_factory() as session:
        decision = session.get(PolicyDecision, decision_id)
        assert decision is not None
        mutate(decision)


def _set_inconclusive(decision):
    decision.outcome = "inconclusive"
    decision.rule_id = "evaluation_sample_below_floor"
    details = dict(decision.details or {})
    details["rule_category"] = "measurement_sufficiency"
    details["decision_semantics_version"] = "2.0.0"
    decision.details = details


def _set_outcome_mismatch(decision):
    decision.rule_id = "metric_below_threshold"
    details = dict(decision.details or {})
    details["rule_category"] = "metric_gate_failure"
    decision.details = details


def _set_category_mismatch(decision):
    details = dict(decision.details or {})
    details["rule_category"] = "execution_integrity"
    decision.details = details


def _remove_category(decision):
    details = dict(decision.details or {})
    details.pop("rule_category", None)
    decision.details = details


def _set_unknown_rule(decision):
    decision.rule_id = "unknown_rule_from_future"


def _set_semantics_version(version):
    def mutate(decision):
        decision.decision_semantics_version = version

    return mutate


def test_deployer_refuses_inconclusive_decision_at_authorization(
    session_factory, allowed_decision
):
    _mutate(session_factory, allowed_decision.decision_id, _set_inconclusive)
    executor, target = _executor(session_factory)

    with pytest.raises(DeploymentAuthorizationError, match="only an 'allowed'"):
        executor.authorize(
            decision_id=allowed_decision.decision_id,
            environment_name="production",
        )

    assert target.applied == []


def test_deployer_refuses_inconclusive_decision_at_execution(
    session_factory, allowed_decision
):
    executor, target = _executor(session_factory)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="production",
    )
    _mutate(session_factory, allowed_decision.decision_id, _set_inconclusive)

    with pytest.raises(DeploymentAuthorizationError, match="no longer 'allowed'"):
        executor.deploy(authorization.authorization_id)

    assert target.applied == []


@pytest.mark.parametrize("version", ["1.0.0", "9.9.9"])
def test_deployer_refuses_untrusted_semantics_version_at_authorization(
    session_factory, allowed_decision, version
):
    _mutate(
        session_factory,
        allowed_decision.decision_id,
        _set_semantics_version(version),
    )
    executor, target = _executor(session_factory)

    with pytest.raises(
        DeploymentAuthorizationError,
        match="unsupported decision semantics version",
    ):
        executor.authorize(
            decision_id=allowed_decision.decision_id,
            environment_name="production",
        )

    assert target.applied == []


@pytest.mark.parametrize("version", ["1.0.0", "9.9.9"])
def test_deployer_refuses_untrusted_semantics_version_at_execution(
    session_factory, allowed_decision, version
):
    executor, target = _executor(session_factory)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="production",
    )
    _mutate(
        session_factory,
        allowed_decision.decision_id,
        _set_semantics_version(version),
    )

    with pytest.raises(
        DeploymentAuthorizationError,
        match="unsupported decision semantics version",
    ):
        executor.deploy(authorization.authorization_id)

    assert target.applied == []


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (_set_outcome_mismatch, "outcome does not match catalog rule"),
        (_set_category_mismatch, "rule category does not match catalog"),
        (_remove_category, "rule category does not match catalog"),
        (_set_unknown_rule, "unknown rule"),
    ],
    ids=["outcome", "category", "missing_category", "unknown_rule"],
)
def test_deployer_refuses_catalog_inconsistent_decision_at_authorization(
    session_factory, allowed_decision, mutate, match
):
    _mutate(session_factory, allowed_decision.decision_id, mutate)
    executor, target = _executor(session_factory)

    with pytest.raises(DeploymentAuthorizationError, match=match):
        executor.authorize(
            decision_id=allowed_decision.decision_id,
            environment_name="production",
        )

    assert target.applied == []


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (_set_outcome_mismatch, "outcome does not match catalog rule"),
        (_set_category_mismatch, "rule category does not match catalog"),
        (_remove_category, "rule category does not match catalog"),
        (_set_unknown_rule, "unknown rule"),
    ],
    ids=["outcome", "category", "missing_category", "unknown_rule"],
)
def test_deployer_refuses_catalog_inconsistent_decision_at_execution(
    session_factory, allowed_decision, mutate, match
):
    executor, target = _executor(session_factory)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="production",
    )
    _mutate(session_factory, allowed_decision.decision_id, mutate)

    with pytest.raises(DeploymentAuthorizationError, match=match):
        executor.deploy(authorization.authorization_id)

    assert target.applied == []
