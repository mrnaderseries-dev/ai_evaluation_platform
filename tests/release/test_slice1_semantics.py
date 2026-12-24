from __future__ import annotations

import json

import pytest
from sqlalchemy.exc import IntegrityError

from ai_eval_platform.policy.rule_catalog import (
    DECISION_SEMANTICS_VERSION,
    PolicyRuleId,
    catalog_for_version,
    category_for,
)
from ai_eval_platform.release import ReleasePersistenceError
from ai_eval_platform.storage.models import PolicyDecision
from ai_eval_platform.storage.repositories import PolicyDecisionRepository

from tests.release.conftest import build_plan
from tests.release.test_release_slice import correct_answers, make_service


def test_release_decision_persists_current_semantics_findings_and_category(
    session_factory, seeded
):
    plan = build_plan()
    first = make_service(session_factory, answers=correct_answers()).run(
        plan, idempotency_key="slice1-semantics-1"
    )
    second = make_service(session_factory, answers=correct_answers()).run(
        plan, idempotency_key="slice1-semantics-2"
    )

    assert first.decision_id != second.decision_id
    assert first.decision_semantics_version == DECISION_SEMANTICS_VERSION
    assert second.decision_semantics_version == DECISION_SEMANTICS_VERSION
    assert first.outcome == "allowed"
    assert second.outcome == "allowed"

    expected_rule_ids = [
        entry.rule_id.value
        for entry in catalog_for_version(DECISION_SEMANTICS_VERSION)
    ]

    with session_factory() as session:
        rows = [
            session.get(PolicyDecision, first.decision_id),
            session.get(PolicyDecision, second.decision_id),
        ]

    for row in rows:
        assert row is not None
        assert row.decision_semantics_version == "2.0.0"
        details = row.details
        assert details["decision_semantics_version"] == "2.0.0"
        assert details["rule_category"] == category_for(
            PolicyRuleId(row.rule_id), DECISION_SEMANTICS_VERSION
        ).value
        assert details["rule_category"] == "acceptance"
        findings = details["findings"]
        assert [item["rule_id"] for item in findings] == expected_rule_ids
        assert json.loads(details["findings_serialized"]) == findings
        for item in findings:
            assert set(item) == {
                "rule_id",
                "category",
                "outcome",
                "status",
                "reason_codes",
                "observed",
                "expected",
            }
            for values in (item["observed"], item["expected"]):
                for value in values.values():
                    assert isinstance(value, (int, float))
                    assert not isinstance(value, bool)

    first_row, second_row = rows
    assert (
        first_row.details["findings_serialized"]
        == second_row.details["findings_serialized"]
    )
    assert first_row.details["findings"] == second_row.details["findings"]


@pytest.mark.parametrize("stale_version", ["1.0.0", "9.9.9"])
def test_decide_refuses_existing_decision_with_different_semantics_version(
    session_factory, seeded, stale_version
):
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(build_plan(), idempotency_key="slice1-existing-version")

    with session_factory() as session:
        row = session.get(PolicyDecision, result.decision_id)
        assert row is not None
        row.decision_semantics_version = stale_version

    with pytest.raises(ReleasePersistenceError, match="no longer supports"):
        service.decide(result.bundle_id)


@pytest.mark.parametrize("stale_version", ["1.0.0", "9.9.9"])
def test_decide_refuses_concurrent_decision_with_different_semantics_version(
    session_factory, seeded, monkeypatch, stale_version
):
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(build_plan(), idempotency_key="slice1-concurrent-version")

    with session_factory() as session:
        row = session.get(PolicyDecision, result.decision_id)
        assert row is not None
        row.decision_semantics_version = stale_version

    original_find = PolicyDecisionRepository.find_for_bundle
    lookups = {"count": 0}

    def find_after_initial_miss(self, bundle_id, policy_version_id):
        lookups["count"] += 1
        if lookups["count"] == 1:
            return None
        return original_find(self, bundle_id, policy_version_id)

    def conflicting_create(self, decision):
        raise IntegrityError(
            "INSERT INTO policy_decisions",
            {},
            Exception("unique constraint uq_policy_decision_bundle_version"),
        )

    monkeypatch.setattr(
        PolicyDecisionRepository, "find_for_bundle", find_after_initial_miss
    )
    monkeypatch.setattr(
        PolicyDecisionRepository, "create", conflicting_create
    )

    with pytest.raises(ReleasePersistenceError, match="no longer supports"):
        service.decide(result.bundle_id)

    assert lookups["count"] == 2
