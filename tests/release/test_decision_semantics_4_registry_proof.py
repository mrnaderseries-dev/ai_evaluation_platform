from __future__ import annotations

import pytest

from ai_eval_platform.policy.rule_catalog import PolicyOutcome, PolicyRuleId
from ai_eval_platform.release.case_outcome_evidence import CONTEXT_KEY, DETAILS_KEY
from ai_eval_platform.storage.models import PersistedCaseOutcome

from tests.release.semantics4_support import (
    JUDGE_METRIC,
    N_CASES,
    NOW,
    OTHER_TENANT,
    TENANT,
    case_rows,
    count,
    decision_row,
    judge_manifest_hash,
    plan4,
    register_validated_judge,
    release,
    revoke,
    rules4,
    seed,
    service,
)

PROOF_FIELDS = (
    "manifest_hash",
    "metric_name",
    "risk_level",
    "judge_validated",
    "reason_code",
    "record_id",
    "record_content_hash",
    "resolved_at",
    "tenant_id",
)


def _row_proof(row):
    return {
        "manifest_hash": row.judge_manifest_hash,
        "metric_name": row.judge_metric_name,
        "risk_level": row.judge_risk_level,
        "judge_validated": row.judge_validated,
        "reason_code": row.judge_reason_code,
        "record_id": row.judge_record_id,
        "record_content_hash": row.judge_record_content_hash,
        "resolved_at": row.judge_resolved_at.replace(tzinfo=NOW.tzinfo).isoformat(),
        "tenant_id": row.judge_tenant_id,
    }


def _judged_release(session_factory, key, *, tenant_id=TENANT, minimum=1.0):
    return release(service(session_factory, rules4(low=minimum)), plan4(judge=True), key, tenant_id=tenant_id)


def _assert_proofs_match(session_factory, decision):
    rows = case_rows(session_factory)
    details = decision_row(session_factory, decision.decision_id).details[DETAILS_KEY]
    by_case = {item["case_outcome_id"]: item for item in details["cases"]}
    assert len(rows) == N_CASES == len(by_case)
    for row in rows:
        assert set(by_case[row.case_outcome_id]["judge"]) == set(PROOF_FIELDS)
        assert by_case[row.case_outcome_id]["judge"] == _row_proof(row)
    return rows, details


def test_an_unvalidated_judge_gives_inconclusive_and_records_its_proof(session_factory):
    seed(session_factory, tenant_id=TENANT)

    bundle, decision = _judged_release(session_factory, "judge-missing")

    assert decision.outcome is PolicyOutcome.INCONCLUSIVE
    assert decision.rule_id is PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT
    rows, details = _assert_proofs_match(session_factory, decision)
    expected = {
        "manifest_hash": judge_manifest_hash(),
        "metric_name": JUDGE_METRIC,
        "risk_level": "LOW",
        "judge_validated": False,
        "reason_code": "RECORD_MISSING",
        "record_id": None,
        "record_content_hash": None,
        "resolved_at": NOW.isoformat(),
        "tenant_id": TENANT,
    }
    for row in rows:
        assert _row_proof(row) == expected
        assert (row.outcome, row.outcome_rule) == ("INCONCLUSIVE", "untrusted_measurement")
        assert "judge_not_validated" in row.reason_codes
        assert row.tenant_id == TENANT
    assert bundle.context[CONTEXT_KEY]["judge_proofs"] == [{key: value for key, value in expected.items()}]
    assert details["judge_proofs"] == bundle.context[CONTEXT_KEY]["judge_proofs"]


def test_a_validated_registry_record_makes_the_judge_validated_and_is_cited(session_factory):
    seed(session_factory, tenant_id=TENANT)
    record = register_validated_judge(session_factory, judge_manifest_hash())

    _bundle, decision = _judged_release(session_factory, "judge-validated")

    assert decision.outcome is PolicyOutcome.ALLOWED
    assert decision.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    rows, _details = _assert_proofs_match(session_factory, decision)
    for row in rows:
        assert row.judge_validated is True
        assert (row.judge_reason_code, row.judge_record_id, row.judge_record_content_hash) == (
            "VALIDATED", record.record_id, record.content_hash,
        )
        assert (row.outcome, row.outcome_rule) == ("PASS", "all_passed")


@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("mutable_alias", "MODEL_BINDING_UNPINNED"),
        ("other_tenant", "RECORD_MISSING"),
        ("other_risk", "RECORD_MISSING"),
        ("revoked", "RECORD_REVOKED"),
        ("unowned_release", "RECORD_MISSING"),
    ],
)
def test_anything_but_a_current_validated_record_for_the_exact_stratum_leaves_the_judge_unvalidated(session_factory, setup, reason):
    seed(session_factory, tenant_id=TENANT)
    manifest_hash = judge_manifest_hash()
    if setup == "mutable_alias":
        register_validated_judge(session_factory, manifest_hash, binding_kind="MUTABLE_ALIAS")
    elif setup == "other_tenant":
        register_validated_judge(session_factory, manifest_hash, tenant_id=OTHER_TENANT)
    elif setup == "other_risk":
        register_validated_judge(session_factory, manifest_hash, level="HIGH")
    elif setup == "revoked":
        revoke(session_factory, register_validated_judge(session_factory, manifest_hash).record_id)
    else:
        register_validated_judge(session_factory, manifest_hash)

    tenant_id = None if setup == "unowned_release" else TENANT
    if tenant_id is None:
        seed_tenant_free_release(session_factory)
    _bundle, decision = _judged_release(session_factory, f"judge-{setup}", tenant_id=tenant_id)

    assert decision.outcome is PolicyOutcome.INCONCLUSIVE
    rows = case_rows(session_factory)
    assert len(rows) == N_CASES
    assert {(row.judge_validated, row.judge_reason_code, row.judge_record_id) for row in rows} == {(False, reason, None)}
    assert all("judge_not_validated" in row.reason_codes for row in rows)


def seed_tenant_free_release(session_factory):
    from sqlalchemy import update

    from ai_eval_platform.storage.models import Agent, AgentVersion, Dataset, DatasetVersion, EvaluationCase

    with session_factory() as session:
        for model in (Agent, AgentVersion, Dataset, DatasetVersion, EvaluationCase):
            session.execute(update(model).values(tenant_id=None))


def test_a_later_revocation_does_not_change_a_past_decision(session_factory):
    seed(session_factory, tenant_id=TENANT)
    record = register_validated_judge(session_factory, judge_manifest_hash())
    bundle, first = _judged_release(session_factory, "judge-before-revocation")
    assert first.outcome is PolicyOutcome.ALLOWED
    before = {row.case_outcome_id: row.content_hash for row in case_rows(session_factory)}
    details_before = decision_row(session_factory, first.decision_id).details[DETAILS_KEY]

    revoke(session_factory, record.record_id)
    again = service(session_factory, rules4()).decide(bundle.bundle_id)

    assert (again.decision_id, again.outcome) == (first.decision_id, first.outcome)
    assert {row.case_outcome_id: row.content_hash for row in case_rows(session_factory, bundle.bundle_id)} == before
    assert decision_row(session_factory, first.decision_id).details[DETAILS_KEY] == details_before
    assert {item["judge"]["record_id"] for item in details_before["cases"]} == {record.record_id}

    _later_bundle, later = _judged_release(session_factory, "judge-after-revocation")
    assert later.outcome is PolicyOutcome.INCONCLUSIVE
    later_rows = [row for row in case_rows(session_factory) if row.evidence_bundle_id != bundle.bundle_id]
    assert {(row.judge_validated, row.judge_reason_code) for row in later_rows} == {(False, "RECORD_REVOKED")}
    assert count(session_factory, PersistedCaseOutcome) == 2 * N_CASES


def test_a_low_risk_record_does_not_validate_the_judge_on_a_high_risk_case(session_factory):
    from tests.release.semantics4_support import classification

    seed(session_factory, tenant_id=TENANT, classify=lambda index: classification("HIGH") if index == 1 else classification())
    record = register_validated_judge(session_factory, judge_manifest_hash(), level="LOW")

    _bundle, decision = _judged_release(session_factory, "judge-cross-risk")

    assert decision.outcome is PolicyOutcome.INCONCLUSIVE
    assert decision.rule_id is PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE
    rows = {row.case_id: row for row in case_rows(session_factory)}
    high = rows.pop("case-001")
    assert (high.judge_risk_level, high.judge_validated, high.judge_reason_code, high.judge_record_id) == ("HIGH", False, "RECORD_MISSING", None)
    assert {(row.judge_risk_level, row.judge_validated, row.judge_record_id) for row in rows.values()} == {("LOW", True, record.record_id)}
