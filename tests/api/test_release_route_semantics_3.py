from __future__ import annotations

from ai_eval_platform.api.release_routes import _status as execution_status
from ai_eval_platform.storage.models import PolicyDecision


class _Execution:
    status = "completed"
    evaluation_run_ids = ()


def _allowed(version, rule_id="all_requirements_satisfied"):
    return PolicyDecision(outcome="allowed", decision_semantics_version=version, rule_id=rule_id)


def test_a_3_0_0_allowed_decision_is_reported_allowed():
    assert execution_status(_Execution(), _allowed("3.0.0")) == "allowed"


def test_a_2_0_0_allowed_decision_is_still_reported_allowed():
    assert execution_status(_Execution(), _allowed("2.0.0")) == "allowed"
    assert execution_status(_Execution(), PolicyDecision(outcome="allowed", decision_semantics_version="2.0.0")) == "allowed"


def test_a_3_0_0_allowed_decision_must_match_the_3_0_0_catalog():
    assert execution_status(_Execution(), _allowed("3.0.0", rule_id="pass_rate_regression")) == "failed"
    assert execution_status(_Execution(), _allowed("3.0.0", rule_id="metric_noninferiority_not_shown")) == "failed"
    assert execution_status(_Execution(), _allowed("3.0.0", rule_id=None)) == "failed"


def test_other_versions_are_still_failed():
    for version in ("1.0.0", "3.0.1", "9.9.9", None):
        assert execution_status(_Execution(), _allowed(version)) == "failed"


def test_non_allowed_3_0_0_outcomes_map_directly():
    assert execution_status(_Execution(), PolicyDecision(outcome="inconclusive", decision_semantics_version="3.0.0")) == "inconclusive"
    assert execution_status(_Execution(), PolicyDecision(outcome="blocked", decision_semantics_version="3.0.0")) == "blocked"
