from __future__ import annotations

import pytest
from sqlalchemy import text

from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.policy.rule_catalog import PolicyOutcome, PolicyRuleId
from ai_eval_platform.release import service as service_module
from ai_eval_platform.release.case_outcome_evidence import (
    CONTEXT_HASH_KEY,
    CONTEXT_KEY,
    DETAILS_KEY,
)
from ai_eval_platform.release.matrix import CompletionBarrierError
from ai_eval_platform.storage import repositories as repositories_module
from ai_eval_platform.storage.models import (
    PersistedCaseOutcome,
    PersistedEvidenceBundle,
    PolicyDecision,
)
from ai_eval_platform.storage.repositories import CaseOutcomeRepository

from tests.release.conftest import build_plan
from tests.release.semantics4_support import (
    N_CASES,
    NOW,
    candidate_wrong,
    case_rows,
    classification,
    count,
    decision_row,
    execute,
    plan4,
    release,
    rules4,
    seed,
    service,
)
from tests.release.test_statistical_gate_release import _gated_rules, _plan


def _high_first(index):
    return classification("HIGH") if index == 1 else classification()


def _ten_unverifiable(index):
    return classification(reference=False) if index <= 10 else classification()


@pytest.mark.parametrize(
    ("rules", "plan_builder", "version"),
    [(PolicyRules(), build_plan, "2.0.0"), (_gated_rules(), _plan, "3.0.0")],
    ids=["2.0.0", "3.0.0"],
)
def test_2_0_0_and_3_0_0_releases_are_unchanged_and_write_no_case_outcome_rows(session_factory, rules, plan_builder, version):
    seed(session_factory, classify=_high_first)
    release_service = service(session_factory, rules)

    bundle, decision = release(release_service, plan_builder(), f"old-{version}")

    assert decision.outcome is PolicyOutcome.ALLOWED
    assert decision.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert decision.decision_semantics_version == version
    assert CONTEXT_KEY not in bundle.context and CONTEXT_HASH_KEY not in bundle.context
    assert DETAILS_KEY not in decision_row(session_factory, decision.decision_id).details
    assert count(session_factory, PersistedCaseOutcome) == 0


def test_a_4_0_0_release_derives_outcomes_from_persisted_results_and_writes_them_with_the_bundle(session_factory):
    seed(session_factory)
    release_service = service(session_factory, rules4())

    bundle, decision = release(release_service, plan4(), "v4-allowed")

    assert decision.outcome is PolicyOutcome.ALLOWED
    assert decision.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert decision.decision_semantics_version == "4.0.0"
    rows = case_rows(session_factory)
    assert len(rows) == N_CASES
    assert {row.evidence_bundle_id for row in rows} == {bundle.bundle_id}
    assert {(row.risk, row.outcome, row.outcome_rule, row.revision) for row in rows} == {("LOW", "PASS", "all_passed", 1)}
    assert all(row.reason_codes == ["all_checks_passed"] for row in rows)
    assert all(row.computed_at.replace(tzinfo=NOW.tzinfo) == NOW for row in rows)
    details = decision_row(session_factory, decision.decision_id).details
    assert details["metrics"]["case_outcomes"]["LOW"] == {
        "declared": N_CASES, "resolved": N_CASES, "missing": 0, "PASS": N_CASES, "FAIL": 0, "REVIEW_REQUIRED": 0, "INCONCLUSIVE": 0,
    }


def test_the_policy_reads_case_rows_and_never_the_run_pass_rate_counters(session_factory, monkeypatch):
    seed(session_factory)
    monkeypatch.setattr(service_module.ReleaseEvaluationService, "_metrics_for_version", lambda self, session, **_: (N_CASES, 0, N_CASES))

    _bundle, gated = release(service(session_factory, _gated_rules()), _plan(), "counters-3")
    assert gated.rule_id is PolicyRuleId.CANDIDATE_CASE_FAILURES

    distinct_plan = plan4().model_copy(update={"plan_id": "plan-counters-4"})
    _bundle, decision = release(service(session_factory, rules4()), distinct_plan, "counters-4")
    assert decision.outcome is PolicyOutcome.ALLOWED
    assert decision_row(session_factory, decision.decision_id).details["metrics"]["case_outcomes"]["LOW"]["PASS"] == N_CASES


def test_case_outcome_rows_and_the_bundle_are_one_transaction(session_factory, monkeypatch):
    seed(session_factory)
    release_service = service(session_factory, rules4())
    execution_id = execute(release_service, plan4(), "v4-atomic")
    original = CaseOutcomeRepository.record
    calls = []

    def failing(self, **kwargs):
        calls.append(kwargs["case_id"])
        if len(calls) == 50:
            raise repositories_module.CaseOutcomeIntegrityError("injected failure")
        return original(self, **kwargs)

    monkeypatch.setattr(CaseOutcomeRepository, "record", failing)
    with pytest.raises(service_module.SnapshotValidationError):
        release_service.snapshot_evidence(execution_id)

    assert len(calls) == 50
    assert count(session_factory, PersistedCaseOutcome) == 0
    assert count(session_factory, PersistedEvidenceBundle) == 0


def test_an_unclassified_dataset_is_blocked_with_no_case_rows(session_factory):
    seed(session_factory, classify=lambda _index: None)

    _bundle, decision = release(service(session_factory, rules4()), plan4(), "v4-unclassified")

    assert decision.outcome is PolicyOutcome.BLOCKED
    assert decision.rule_id is PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED
    assert count(session_factory, PersistedCaseOutcome) == 0


def test_a_mixed_dataset_is_blocked_and_only_classified_cases_get_rows(session_factory):
    seed(session_factory, classify=lambda index: None if index % 10 == 0 else classification())

    _bundle, decision = release(service(session_factory, rules4()), plan4(), "v4-mixed")

    assert decision.outcome is PolicyOutcome.BLOCKED
    assert decision.rule_id is PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED
    assert count(session_factory, PersistedCaseOutcome) == 90


def test_a_low_risk_trusted_fail_is_recorded_without_a_case_rule(session_factory):
    seed(session_factory)

    _bundle, decision = release(service(session_factory, rules4(), wrong=candidate_wrong(1, 2, 3)), plan4(), "v4-low-fail")

    assert decision.rule_id is PolicyRuleId.METRIC_NONINFERIORITY_NOT_SHOWN
    failed = [row for row in case_rows(session_factory) if row.outcome == "FAIL"]
    assert [(row.case_id, row.reason_codes) for row in failed] == [
        (f"case-00{index}", ["verification_incorrect"]) for index in (1, 2, 3)
    ]
    details = decision_row(session_factory, decision.decision_id).details
    assert sorted(item["case_id"] for item in details[DETAILS_KEY]["cases"] if item["outcome"] == "FAIL") == ["case-001", "case-002", "case-003"]
    matched = {finding["rule_id"] for finding in details["findings"] if finding["status"] == "matched"}
    assert "case_outcome_failed" not in matched and "candidate_case_failures" not in matched
    failed_finding = next(finding for finding in details["findings"] if finding["rule_id"] == "case_outcome_failed")
    assert failed_finding["observed"]["failed_cases_by_risk.LOW"] == 3


def test_a_high_risk_trusted_fail_is_blocked(session_factory):
    seed(session_factory, classify=_high_first)

    _bundle, decision = release(service(session_factory, rules4(), wrong=candidate_wrong(1)), plan4(), "v4-high-fail")

    assert decision.outcome is PolicyOutcome.BLOCKED
    assert decision.rule_id is PolicyRuleId.CASE_OUTCOME_FAILED
    row = next(row for row in case_rows(session_factory) if row.case_id == "case-001")
    assert (row.risk, row.outcome, row.outcome_rule) == ("HIGH", "FAIL", "trusted_failure")


def test_an_unresolved_high_risk_case_is_inconclusive_without_a_reviewer(session_factory):
    seed(session_factory, classify=_high_first)

    _bundle, decision = release(service(session_factory, rules4()), plan4(), "v4-high-open")

    assert decision.outcome is PolicyOutcome.INCONCLUSIVE
    assert decision.rule_id is PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE
    row = next(row for row in case_rows(session_factory) if row.case_id == "case-001")
    assert row.outcome == "INCONCLUSIVE" and "reviewer_unavailable" in row.reason_codes


@pytest.mark.parametrize(("minimum", "outcome"), [(1.0, PolicyOutcome.INCONCLUSIVE), (0.9, PolicyOutcome.ALLOWED)])
def test_unresolved_low_risk_cases_count_only_against_coverage(session_factory, minimum, outcome):
    seed(session_factory, classify=_ten_unverifiable)

    _bundle, decision = release(service(session_factory, rules4(low=minimum)), plan4(), f"v4-coverage-{minimum}")

    assert decision.outcome is outcome
    expected_rule = PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT if outcome is PolicyOutcome.INCONCLUSIVE else PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert decision.rule_id is expected_rule
    unresolved = [row for row in case_rows(session_factory) if row.outcome == "INCONCLUSIVE"]
    assert len(unresolved) == 10 and {row.outcome_rule for row in unresolved} == {"indeterminate"}


def test_the_case_outcome_digest_is_in_the_bundle_hash_and_the_decision_details(session_factory):
    seed(session_factory)
    release_service = service(session_factory, rules4())

    bundle, decision = release(release_service, plan4(), "v4-digest")

    context = bundle.context
    assert set(context[CONTEXT_KEY]) >= {"version", "resolved_at", "tenant_id", "dataset_classification", "case_count", "judge_proofs"}
    assert context[CONTEXT_KEY]["case_count"] == N_CASES
    assert len(context[CONTEXT_HASH_KEY]) == 64
    assert release_service.snapshot_from_bundle(bundle.bundle_id).content_hash == bundle.content_hash
    details = decision_row(session_factory, decision.decision_id).details[DETAILS_KEY]
    assert details["evidence_hash"] == context[CONTEXT_HASH_KEY]
    rows = {row.case_outcome_id: row for row in case_rows(session_factory)}
    assert {item["case_outcome_id"]: item["content_hash"] for item in details["cases"]} == {
        key: row.content_hash for key, row in rows.items()
    }


def _refused_before_policy(session_factory, release_service, bundle_id, monkeypatch, code):
    def never(*_args, **_kwargs):
        raise AssertionError("the policy engine must not run on tampered case outcome evidence")

    monkeypatch.setattr(service_module, "evaluate_release_policy", never)
    with pytest.raises(CompletionBarrierError) as excinfo:
        release_service.decide(bundle_id)
    assert code in str(excinfo.value)
    assert count(session_factory, PolicyDecision) == 0


def _snapshot(session_factory, key):
    seed(session_factory)
    release_service = service(session_factory, rules4())
    execution_id = execute(release_service, plan4(), key)
    return release_service, release_service.snapshot_evidence(execution_id)


def test_a_tampered_case_outcome_row_is_refused_before_policy_evaluation(session_factory, monkeypatch):
    release_service, bundle = _snapshot(session_factory, "v4-tamper")
    with session_factory() as session:
        session.execute(text("UPDATE case_outcomes SET outcome = 'FAIL' WHERE case_id = 'case-007'"))

    _refused_before_policy(session_factory, release_service, bundle.bundle_id, monkeypatch, "case_outcomes.persisted")


def test_a_rewritten_row_with_a_recomputed_row_hash_is_refused_by_the_digest(session_factory, monkeypatch):
    release_service, bundle = _snapshot(session_factory, "v4-rehash")
    with session_factory() as session:
        row = session.query(PersistedCaseOutcome).filter_by(case_id="case-007").one()
        row.outcome = "FAIL"
        row.outcome_rule = "trusted_failure"
        row.reason_codes = ["verification_incorrect"]
        values = {name: getattr(row, name) for name in repositories_module._CASE_OUTCOME_HASHED_FIELDS}
        row.content_hash = repositories_module._case_outcome_hash(values)

    _refused_before_policy(session_factory, release_service, bundle.bundle_id, monkeypatch, "case_outcomes.evidence_verified")


def test_a_deleted_row_is_refused_by_the_digest(session_factory, monkeypatch):
    release_service, bundle = _snapshot(session_factory, "v4-delete")
    with session_factory() as session:
        session.execute(text("DELETE FROM case_outcomes WHERE case_id = 'case-007'"))

    _refused_before_policy(session_factory, release_service, bundle.bundle_id, monkeypatch, "case_outcomes.evidence_verified")


def test_a_later_revision_is_refused_by_the_digest(session_factory, monkeypatch):
    release_service, bundle = _snapshot(session_factory, "v4-revision")
    with session_factory() as session:
        current = session.query(PersistedCaseOutcome).filter_by(case_id="case-007").one()
        from ai_eval_platform.cases.outcomes import CaseOutcome, CaseOutcomeResult, CaseOutcomeRule, CaseReasonCode, Judgment

        CaseOutcomeRepository(session).record(
            evidence_bundle_id=bundle.bundle_id,
            evaluation_run_id=current.evaluation_run_id,
            case_id=current.case_id,
            risk="LOW",
            result=CaseOutcomeResult(CaseOutcome.FAIL, CaseOutcomeRule.TRUSTED_FAILURE, Judgment.NONE, (CaseReasonCode.VERIFICATION_INCORRECT,)),
            judge=None,
            judge_resolved_at=None,
            judge_tenant_id=None,
            details=dict(current.details),
            computed_at=NOW,
        )

    _refused_before_policy(session_factory, release_service, bundle.bundle_id, monkeypatch, "case_outcomes.evidence_verified")


def test_case_outcome_evidence_in_a_bundle_whose_policy_is_not_4_0_0_is_refused(session_factory, monkeypatch):
    seed(session_factory)
    release_service = service(session_factory, _gated_rules())
    execution_id = execute(release_service, _plan(), "v3-unexpected")
    monkeypatch.setattr(
        service_module.ReleaseEvaluationService,
        "_case_outcome_rules_for_snapshot",
        lambda self, rules: rules4().case_outcomes,
        raising=True,
    )
    bundle = release_service.snapshot_evidence(execution_id)
    monkeypatch.undo()

    assert CONTEXT_KEY in bundle.context
    _refused_before_policy(session_factory, release_service, bundle.bundle_id, monkeypatch, "case_outcomes.unexpected_evidence")
