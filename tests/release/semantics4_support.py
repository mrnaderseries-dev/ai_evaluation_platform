from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.plan_executor import AgentAnswer, EvaluationPlanExecutor, production_evaluators
from ai_eval_platform.evaluation.service import ensure_manifests
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.policy.engine import CaseOutcomeRules
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedCaseOutcome,
    PersistedEvidenceBundle,
    PolicyDecision,
    Tenant,
)
from ai_eval_platform.storage.validation_registry import JudgeValidationRegistry

from tests.release.conftest import (
    AGENT_ID,
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_ID,
    DATASET_VERSION_ID,
    with_declared_retrieval_sources,
)
from tests.release.test_statistical_gate_release import _gated_rules, _plan
from tests.storage.test_judge_validation_registry_storage import scenario

UTC = timezone.utc
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
POLICY = "4.0.0-release-test"
TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"
N_CASES = 100
JUDGE_METRIC = "claim_support"


def classification(risk="LOW", reference=True, derivable=False, review="NONE"):
    return {"risk": risk, "reference_available": reference, "derivable": derivable, "review_requirement": review}


def low(_index):
    return classification()


def seed(session_factory, *, n=N_CASES, classify=low, tenant_id=None):
    with session_factory() as session:
        if tenant_id is not None:
            for tenant in (TENANT, OTHER_TENANT):
                session.add(Tenant(tenant_id=tenant, name=tenant, slug=tenant))
            session.flush()
        session.add(Agent(agent_id=AGENT_ID, name="Agent One", tenant_id=tenant_id))
        for version in (BASELINE_VERSION, CANDIDATE_VERSION):
            session.add(AgentVersion(agent_version_id=version, agent_id=AGENT_ID, version=version, tenant_id=tenant_id))
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set", tenant_id=tenant_id))
        session.add(
            DatasetVersion(dataset_version_id=DATASET_VERSION_ID, dataset_id=DATASET_ID, version="1", case_count=n, tenant_id=tenant_id)
        )
        for index in range(1, n + 1):
            label = classify(index)
            session.add(
                EvaluationCase(
                    case_id=f"case-{index:03d}",
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=f"q{index}",
                    question=f"What is {index} + {index}?",
                    expected_answer=str(2 * index),
                    metadata_json={} if label is None else {"case_classification": label},
                    tenant_id=tenant_id,
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)


class Invoker:
    def __init__(self, wrong=()):
        self.wrong = frozenset(wrong)

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        index = int(question.split()[2])
        content = "wrong" if (agent_version_id, index) in self.wrong else str(2 * index)
        return AgentAnswer(
            content=content,
            latency_ms=100,
            model_name="stub-model",
            model_version="1",
            model_provider="stub",
            input_tokens=1,
            output_tokens=1,
            context_resources=("doc-1", "doc-2"),
            context_contents=(f"The answer is {content}.", "Unrelated text."),
            citations=("doc-1",),
        )


class JudgeModel:
    model = "fake-judge"
    provider_host = "judge.invalid"

    def __init__(self, verdict="SUPPORTED"):
        self.verdict = verdict

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        if prompt.startswith("You check each CLAIM"):
            quote = "" if self.verdict == "NOT_SUPPORTED" else "The answer is"
            return json.dumps({"c1": {"reason": "Checked against the context.", "quote": quote, "verdict": self.verdict}})
        return "1.0"


def evaluators(model=None):
    return with_declared_retrieval_sources(production_evaluators(chat_model=model or JudgeModel()))


def judge_manifest_hash(model=None):
    return next(evaluator for evaluator in evaluators(model) if evaluator.metric_name == JUDGE_METRIC).manifest.manifest_hash


def coverage(high=1.0, medium=1.0, low=1.0):
    return CaseOutcomeRules(min_resolved_coverage_high=high, min_resolved_coverage_medium=medium, min_resolved_coverage_low=low)


def rules4(**minimums):
    return _gated_rules(policy_version=POLICY, case_outcomes=coverage(**minimums))


def with_judge(plan):
    first, *rest = plan.requirements
    widened = first.model_copy(update={"required_metrics": (*first.required_metrics, JUDGE_METRIC)})
    return plan.model_copy(update={"requirements": (widened, *rest)})


def plan4(judge=False):
    plan = _plan(POLICY)
    return with_judge(plan) if judge else plan


def service(session_factory, rules, *, wrong=(), model=None, clock=None):
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(invoker=Invoker(wrong), evaluators=evaluators(model)),
        rules=rules,
        clock=clock or (lambda: NOW),
    )


def candidate_wrong(*indexes):
    return {(CANDIDATE_VERSION, index) for index in indexes}


def execute(release_service, plan, key, *, tenant_id=None):
    plan_row = release_service.persist_plan(plan, tenant_id=tenant_id)
    execution = release_service.execute_plan(plan_row.plan_id, idempotency_key=key)
    release_service.assert_completion_barrier(execution.execution_id)
    return execution.execution_id


def release(release_service, plan, key, *, tenant_id=None):
    if tenant_id is None:
        execution_id = execute(release_service, plan, key)
        bundle = release_service.snapshot_evidence(execution_id)
        return bundle, release_service.decide(bundle.bundle_id)
    trigger = ApiTriggerService(
        session_factory=release_service._session_factory,
        invoker=Invoker(),
        evaluators=evaluators(),
        rules=release_service.rules,
    )
    start = trigger.begin(plan.model_copy(update={"plan_id": f"{plan.plan_id}-{key}"}), tenant_id=tenant_id)
    result = release_service.resume_execution(start.execution_id)
    with release_service._session_factory() as session:
        bundle = session.get(PersistedEvidenceBundle, result.bundle_id)
    return bundle, result


def count(session_factory, model):
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def case_rows(session_factory, bundle_id=None):
    with session_factory() as session:
        statement = select(PersistedCaseOutcome).order_by(PersistedCaseOutcome.case_id, PersistedCaseOutcome.revision)
        if bundle_id is not None:
            statement = statement.where(PersistedCaseOutcome.evidence_bundle_id == bundle_id)
        return list(session.scalars(statement))


def decision_row(session_factory, decision_id):
    with session_factory() as session:
        return session.get(PolicyDecision, decision_id)


def register_validated_judge(session_factory, manifest_hash, *, tenant_id=TENANT, level="LOW", binding_kind="PINNED_PROVIDER_REVISION"):
    item_set, label_set, risk, receipts = scenario(level=level)
    registered_at = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    created = datetime(2026, 12, 3, 1, 0, tzinfo=UTC)
    with session_factory() as session:
        ensure_manifests(session, [next(e for e in evaluators() if e.metric_name == JUDGE_METRIC).manifest])
        registry = JudgeValidationRegistry(session)
        registry.add_item_set(item_set, tenant_id=tenant_id, created_at=registered_at)
        study = registry.register_study(
            tenant_id=tenant_id,
            study_kind="CONFIRMATORY",
            manifest_hash=manifest_hash,
            metric_name=JUDGE_METRIC,
            item_set=item_set,
            risk_assignment=risk,
            model_binding_kind=binding_kind,
            model_binding_reference="provider-model@2026-11-30",
            tuning_content_hashes=["0" * 64],
            provenance_attestation="The tuning list is complete to the operator's knowledge.",
            registered_by="operator-1",
            registered_at=registered_at,
        )
        registry.record_exposure(
            study_id=study.study_id,
            tenant_id=tenant_id,
            judge_outputs_content_hash="e" * 64,
            unresolved_error_count=0,
            seen_at=datetime(2026, 12, 2, 9, 0, tzinfo=UTC),
        )
        label_row = registry.add_label_set(label_set, tenant_id=tenant_id, created_at=created)
        view = registry.append_record(
            study_id=study.study_id,
            tenant_id=tenant_id,
            record_type="VALIDATION",
            risk_level=level,
            label_set_id=label_row.label_set_id,
            receipts=receipts,
            resolved_judge_error_count=0,
            valid_from=datetime(2026, 12, 3, 0, 0, tzinfo=UTC),
            valid_until=datetime(2026, 12, 3, 0, 0, tzinfo=UTC) + timedelta(days=90),
            recorded_by="operator-1",
            created_at=created,
            reason=None,
        )
        return view


def revoke(session_factory, record_id, *, tenant_id=TENANT):
    with session_factory() as session:
        return JudgeValidationRegistry(session).revoke(
            record_id=record_id, tenant_id=tenant_id, reason="judge withdrawn", recorded_by="operator-1", created_at=NOW
        )
