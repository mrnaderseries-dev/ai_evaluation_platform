"""Phase 1 vertical-slice tests.

Covers the nine scenarios required by the brief plus the two structural
guarantees the slice depends on (bundle immutability, snapshot tamper
detection). Every assertion is on persisted state or on a raised error, never
merely on a function existing.
"""

from __future__ import annotations

import json
import logging

import pytest
from sqlalchemy import func, select

from ai_eval_platform.policy.engine import (
    DEFAULT_RULES,
    ExecutionStatus,
    PolicyOutcome,
    PolicySubject,
    evaluate_release_policy,
)
from ai_eval_platform.release import (
    ReleaseEvaluationService,
    ReleaseExecutionError,
    ReleasePersistenceError,
    SnapshotValidationError,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import (
    EvaluationResult,
    EvaluationRun,
    PersistedEvaluationPlan,
    PersistedEvidenceBundle,
    PersistedPlanExecution,
    PolicyDecision,
    new_id,
)

from tests.release.conftest import (
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_service(session_factory, *, answers=None, executor=None, rules=None):
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=executor
        or FixtureAgentExecutor(answers=answers or {}),
        **({"rules": rules} if rules is not None else {}),
    )


def count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def correct_answers():
    return {
        BASELINE_VERSION: {"q1": "4", "q2": "6"},
        CANDIDATE_VERSION: {"q1": "4", "q2": "6"},
    }


class ExplodingExecutor:
    """Fails during execution, after the execution row is recorded."""

    def execute(self, *, plan, execution_id, session_factory):
        raise RuntimeError("agent runtime crashed mid-plan")


class CandidateOnlyExecutor(FixtureAgentExecutor):
    """Runs only the candidate version, so baseline evidence is missing."""

    @staticmethod
    def _versions_for(plan):
        return [plan.to_agent_version_id]


class PersistenceFailingBundleRepo:
    """Wraps a repository class and makes ``create`` fail."""

    def __init__(self, monkeypatch, module):
        self.calls = 0
        original = module.PersistedEvidenceBundleRepository

        class Boom(original):
            def create(inner_self, bundle):
                self.calls += 1
                raise RuntimeError("simulated bundle write failure")

        monkeypatch.setattr(module, "PersistedEvidenceBundleRepository", Boom)


# ---------------------------------------------------------------------------
# Scenario 1 — a valid change produces plan, execution, bundle and decision
# ---------------------------------------------------------------------------


def test_valid_change_produces_plan_execution_bundle_and_decision(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())

    result = service.run(plan, idempotency_key="run-1")

    assert result.outcome == PolicyOutcome.ALLOWED.value
    assert count(session_factory, PersistedEvaluationPlan) == 1
    assert count(session_factory, PersistedPlanExecution) == 1
    assert count(session_factory, PersistedEvidenceBundle) == 1
    assert count(session_factory, PolicyDecision) == 1

    with session_factory() as session:
        decision = session.get(PolicyDecision, result.decision_id)
        bundle = session.get(PersistedEvidenceBundle, result.bundle_id)
        execution = session.get(PersistedPlanExecution, result.execution_id)
        plan_row = session.get(PersistedEvaluationPlan, result.plan_id)

        assert decision is not None
        assert decision.plan_id == result.plan_id
        assert decision.evidence_bundle_id == result.bundle_id
        assert decision.run_id is None  # a release decision is not a run decision
        assert decision.outcome == "allowed"

        assert bundle.plan_id == result.plan_id
        assert bundle.execution_id == result.execution_id
        assert bundle.candidate_version_id == CANDIDATE_VERSION
        assert bundle.baseline_version_id == BASELINE_VERSION

        assert execution.status == "completed"
        assert len(execution.evaluation_run_ids) == 2
        assert plan_row.status == "executed"

    # Both versions were really evaluated against the dataset from the plan.
    with session_factory() as session:
        runs = list(session.scalars(select(EvaluationRun)))
        assert {r.agent_version_id for r in runs} == {
            BASELINE_VERSION,
            CANDIDATE_VERSION,
        }
        assert {r.dataset_version_id for r in runs} == {DATASET_VERSION_ID}
        assert all(r.status == "completed" for r in runs)


# ---------------------------------------------------------------------------
# Scenario 2 — missing required evidence cannot result in allow
# ---------------------------------------------------------------------------


def test_missing_baseline_evidence_cannot_be_treated_as_a_pass(
    session_factory, seeded
):
    """Only the candidate runs, so there is no baseline to compare against."""
    plan = build_plan()
    service = make_service(
        session_factory, executor=CandidateOnlyExecutor(answers=correct_answers())
    )

    execution = service.execute_plan(
        service.persist_plan(plan).plan_id, idempotency_key="run-2"
    )

    # The execution itself succeeded — it just cannot support a decision.
    assert execution.status == "completed"

    # The snapshot stage rejects the execution before any bundle exists, with
    # the evidence validation status produced by validate_evidence_scope.
    with pytest.raises(
        SnapshotValidationError, match=r"evidence validation status is 'invalid'"
    ):
        service.snapshot_evidence(execution.execution_id)

    # Only the candidate ran, so the invalidity is the missing baseline.
    with session_factory() as session:
        runs = list(session.scalars(select(EvaluationRun)))
        assert {run.agent_version_id for run in runs} == {CANDIDATE_VERSION}

    assert count(session_factory, PolicyDecision) == 0
    assert count(session_factory, PersistedEvidenceBundle) == 0


def test_policy_blocks_when_baseline_evidence_count_is_zero():
    """Direct check on the rule that guards the same condition."""
    subject = PolicySubject(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id=CANDIDATE_VERSION,
        baseline_version_id=BASELINE_VERSION,
        total_cases=5,
        passed_cases=4,
        failed_cases=0,
        candidate_evidence_count=4,
        baseline_evidence_count=0,
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
    )

    evaluation = evaluate_release_policy(subject, 1.0, None)

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id == "missing_required_evidence"
    assert "evidence.baseline" in evaluation.missing_requirements


# ---------------------------------------------------------------------------
# Scenario 3 — a failed execution cannot result in allow
# ---------------------------------------------------------------------------


class _BrokenSessionFactory:

    def __call__(self):
        raise RuntimeError("database unavailable while recording failure")


def test_failure_recording_error_is_logged_not_swallowed(caplog):
    service = ReleaseEvaluationService(
        session_factory=_BrokenSessionFactory(),
        executor=FixtureAgentExecutor(answers={}),
    )

    with caplog.at_level(
        logging.WARNING, logger="ai_eval_platform.release.service"
    ):
        service._mark_execution_failed(
            "exec-1", "plan-1", RuntimeError("agent runtime crashed")
        )

    records = [
        record
        for record in caplog.records
        if record.message == "failed to record execution failure"
    ]

    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].fields == {
        "execution_id": "exec-1",
        "error_type": "RuntimeError",
        "component": "release",
    }


def test_failed_execution_cannot_result_in_allow(session_factory, seeded):
    plan = build_plan()
    service = make_service(session_factory, executor=ExplodingExecutor())

    with pytest.raises(ReleaseExecutionError, match="agent runtime crashed"):
        service.run(plan, idempotency_key="run-3")

    assert count(session_factory, PolicyDecision) == 0
    assert count(session_factory, PersistedEvidenceBundle) == 0

    with session_factory() as session:
        execution = session.scalar(select(PersistedPlanExecution))
        plan_row = session.scalar(select(PersistedEvaluationPlan))

        assert execution is not None
        assert execution.status == "failed"
        assert execution.error_type == "RuntimeError"
        assert execution.completed_at is not None
        assert plan_row.status == "failed"


def test_policy_blocks_when_execution_did_not_complete():
    subject = PolicySubject(
        execution_status=ExecutionStatus.FAILED,
        candidate_version_id=CANDIDATE_VERSION,
        baseline_version_id=BASELINE_VERSION,
        total_cases=5,
        passed_cases=4,
        failed_cases=0,
        candidate_evidence_count=4,
        baseline_evidence_count=4,
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
    )

    evaluation = evaluate_release_policy(subject, 1.0, 1.0)

    assert evaluation.outcome is PolicyOutcome.BLOCKED
    assert evaluation.rule_id == "execution_not_completed"


def test_snapshot_from_a_non_completed_execution_is_refused(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory, executor=ExplodingExecutor())

    persist = service.persist_plan(plan)
    plan_id = persist.plan_id

    # Create a running execution directly: a stage must not consume it.
    from ai_eval_platform.storage.models import PersistedPlanExecution as Row

    with session_factory() as session:
        session.add(
            Row(
                execution_id="exec-running",
                plan_id=plan_id,
                status="running",
                evaluation_run_ids=[],
            )
        )

    with pytest.raises(ReleaseExecutionError, match="evidence may only be derived"):
        service.snapshot_evidence("exec-running")


# ---------------------------------------------------------------------------
# Scenario 4 — dataset/version restrictions remain enforced
# ---------------------------------------------------------------------------


def test_dataset_version_restriction_is_enforced_by_the_plan(
    session_factory, seeded
):
    # Control: the same plan is ready when the real version is permitted, so
    # any block below is attributable to the version restriction alone.
    unrestricted = build_plan()
    assert unrestricted.status == "ready"
    assert unrestricted.selected_dataset_version_ids == (DATASET_VERSION_ID,)

    # Only an unrelated dataset version is permitted by routing.
    plan = build_plan(allowed_version_ids=("some-other-version",))

    assert plan.status == "blocked"
    assert plan.selected_dataset_version_ids == ()
    assert plan.coverage_gaps

    service = make_service(session_factory, answers=correct_answers())

    # The plan is refused before execution starts, so no run can be created.
    with pytest.raises(ReleaseExecutionError, match=r"expected 'ready'"):
        service.run(plan, idempotency_key="run-4")

    assert count(session_factory, PolicyDecision) == 0
    # Nothing was evaluated against the disallowed dataset version.
    assert count(session_factory, EvaluationResult) == 0
    assert count(session_factory, EvaluationRun) == 0


def test_permitted_dataset_version_is_the_one_that_gets_evaluated(
    session_factory, seeded
):
    plan = build_plan(allowed_version_ids=(DATASET_VERSION_ID,))
    service = make_service(session_factory, answers=correct_answers())

    result = service.run(plan, idempotency_key="run-4b")

    assert result.outcome == "allowed"
    with session_factory() as session:
        runs = list(session.scalars(select(EvaluationRun)))
        assert runs
        assert {r.dataset_version_id for r in runs} == {DATASET_VERSION_ID}


# ---------------------------------------------------------------------------
# Scenario 5 — the decision references the correct snapshot and versions
# ---------------------------------------------------------------------------


def test_decision_references_the_exact_snapshot_and_version_context(
    session_factory, seeded
):
    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(plan, idempotency_key="run-5")

    with session_factory() as session:
        decision = session.get(PolicyDecision, result.decision_id)
        bundle = session.get(PersistedEvidenceBundle, result.bundle_id)

        details = decision.details

        assert decision.evidence_bundle_id == result.bundle_id
        assert details["evidence_bundle_content_hash"] == bundle.content_hash
        assert details["policy_content_hash"]  # policy version is identifiable
        assert details["plan_id"] == result.plan_id
        assert details["execution_id"] == result.execution_id
        assert details["candidate_version_id"] == CANDIDATE_VERSION
        assert details["baseline_version_id"] == BASELINE_VERSION

        # Every evidence id in the bundle is cited by the decision.
        bundle_ids = {ref["evidence_id"] for ref in bundle.evidence_refs}
        assert set(details["evidence_ids"]) == bundle_ids

        # The bundle covers both versions and nothing else.
        assert {ref["subject_version_id"] for ref in bundle.evidence_refs} == {
            BASELINE_VERSION,
            CANDIDATE_VERSION,
        }


# ---------------------------------------------------------------------------
# Scenario 6 — duplicate execution requests do not duplicate effects
# ---------------------------------------------------------------------------


def test_duplicate_execution_request_reuses_the_same_execution(session_factory, seeded):
    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())

    first = service.run(plan, idempotency_key="same-key")
    second = service.run(plan, idempotency_key="same-key")

    assert first.execution_id == second.execution_id
    assert first.bundle_id == second.bundle_id
    assert first.decision_id == second.decision_id

    assert count(session_factory, PersistedEvaluationPlan) == 1
    assert count(session_factory, PersistedPlanExecution) == 1
    assert count(session_factory, PersistedEvidenceBundle) == 1
    assert count(session_factory, PolicyDecision) == 1

    # Exactly one evaluation run per version — no second execution happened.
    with session_factory() as session:
        runs = list(session.scalars(select(EvaluationRun)))
        assert len(runs) == 2


def test_persisting_the_same_plan_twice_is_a_no_op(session_factory, seeded):
    plan = build_plan()
    service = make_service(session_factory)

    first = service.persist_plan(plan)
    second = service.persist_plan(plan)

    assert first.plan_id == second.plan_id
    assert count(session_factory, PersistedEvaluationPlan) == 1


# ---------------------------------------------------------------------------
# Scenario 7 — persistence errors are surfaced, never reported as success
# ---------------------------------------------------------------------------


def test_bundle_persistence_failure_is_surfaced(
    session_factory, seeded, monkeypatch
):
    import ai_eval_platform.release.service as service_module

    PersistenceFailingBundleRepo(monkeypatch, service_module)

    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())

    with pytest.raises(ReleasePersistenceError, match="evidence bundle"):
        service.run(plan, idempotency_key="run-7")

    assert count(session_factory, PolicyDecision) == 0
    assert count(session_factory, PersistedEvidenceBundle) == 0


# ---------------------------------------------------------------------------
# Scenario 8 — an historical decision stays traceable to its own evidence
# ---------------------------------------------------------------------------


def test_later_results_do_not_rewrite_an_existing_decision(session_factory, seeded):
    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(plan, idempotency_key="run-8")

    original = service.get_decision(result.decision_id)
    original_ids = list(original.details["evidence_ids"])
    original_bundle = original.evidence_bundle_id

    # Simulate a later analysis appending evidence to the same evaluation run.
    with session_factory() as session:
        run_id = session.scalar(select(EvaluationRun.evaluation_run_id))
        case_id = session.scalar(select(EvaluationResult.case_id))
        session.add(
            EvaluationResult(
                evaluation_result_id=new_id(),
                evaluation_run_id=run_id,
                case_id=case_id,
                run_id=session.scalar(select(EvaluationResult.run_id)),
                metric_name="late_added_metric",
                passed=True,
                score=1.0,
                metrics={},
            )
        )

    reread = service.get_decision(result.decision_id)

    assert reread.evidence_bundle_id == original_bundle
    assert reread.details["evidence_ids"] == original_ids
    assert reread.outcome == original.outcome

    # The snapshot still verifies against its own content hash.
    snapshot = service.snapshot_from_bundle(original_bundle)
    assert snapshot.content_hash == reread.details["evidence_bundle_content_hash"]


def test_tampered_bundle_is_rejected(session_factory, seeded):
    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(plan, idempotency_key="run-8b")

    with session_factory() as session:
        bundle = session.get(PersistedEvidenceBundle, result.bundle_id)
        tampered = [dict(ref) for ref in bundle.evidence_refs]
        tampered[0]["subject_version_id"] = "attacker-version"
        bundle.evidence_refs = tampered

    with pytest.raises((SnapshotValidationError, ValueError)):
        service.snapshot_from_bundle(result.bundle_id)


# ---------------------------------------------------------------------------
# Scenario 9 — outcomes are deterministic for identical inputs
# ---------------------------------------------------------------------------


def test_policy_evaluation_is_deterministic():
    subject = PolicySubject(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id=CANDIDATE_VERSION,
        baseline_version_id=BASELINE_VERSION,
        total_cases=5,
        passed_cases=3,
        failed_cases=1,
        candidate_evidence_count=4,
        baseline_evidence_count=4,
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
    )

    first = evaluate_release_policy(subject, 0.75, 0.75)
    second = evaluate_release_policy(subject, 0.75, 0.75)

    assert first == second
    assert first.outcome is PolicyOutcome.REVIEW
    assert first.rule_id == "candidate_case_failures"


def test_two_identical_runs_produce_the_same_outcome_and_reasons(
    engine, session_factory, seeded
):
    plan = build_plan()
    first = make_service(session_factory, answers=correct_answers()).run(
        plan, idempotency_key="det-1"
    )
    second = make_service(session_factory, answers=correct_answers()).run(
        plan, idempotency_key="det-2"
    )

    # Same plan identity (deterministic planner) ...
    assert first.plan_id == second.plan_id
    # ... and the same verdict, rule and reasons for identical inputs.
    assert first.outcome == second.outcome
    assert first.rule_id == second.rule_id
    assert first.reasons == second.reasons


# ---------------------------------------------------------------------------
# Regression behaviour
# ---------------------------------------------------------------------------


def test_pass_rate_regression_blocks_the_release(session_factory, seeded):
    answers = {
        BASELINE_VERSION: {"q1": "4", "q2": "6"},
        CANDIDATE_VERSION: {"q1": "4", "q2": "wrong"},
    }
    plan = build_plan()
    service = make_service(session_factory, answers=answers)

    result = service.run(plan, idempotency_key="reg-1")

    assert result.outcome == "blocked"
    assert result.rule_id == "pass_rate_regression"


def test_candidate_failures_without_regression_require_review(session_factory, seeded):
    answers = {
        BASELINE_VERSION: {"q1": "4", "q2": "wrong"},
        CANDIDATE_VERSION: {"q1": "4", "q2": "wrong"},
    }
    plan = build_plan()
    service = make_service(session_factory, answers=answers)

    result = service.run(plan, idempotency_key="rev-1")

    assert result.outcome == "review"
    assert result.rule_id == "candidate_case_failures"

    with session_factory() as session:
        decision = session.get(PolicyDecision, result.decision_id)
        # A review outcome must be flagged for a human, never auto-approved.
        assert decision.human_review_required is True


# ---------------------------------------------------------------------------
# Policy versioning
# ---------------------------------------------------------------------------


def test_decision_records_the_persisted_policy_version(session_factory, seeded):
    from ai_eval_platform.storage.models import Policy, PolicyVersion

    plan = build_plan()
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(plan, idempotency_key="pol-1")

    with session_factory() as session:
        decision = session.get(PolicyDecision, result.decision_id)
        version = session.get(PolicyVersion, decision.policy_version_id)
        policy = session.get(Policy, version.policy_id)

        assert policy.name == DEFAULT_RULES.policy_name
        assert version.version == DEFAULT_RULES.policy_version
        assert version.content_hash
        assert version.rules["regression_tolerance"] == DEFAULT_RULES.regression_tolerance

    # Running again must not create a second policy version.
    make_service(session_factory, answers=correct_answers()).run(
        plan, idempotency_key="pol-2"
    )

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(PolicyVersion)) == 1
