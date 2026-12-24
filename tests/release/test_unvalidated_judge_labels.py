"""Part D1: decision details and the decision report label llm_judge metrics as unvalidated, without changing a decision."""

from __future__ import annotations

import pytest

from ai_eval_platform.api.evaluations import _decision_response
from ai_eval_platform.evaluation.engines.groundedness_judge import GroundednessJudge
from ai_eval_platform.evaluation.evaluators.groundedness import GroundednessEvaluator
from ai_eval_platform.policy.engine import PolicyRules, rules_content_hash
from ai_eval_platform.policy.rule_catalog import PolicyOutcome, PolicyRuleId
from ai_eval_platform.release.fixture import FixtureAgentExecutor, fixture_evaluators
from ai_eval_platform.release.judge_labels import UNVALIDATED_JUDGE_DETAILS_KEY
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.storage.models import PolicyDecision

from tests.release.conftest import build_plan
from tests.release.test_statistical_gate_release import _gated_rules, _plan, _seed

DEFAULT_HASH = "30e70e3db2fb30e1f58e4fff31630e8e7c80348cbbb19502215383e515172685"


class FakeGroundednessModel:
    model = "fake-groundedness"
    provider_host = "fake.invalid"

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        return "1.0"


@pytest.fixture()
def seeded_100(session_factory):
    _seed(session_factory, 100)
    return True


def _llm_judge_evaluators():
    return tuple(
        GroundednessEvaluator(GroundednessJudge(FakeGroundednessModel())) if evaluator.metric_name == "groundedness" else evaluator
        for evaluator in fixture_evaluators()
    )


def _decide(session_factory, rules, plan, *, evaluators=None, key):
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(evaluators=evaluators),
        rules=rules,
    )
    result = service.run(plan, idempotency_key=key)
    with session_factory() as session:
        row = session.get(PolicyDecision, result.decision_id)
        response = _decision_response(session, row)
        details = dict(row.details)
    return result, details, response


def test_a_2_0_0_decision_labels_groundedness_and_keeps_its_outcome(session_factory, seeded):
    result, details, response = _decide(session_factory, PolicyRules(), build_plan(), key="d1-2")
    assert result.outcome is PolicyOutcome.ALLOWED
    assert result.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert result.decision_semantics_version == "2.0.0"
    assert details["policy_content_hash"] == DEFAULT_HASH == rules_content_hash(PolicyRules())
    assert details[UNVALIDATED_JUDGE_DETAILS_KEY] == [
        {
            "metric_name": "groundedness",
            "engine_kinds": ["undeclared"],
            "validation_status": "not_validated",
            "reason_code": "no_validation_record",
        }
    ]
    assert response.unvalidated_judge_metrics == details[UNVALIDATED_JUDGE_DETAILS_KEY]


def test_a_persisted_llm_judge_manifest_is_labelled_from_its_engine_kind(session_factory, seeded):
    result, details, response = _decide(
        session_factory, PolicyRules(), build_plan(), evaluators=_llm_judge_evaluators(), key="d1-judge"
    )
    assert result.outcome is PolicyOutcome.ALLOWED
    (label,) = details[UNVALIDATED_JUDGE_DETAILS_KEY]
    assert label["metric_name"] == "groundedness"
    assert label["engine_kinds"] == ["llm_judge"]
    assert label["validation_status"] == "not_validated"
    assert response.unvalidated_judge_metrics == [label]


def test_deterministic_metrics_are_never_labelled(session_factory, seeded):
    _result, details, _response = _decide(session_factory, PolicyRules(), build_plan(), key="d1-det")
    labelled = {item["metric_name"] for item in details[UNVALIDATED_JUDGE_DETAILS_KEY]}
    assert labelled == {"groundedness"}
    assert {item["metric_name"] for item in details["metric_measurements"]} > labelled


def test_a_3_0_0_decision_labels_groundedness_and_keeps_its_outcome(session_factory, seeded_100):
    _result, details, response = _decide(session_factory, _gated_rules(), _plan(), key="d1-3")
    assert _result.outcome is PolicyOutcome.ALLOWED
    assert _result.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert _result.decision_semantics_version == "3.0.0"
    assert [item["metric_name"] for item in details[UNVALIDATED_JUDGE_DETAILS_KEY]] == ["groundedness"]
    assert response.unvalidated_judge_metrics == details[UNVALIDATED_JUDGE_DETAILS_KEY]


def _with_details(session_factory, key, change):
    result, _details, _response = _decide(session_factory, PolicyRules(), build_plan(), key=key)
    with session_factory() as session:
        row = session.get(PolicyDecision, result.decision_id)
        details = dict(row.details)
        change(details)
        row.details = details
    with session_factory() as session:
        row = session.get(PolicyDecision, result.decision_id)
        return _decision_response(session, row)


def test_an_older_decision_without_the_label_reports_null_not_an_empty_list(session_factory, seeded):
    response = _with_details(session_factory, "d1-old", lambda details: details.pop(UNVALIDATED_JUDGE_DETAILS_KEY))

    assert response.unvalidated_judge_metrics is None
    assert response.model_dump(mode="json")["unvalidated_judge_metrics"] is None


def test_a_recorded_empty_label_list_reports_an_empty_list(session_factory, seeded):
    response = _with_details(session_factory, "d1-empty", lambda details: details.update({UNVALIDATED_JUDGE_DETAILS_KEY: []}))

    assert response.unvalidated_judge_metrics == []


@pytest.mark.parametrize("malformed", [None, "groundedness", {"metric_name": "groundedness"}, 3])
def test_a_malformed_label_value_reports_null_not_an_empty_list(session_factory, seeded, malformed):
    response = _with_details(
        session_factory, f"d1-bad-{type(malformed).__name__}", lambda details: details.update({UNVALIDATED_JUDGE_DETAILS_KEY: malformed})
    )

    assert response.unvalidated_judge_metrics is None


def test_a_label_list_with_a_non_object_entry_reports_null_instead_of_hiding_it(session_factory, seeded):
    response = _with_details(
        session_factory,
        "d1-mixed",
        lambda details: details.update({UNVALIDATED_JUDGE_DETAILS_KEY: [{"metric_name": "groundedness"}, "groundedness"]}),
    )

    assert response.unvalidated_judge_metrics is None
