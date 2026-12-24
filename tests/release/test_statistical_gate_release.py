from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.policy.rule_catalog import PolicyOutcome, PolicyRuleId
from ai_eval_platform.policy.statistical_gate import StatisticalGateRules
from ai_eval_platform.release import statistical_gate as gate_module
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.release.matrix import CompletionBarrierError
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.release.statistical_gate import (
    CONTEXT_HASH_KEY,
    CONTEXT_KEY,
    StatisticalGateReport,
    assemble_statistical_gate_report,
)
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedEvaluationMatrix,
    PolicyDecision,
    StatisticalGateEvidenceRecord,
)
from ai_eval_platform.storage.repositories import PersistedPlanExecutionRepository

from tests.release.conftest import (
    AGENT_ID,
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_ID,
    DATASET_VERSION_ID,
    build_plan,
)

N_CASES = 100


def _gated_rules(**overrides):
    payload = dict(
        policy_version="3.0.0-gate-test",
        statistical_gate=StatisticalGateRules(
            gating_metrics=frozenset({"exact_match"}),
            margins={"exact_match": 0.05},
            alpha=0.05,
            statistically_ungated_metrics=frozenset({"citation", "groundedness", "retrieval"}),
        ),
    )
    payload.update(overrides)
    return PolicyRules(**payload)


def _seed(session_factory, n_cases):
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Agent One"))
        for version in (BASELINE_VERSION, CANDIDATE_VERSION):
            session.add(AgentVersion(agent_version_id=version, agent_id=AGENT_ID, version=version))
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set"))
        session.add(DatasetVersion(dataset_version_id=DATASET_VERSION_ID, dataset_id=DATASET_ID, version="1", case_count=n_cases))
        for index in range(1, n_cases + 1):
            session.add(
                EvaluationCase(
                    case_id=f"case-{index:03d}",
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=f"q{index}",
                    question=f"What is {index} + {index}?",
                    expected_answer=str(2 * index),
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)


@pytest.fixture()
def seeded_100(session_factory):
    _seed(session_factory, N_CASES)
    return True


@pytest.fixture()
def seeded_10(session_factory):
    _seed(session_factory, 10)
    return True


def _plan(version="3.0.0-gate-test"):
    return build_plan().model_copy(update={"policy_version": version})


def _wrong(count):
    return {f"q{index}": "wrong" for index in range(1, count + 1)}


def _service(session_factory, rules, candidate_wrong=0):
    answers = {CANDIDATE_VERSION: _wrong(candidate_wrong)} if candidate_wrong else {}
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=answers),
        rules=rules,
    )


def _count(session_factory, model):
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _decision(session_factory, decision_id):
    with session_factory() as session:
        return session.get(PolicyDecision, decision_id)


def _bundle_context(service, result):
    return dict(service.snapshot_from_bundle(result.bundle_id).context)


def _gate_metric(details, name="exact_match"):
    return next(m for m in details["statistical_gate"]["metrics"] if m["metric_name"] == name)


def test_an_unchanged_candidate_is_allowed_end_to_end(session_factory, seeded_100):
    service = _service(session_factory, _gated_rules())
    result = service.run(_plan(), idempotency_key="gate-allowed")

    assert result.outcome is PolicyOutcome.ALLOWED
    assert result.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert result.decision_semantics_version == "3.0.0"
    decision = _decision(session_factory, result.decision_id)
    assert decision.decision_semantics_version == "3.0.0"
    metric = _gate_metric(decision.details)
    assert metric["status"] == "NON_INFERIOR"
    assert metric["n_pairs"] == N_CASES
    assert (metric["baseline_only"], metric["candidate_only"]) == (0, 0)
    assert decision.details["statistical_gate"]["descriptive"]["pass_rate_role"] == "descriptive"
    assert _count(session_factory, StatisticalGateEvidenceRecord) == 1


def test_a_meaningful_regression_is_blocked_end_to_end(session_factory, seeded_100):
    service = _service(session_factory, _gated_rules(), candidate_wrong=30)
    result = service.run(_plan(), idempotency_key="gate-blocked")

    assert result.outcome is PolicyOutcome.BLOCKED
    assert result.rule_id is PolicyRuleId.METRIC_MEANINGFUL_REGRESSION
    metric = _gate_metric(_decision(session_factory, result.decision_id).details)
    assert metric["status"] == "MEANINGFUL_REGRESSION"
    assert (metric["baseline_only"], metric["candidate_only"]) == (30, 0)
    assert metric["regression_detected"] is True


def test_an_underpowered_comparison_is_inconclusive_end_to_end(session_factory, seeded_100):
    service = _service(session_factory, _gated_rules(review_on_candidate_case_failure=False), candidate_wrong=3)
    result = service.run(_plan(), idempotency_key="gate-underpowered")

    assert result.outcome is PolicyOutcome.INCONCLUSIVE
    assert result.rule_id is PolicyRuleId.METRIC_NONINFERIORITY_NOT_SHOWN
    metric = _gate_metric(_decision(session_factory, result.decision_id).details)
    assert metric["status"] == "UNDERPOWERED"


def test_too_few_pairs_is_inconclusive_and_unmeasurable(session_factory, seeded_10):
    service = _service(session_factory, _gated_rules())
    result = service.run(_plan(), idempotency_key="gate-small")

    assert result.outcome is PolicyOutcome.INCONCLUSIVE
    assert result.rule_id is PolicyRuleId.METRIC_COMPARISON_UNMEASURABLE
    metric = _gate_metric(_decision(session_factory, result.decision_id).details)
    assert metric["status"] == "UNMEASURABLE"
    assert metric["reasons"] == ["effective_pairs_below_minimum"]


def test_failed_candidate_cases_are_review_when_the_gate_is_only_underpowered(session_factory, seeded_100):
    service = _service(session_factory, _gated_rules(), candidate_wrong=3)
    result = service.run(_plan(), idempotency_key="gate-review")

    assert result.outcome is PolicyOutcome.REVIEW
    assert result.rule_id is PolicyRuleId.CANDIDATE_CASE_FAILURES


def test_the_bundle_hash_covers_the_gate_evidence(session_factory, seeded_100):
    service = _service(session_factory, _gated_rules())
    result = service.run(_plan(), idempotency_key="gate-bundle")
    context = _bundle_context(service, result)
    report = StatisticalGateReport.model_validate(context[CONTEXT_KEY])

    assert context[CONTEXT_HASH_KEY] == report.content_hash
    with session_factory() as session:
        record = session.scalar(select(StatisticalGateEvidenceRecord))
        assert record.content_hash == report.content_hash
        assert record.execution_id == result.execution_id
        assert record.policy_version == "3.0.0-gate-test"
    assert report.holm_family == ("exact_match",)
    assert report.metrics[0].unpaired_by_reason == {}
    assert report.metrics[0].engine_kinds == ("deterministic",)


def test_a_tampered_persisted_report_is_refused(session_factory, seeded_100):
    service = _service(session_factory, _gated_rules())
    result = service.run(_plan(), idempotency_key="gate-tamper")
    with session_factory() as session:
        record = session.scalar(select(StatisticalGateEvidenceRecord))
        report = dict(record.report)
        report["descriptive"] = {"pass_rate_role": "tampered"}
        record.report = report

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert "statistical_gate.persisted" in excinfo.value.unmet_requirements


def test_a_rehashed_tampered_report_is_refused(session_factory, seeded_100):
    service = _service(session_factory, _gated_rules())
    result = service.run(_plan(), idempotency_key="gate-tamper-rehash")
    with session_factory() as session:
        record = session.scalar(select(StatisticalGateEvidenceRecord))
        report = dict(record.report)
        report["descriptive"] = {"pass_rate_role": "tampered"}
        record.report = report
        record.content_hash = content_hash(report)

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert "statistical_gate.persisted" in excinfo.value.unmet_requirements


def test_a_missing_persisted_report_is_refused(session_factory, seeded_100):
    service = _service(session_factory, _gated_rules())
    result = service.run(_plan(), idempotency_key="gate-missing")
    with session_factory() as session:
        session.delete(session.scalar(select(StatisticalGateEvidenceRecord)))

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert "statistical_gate.persisted" in excinfo.value.unmet_requirements


def test_a_retry_gives_the_same_decision_bundle_and_hash(session_factory, seeded_100):
    service = _service(session_factory, _gated_rules())
    plan = _plan()
    first = service.run(plan, idempotency_key="gate-retry")
    second = service.run(plan, idempotency_key="gate-retry")
    again = service.decide(first.bundle_id)

    assert (second.decision_id, second.bundle_id, second.outcome) == (first.decision_id, first.bundle_id, first.outcome)
    assert again.decision_id == first.decision_id
    assert _bundle_context(service, first)[CONTEXT_HASH_KEY] == _bundle_context(service, second)[CONTEXT_HASH_KEY]
    assert _count(session_factory, StatisticalGateEvidenceRecord) == 1


def test_recomputing_the_report_gives_the_same_hash(session_factory, seeded_100):
    rules = _gated_rules()
    service = _service(session_factory, rules)
    plan = _plan()
    result = service.run(plan, idempotency_key="gate-recompute")
    stored = StatisticalGateReport.model_validate(_bundle_context(service, result)[CONTEXT_KEY])
    with session_factory() as session:
        execution = PersistedPlanExecutionRepository(session).get_required(result.execution_id)
        matrix = session.scalar(select(PersistedEvaluationMatrix).where(PersistedEvaluationMatrix.execution_id == result.execution_id))
        recomputed = assemble_statistical_gate_report(
            session,
            execution_id=result.execution_id,
            plan=plan,
            rules=rules,
            policy_content_hash=matrix.policy_content_hash,
            evaluation_run_ids=tuple(execution.evaluation_run_ids),
            release_critical_metrics=stored.holm_family,
        )

    assert recomputed.content_hash == stored.content_hash


def test_a_gate_computation_failure_produces_no_decision(session_factory, seeded_100, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("numeric failure")

    monkeypatch.setattr(gate_module, "classify_gate", explode)
    service = _service(session_factory, _gated_rules())

    with pytest.raises(Exception):
        service.run(_plan(), idempotency_key="gate-failure")

    assert _count(session_factory, PolicyDecision) == 0
    assert _count(session_factory, StatisticalGateEvidenceRecord) == 0


def test_unpaired_cases_are_accounted_by_reason_and_make_the_metric_unmeasurable(session_factory, seeded_100):
    rules = _gated_rules()
    service = _service(session_factory, rules)
    plan = _plan()
    result = service.run(plan, idempotency_key="gate-unpaired-base")
    with session_factory() as session:
        execution = PersistedPlanExecutionRepository(session).get_required(result.execution_id)
        matrix = session.scalar(select(PersistedEvaluationMatrix).where(PersistedEvaluationMatrix.execution_id == result.execution_id))
        from ai_eval_platform.storage.models import EvaluationResult, EvaluationRun

        candidate_run = session.scalar(
            select(EvaluationRun).where(
                EvaluationRun.evaluation_run_id.in_(list(execution.evaluation_run_ids)),
                EvaluationRun.agent_version_id == CANDIDATE_VERSION,
            )
        )
        for row in session.scalars(
            select(EvaluationResult).where(
                EvaluationResult.evaluation_run_id == candidate_run.evaluation_run_id,
                EvaluationResult.metric_name == "exact_match",
                EvaluationResult.case_id.in_(["case-001", "case-002"]),
            )
        ):
            session.delete(row)
        session.flush()
        report = assemble_statistical_gate_report(
            session,
            execution_id=result.execution_id,
            plan=plan,
            rules=rules,
            policy_content_hash=matrix.policy_content_hash,
            evaluation_run_ids=tuple(execution.evaluation_run_ids),
            release_critical_metrics=("exact_match",),
        )
        session.rollback()

    metric = report.metrics[0]
    assert metric.unpaired_by_reason == {"candidate_missing": 2}
    assert metric.paired_cases == N_CASES - 2
    assert report.evidence.metrics[0].status == "UNMEASURABLE"
    assert "unpaired_fraction_above_maximum" in report.evidence.metrics[0].reasons


def test_an_evaluator_identity_mismatch_is_unmeasurable(session_factory, seeded_100):
    rules = _gated_rules()
    service = _service(session_factory, rules)
    plan = _plan()
    result = service.run(plan, idempotency_key="gate-identity")
    with session_factory() as session:
        from ai_eval_platform.storage.models import EvaluationResult, EvaluationRun, EvaluatorManifestRecord

        execution = PersistedPlanExecutionRepository(session).get_required(result.execution_id)
        matrix = session.scalar(select(PersistedEvaluationMatrix).where(PersistedEvaluationMatrix.execution_id == result.execution_id))
        candidate_run = session.scalar(
            select(EvaluationRun).where(
                EvaluationRun.evaluation_run_id.in_(list(execution.evaluation_run_ids)),
                EvaluationRun.agent_version_id == CANDIDATE_VERSION,
            )
        )
        rows = list(session.scalars(select(EvaluationResult).where(EvaluationResult.evaluation_run_id == candidate_run.evaluation_run_id, EvaluationResult.metric_name == "exact_match")))
        original = session.get(EvaluatorManifestRecord, rows[0].evaluator_manifest_hash)
        payload = dict(original.payload)
        payload["implementation_version"] = payload["implementation_version"] + "-changed"
        changed = content_hash(payload)
        session.add(EvaluatorManifestRecord(manifest_hash=changed, metric_name="exact_match", implementation_version=payload["implementation_version"], payload=payload))
        session.flush()
        for row in rows:
            row.evaluator_manifest_hash = changed
        session.flush()
        report = assemble_statistical_gate_report(
            session,
            execution_id=result.execution_id,
            plan=plan,
            rules=rules,
            policy_content_hash=matrix.policy_content_hash,
            evaluation_run_ids=tuple(execution.evaluation_run_ids),
            release_critical_metrics=("exact_match",),
        )
        session.rollback()

    assert report.evidence.metrics[0].status == "UNMEASURABLE"
    assert "evaluator_identity_mismatch" in report.evidence.metrics[0].reasons


def _judge_rules():
    return PolicyRules(
        policy_version="3.0.0-gate-judge",
        statistical_gate=StatisticalGateRules(
            gating_metrics=frozenset({"exact_match", "groundedness"}),
            margins={"exact_match": 0.05, "groundedness": 0.05},
            alpha=0.05,
            statistically_ungated_metrics=frozenset({"citation", "retrieval"}),
        ),
    )


def test_a_gated_metric_with_an_undeclared_evaluator_is_unmeasurable_end_to_end(session_factory, seeded_100):
    service = _service(session_factory, _judge_rules())
    result = service.run(_plan("3.0.0-gate-judge"), idempotency_key="gate-judge")

    assert result.outcome is PolicyOutcome.INCONCLUSIVE
    assert result.rule_id is PolicyRuleId.METRIC_COMPARISON_UNMEASURABLE
    details = _decision(session_factory, result.decision_id).details
    assert _gate_metric(details, "groundedness")["status"] == "UNMEASURABLE"
    assert "evaluator_undeclared" in _gate_metric(details, "groundedness")["reasons"]
    assert _gate_metric(details, "exact_match")["status"] == "NON_INFERIOR"


def test_a_gated_llm_judge_metric_is_unmeasurable(session_factory, seeded_100):
    rules = _judge_rules()
    service = _service(session_factory, rules)
    plan = _plan("3.0.0-gate-judge")
    result = service.run(plan, idempotency_key="gate-judge-declared")
    with session_factory() as session:
        from ai_eval_platform.storage.models import EvaluationResult, EvaluatorManifestRecord

        execution = PersistedPlanExecutionRepository(session).get_required(result.execution_id)
        matrix = session.scalar(select(PersistedEvaluationMatrix).where(PersistedEvaluationMatrix.execution_id == result.execution_id))
        payload = {
            "manifest_schema_version": "evaluator-manifest/1",
            "metric_name": "groundedness",
            "implementation_version": "test-llm-judge",
            "engine_kind": "llm_judge",
            "output_schema_version": "1",
        }
        judge_hash = content_hash(payload)
        session.add(EvaluatorManifestRecord(manifest_hash=judge_hash, metric_name="groundedness", implementation_version="test-llm-judge", payload=payload))
        session.flush()
        for row in session.scalars(
            select(EvaluationResult).where(
                EvaluationResult.evaluation_run_id.in_(list(execution.evaluation_run_ids)),
                EvaluationResult.metric_name == "groundedness",
            )
        ):
            row.evaluator_manifest_hash = judge_hash
        session.flush()
        report = assemble_statistical_gate_report(
            session,
            execution_id=result.execution_id,
            plan=plan,
            rules=rules,
            policy_content_hash=matrix.policy_content_hash,
            evaluation_run_ids=tuple(execution.evaluation_run_ids),
            release_critical_metrics=("exact_match", "groundedness"),
        )
        session.rollback()

    groundedness = next(m for m in report.evidence.metrics if m.metric_name == "groundedness")
    assert groundedness.status == "UNMEASURABLE"
    assert groundedness.reasons == ("judge_not_validated",)
    assert report.metrics[1].engine_kinds == ("llm_judge",)


def test_a_gating_metric_the_plan_does_not_declare_blocks_as_configuration_error(session_factory, seeded_100):
    rules = PolicyRules(
        policy_version="3.0.0-gate-undeclared",
        statistical_gate=StatisticalGateRules(
            gating_metrics=frozenset({"exact_match", "tool_usage"}),
            margins={"exact_match": 0.05, "tool_usage": 0.05},
            alpha=0.05,
        ),
    )
    service = _service(session_factory, rules)
    result = service.run(_plan("3.0.0-gate-undeclared"), idempotency_key="gate-undeclared")

    assert result.outcome is PolicyOutcome.BLOCKED
    assert result.rule_id is PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID


def test_an_ungated_release_is_unchanged(session_factory, seeded_100):
    service = ReleaseEvaluationService(session_factory=session_factory, executor=FixtureAgentExecutor(answers={}))
    result = service.run(build_plan(), idempotency_key="ungated")

    assert result.decision_semantics_version == "2.0.0"
    assert result.outcome is PolicyOutcome.ALLOWED
    context = _bundle_context(service, result)
    assert CONTEXT_KEY not in context and CONTEXT_HASH_KEY not in context
    assert "statistical_gate" not in _decision(session_factory, result.decision_id).details
    assert _count(session_factory, StatisticalGateEvidenceRecord) == 0
