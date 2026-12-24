"""R10 release demo: scenarios A to H under decision semantics 2.0.0, 3.0.0 and 4.0.0.

Run: ``python -m tools.demo.run [--output DIR] [--seed N] [--per-level N]``.

Everything runs in process on in-memory SQLite. The agent under evaluation is a
scripted in-process agent and every judge is FAKE: no network and no model call.
The output folder is outside the repository; a folder inside it is refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
import tempfile
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import ai_eval_platform.release.service as service_module
from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.plan_executor import AgentAnswer, EvaluationPlanExecutor, production_evaluators
from ai_eval_platform.evaluation.service import ensure_manifests
from ai_eval_platform.memory.models import PersistedMemoryRecord
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService, TriggerNotReady
from ai_eval_platform.planning import (
    AgentDescriptor,
    ChangeDescription,
    ComponentChange,
    DatasetDescriptor,
    EvaluationPlan,
    EvaluationPlanner,
)
from ai_eval_platform.planning.planner import PlanRequest
from ai_eval_platform.planning.strategies import AGENTIC_RAG_REQUIREMENT_METRICS, AgenticRAGStrategy, StrategyRegistry
from ai_eval_platform.policy.engine import PolicyRules, decision_semantics_version_for, evaluate_release_policy, rules_from_environment
from ai_eval_platform.release.judge_labels import UNVALIDATED_JUDGE_DETAILS_KEY
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Base,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedCaseOutcome,
    PolicyDecision,
    Tenant,
)
from ai_eval_platform.storage.validation_registry import JudgeValidationRegistry, JudgeValidationRegistryError
from ai_eval_platform.validation.derivation import JudgeValidationRequest
from ai_eval_platform.validation.external import (
    ExternalLabelSource,
    build_external_label_set,
    external_evidence,
)
from ai_eval_platform.validation.item_set import (
    AnswerOrigin,
    ItemClaim,
    SourceDocument,
    ValidationItem,
    build_item_set,
    build_risk_assignment,
)
from ai_eval_platform.validation.judge_outcomes import JudgeOutcome
from ai_eval_platform.validation.rates import FALSE_ACCEPT_LIMITS, FALSE_REJECT_LIMITS
from ai_eval_platform.validation.strata import JudgeReceipt

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = Path(tempfile.gettempdir()) / "r10-demo"
DEFAULT_SEED = 20261224
DEFAULT_PER_LEVEL = 200
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
TENANT = "demo-tenant"
AGENT_ID = "demo-agent"
BASELINE = "demo-v1"
CANDIDATE = "demo-v2"
DATASET_ID = "demo-dataset"
DATASET_VERSION_ID = "demo-dataset-1"
JUDGE_METRIC = "claim_support"
STATISTICALLY_UNGATED = ["citation", "groundedness", "retrieval"]
GATE = {"gating_metrics": ["exact_match"], "margins": {"exact_match": 0.05}, "alpha": 0.05, "statistically_ungated_metrics": STATISTICALLY_UNGATED}
MINIMA = {"min_resolved_coverage_high": 1.0, "min_resolved_coverage_medium": 0.95, "min_resolved_coverage_low": 0.90}
BASE_ERROR_FRACTION = 0.03
REGRESSION_FRACTION = 0.15
UNCLASSIFIED_FRACTION = 0.10
FAKE_LABEL = "FAKE in-process judge (deterministic, no model call)"
AGENT_LABEL = "scripted in-process agent (deterministic, no model call)"
VERSIONS = ("2.0.0", "3.0.0", "4.0.0")


class FakeJudgeModel:
    model = "FAKE-in-process-judge"
    provider_host = "fake.invalid"

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        if prompt.startswith("You check each CLAIM"):
            return json.dumps({"c1": {"reason": "FAKE judge: always supported.", "quote": "The answer is", "verdict": "SUPPORTED"}})
        return "1.0"


@dataclass(frozen=True)
class DemoCase:
    index: int
    question: str
    answer: str
    risk: str | None


@dataclass(frozen=True)
class Dataset4:
    cases: tuple[DemoCase, ...]


class ScriptedAgent:
    def __init__(self, dataset: Dataset4, wrong: dict[str, frozenset[int]]):
        self._answers = {case.question: case for case in dataset.cases}
        self._wrong = wrong

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        case = self._answers[question]
        content = "wrong" if case.index in self._wrong.get(agent_version_id, frozenset()) else case.answer
        return AgentAnswer(
            content=content,
            latency_ms=100,
            model_name="scripted-agent",
            model_version="1",
            model_provider="in-process",
            input_tokens=1,
            output_tokens=1,
            context_resources=("doc-1", "doc-2"),
            context_contents=(f"The answer is {content}.", "Unrelated text."),
            citations=("doc-1",),
        )


def generate_dataset(seed: int, per_level: int, *, high: int = 0, unclassified: int = 0) -> Dataset4:
    rng = random.Random(seed)
    risks = ["LOW"] * per_level + ["MEDIUM"] * per_level
    rng.shuffle(risks)
    cases = []
    for index, risk in enumerate(risks + ["HIGH"] * high, start=1):
        left, right = rng.randint(100, 999), rng.randint(100, 999)
        cases.append(DemoCase(index, f"Demo case {index}: what is {left} plus {right}?", str(left + right), risk))
    if unclassified:
        chosen = set(random.Random(seed + 1).sample(range(len(cases)), unclassified))
        cases = [DemoCase(c.index, c.question, c.answer, None if position in chosen else c.risk) for position, c in enumerate(cases)]
    return Dataset4(tuple(cases))


def wrong_sets(seed: int, dataset: Dataset4, *, regressed: bool) -> dict[str, frozenset[int]]:
    rng = random.Random(seed + 2)
    indexes = [case.index for case in dataset.cases if case.risk != "HIGH"]
    base = frozenset(rng.sample(indexes, max(1, round(BASE_ERROR_FRACTION * len(indexes)))))
    candidate = base
    if regressed:
        rest = [index for index in indexes if index not in base]
        candidate = base | frozenset(rng.sample(rest, round(REGRESSION_FRACTION * len(indexes))))
    return {BASELINE: base, CANDIDATE: candidate}


def classification(risk: str) -> dict[str, Any]:
    return {"risk": risk, "reference_available": True, "derivable": False, "review_requirement": "NONE"}


def rules_for(version: str) -> PolicyRules:
    if version == "2.0.0":
        return PolicyRules()
    environ = {
        "AI_EVAL_POLICY_VERSION": f"{version}-demo",
        "AI_EVAL_POLICY_STATISTICAL_GATE": json.dumps(GATE),
        "AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE": "false",
    }
    if version == "4.0.0":
        environ["AI_EVAL_POLICY_CASE_OUTCOMES"] = json.dumps(MINIMA)
    return rules_from_environment(environ)


def evaluators():
    return production_evaluators(chat_model=FakeJudgeModel())


def judge_manifest_hash() -> str:
    return next(e for e in evaluators() if e.metric_name == JUDGE_METRIC).manifest.manifest_hash


def build_plan(rules: PolicyRules, *, judge: bool) -> EvaluationPlan:
    covered = frozenset({"answer_correctness", "groundedness", "ranking_quality", "retrieval_latency", "retrieval_recall"})
    plan = EvaluationPlanner(StrategyRegistry([AgenticRAGStrategy()])).plan(
        PlanRequest(
            agent=AgentDescriptor(agent_id=AGENT_ID, agent_type="agentic_rag", capabilities=frozenset({"retrieval", "grounding"})),
            changes=ChangeDescription(
                change_id="demo-change",
                agent_id=AGENT_ID,
                from_agent_version_id=BASELINE,
                to_agent_version_id=CANDIDATE,
                changes=(
                    ComponentChange(
                        component="retriever",
                        change_type="retriever",
                        operation="modified",
                        source="version_diff",
                        before_fingerprint="demo-before",
                        after_fingerprint="demo-after",
                    ),
                ),
                completeness="complete",
            ),
            datasets=[
                DatasetDescriptor(
                    dataset_version_id=DATASET_VERSION_ID,
                    dataset_id=DATASET_ID,
                    capabilities_covered=frozenset({"retrieval", "grounding"}),
                    requirement_types_covered=covered,
                    quality_status="validated",
                    validation_evidence_refs=("demo-evidence",),
                    is_active=True,
                    metrics_covered=frozenset(m for r in covered for m in AGENTIC_RAG_REQUIREMENT_METRICS.get(r, ())),
                )
            ],
        )
    )
    plan = plan.model_copy(update={"policy_version": rules.policy_version})
    if judge:
        first, *rest = plan.requirements
        widened = first.model_copy(update={"required_metrics": (*first.required_metrics, JUDGE_METRIC)})
        plan = plan.model_copy(update={"requirements": (widened, *rest)})
    return plan


@contextmanager
def database() -> Iterator[Callable[[], Any]]:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True, connect_args={"check_same_thread": False}, poolclass=StaticPool)
    if PersistedMemoryRecord.__tablename__ not in Base.metadata.tables:
        raise RuntimeError("the memory evidence table is not registered")
    Base.metadata.create_all(engine)

    @contextmanager
    def factory():
        session = Session(engine, autoflush=False, expire_on_commit=False)
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    try:
        yield factory
    finally:
        engine.dispose()


def seed(sessions, dataset: Dataset4) -> None:
    with sessions() as session:
        session.add(Tenant(tenant_id=TENANT, name=TENANT, slug=TENANT))
        session.flush()
        session.add(Agent(agent_id=AGENT_ID, name="Demo agent", tenant_id=TENANT))
        for version in (BASELINE, CANDIDATE):
            session.add(AgentVersion(agent_version_id=version, agent_id=AGENT_ID, version=version, tenant_id=TENANT))
        session.add(Dataset(dataset_id=DATASET_ID, name="Demo arithmetic set", tenant_id=TENANT))
        session.add(
            DatasetVersion(
                dataset_version_id=DATASET_VERSION_ID, dataset_id=DATASET_ID, version="1", case_count=len(dataset.cases), tenant_id=TENANT
            )
        )
        for case in dataset.cases:
            metadata: dict[str, Any] = {"evaluation_criteria": {"expected_context_sources": ["doc-1", "doc-2"]}}
            if case.risk is not None:
                metadata["case_classification"] = classification(case.risk)
            session.add(
                EvaluationCase(
                    case_id=f"demo-case-{case.index:04d}",
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=f"q{case.index}",
                    question=case.question,
                    expected_answer=case.answer,
                    metadata_json=metadata,
                    tenant_id=TENANT,
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)


@dataclass
class Run:
    scenario: str
    version: str
    path: str
    outcome: str
    rule_id: str
    semantics: str
    summary: dict[str, Any] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)


def _case_summary(sessions) -> dict[str, Any]:
    with sessions() as session:
        rows = list(session.scalars(select(PersistedCaseOutcome)))
    by_risk = Counter(f"{row.risk}:{row.outcome}" for row in rows)
    judge = Counter(row.judge_reason_code for row in rows if row.judge_reason_code is not None)
    return {"case_outcome_rows": len(rows), "case_outcomes_by_risk": dict(sorted(by_risk.items())), "judge_reason_codes": dict(sorted(judge.items()))}


def release(scenario: str, version: str, dataset: Dataset4, wrong, *, judge: bool = False, capture: list | None = None, before=None) -> Run:
    rules = rules_for(version)
    plan = build_plan(rules, judge=judge)
    with database() as sessions:
        seed(sessions, dataset)
        if before is not None:
            before(sessions)
        agent = ScriptedAgent(dataset, wrong)
        service = ReleaseEvaluationService(
            session_factory=sessions,
            executor=EvaluationPlanExecutor(invoker=agent, evaluators=evaluators()),
            rules=rules,
            clock=lambda: NOW,
        )
        trigger = ApiTriggerService(session_factory=sessions, invoker=agent, evaluators=evaluators(), rules=rules)
        original = service_module.evaluate_release_policy

        def recording(subject, candidate_pass_rate, baseline_pass_rate, **kwargs):
            if capture is not None:
                capture.append((subject, candidate_pass_rate, kwargs["rules"]))
            return original(subject, candidate_pass_rate, baseline_pass_rate, **kwargs)

        service_module.evaluate_release_policy = recording
        try:
            try:
                start = trigger.begin(plan, tenant_id=TENANT)
            except TriggerNotReady as exc:
                reason = str(exc).replace(plan.plan_id, "<plan>")
                return Run(scenario, version, "plan admission (no agent call)", "refused", "plan_admission_refused", version, {"refusal": reason}, {"refusal": reason})
            result = service.resume_execution(start.execution_id)
        finally:
            service_module.evaluate_release_policy = original
        with sessions() as session:
            details = dict(session.get(PolicyDecision, result.decision_id).details or {})
        summary = _case_summary(sessions) if version == "4.0.0" else {}
    return Run(scenario, version, "release service", str(result.outcome.value), str(result.rule_id.value), result.decision_semantics_version, summary, details)


def first_release(captured) -> Run:
    subject, candidate_pass_rate, rules = captured
    version = decision_semantics_version_for(rules)
    first = subject.model_copy(
        update={
            "baseline_version_id": None,
            "baseline_metric_measurements": None,
            "baseline_case_measurement_coverage": None,
            "baseline_evidence_count": 0,
        }
    )
    evaluation = evaluate_release_policy(first, candidate_pass_rate, None, rules=rules)
    details = {"rule_id": evaluation.rule_id.value, "outcome": evaluation.outcome.value, "findings": json.loads(json.dumps([f.model_dump(mode="json") for f in evaluation.findings if f.status.value == "matched"]))}
    return Run("A", version, "policy engine only (subject of B without its baseline)", evaluation.outcome.value, evaluation.rule_id.value, version, {}, details)


def _item(index: int) -> ValidationItem:
    text = f"SYNTHETIC demo document {index}. The demo lamp {index} is blue."
    return ValidationItem(
        item_id=f"item-{index:03d}",
        question=f"What colour is demo lamp {index}?",
        source_document=SourceDocument(document_id=f"doc-{index}", content_hash=hashlib.sha256(text.encode()).hexdigest(), text=text),
        answer=f"Demo lamp {index} is blue.",
        answer_origin=AnswerOrigin.REAL_AGENT_OUTPUT,
        claims=(ItemClaim(claim_id="c1", text=f"Demo lamp {index} is blue."),),
    )


def external_judge_record(dataset: Dataset4, wrong) -> list[Run]:
    bad, good = 22, 22
    item_set = build_item_set([_item(index) for index in range(1, bad + good + 1)])
    finals = {(f"item-{index:03d}", "c1"): ("contradicted" if index <= bad else "supported") for index in range(1, bad + good + 1)}
    source = ExternalLabelSource(
        name="SYNTHETIC demo external set (invented, not a real dataset)",
        source_reference="https://example.invalid/r10-demo-synthetic",
        licence="CC0 (synthetic)",
        file_hashes=(("synthetic.json", hashlib.sha256(b"r10-demo-synthetic").hexdigest()),),
        labelling_statement="SYNTHETIC: the demo states that experts labelled it; nobody can check how.",
    )
    external = build_external_label_set(source, item_set, finals)
    risk = build_risk_assignment(item_set, {entry.item_id: "LOW" for entry in item_set.items})
    receipts = tuple(
        JudgeReceipt(f"item-{index:03d}", JudgeOutcome.REJECT if index <= bad else JudgeOutcome.ACCEPT, 0) for index in range(1, bad + good + 1)
    )
    evidence = external_evidence(
        external, risk, receipts, "LOW", study_kind="CONFIRMATORY", confidence_level=0.95,
        false_accept_limits=dict(FALSE_ACCEPT_LIMITS), false_reject_limit=FALSE_REJECT_LIMITS["LOW"],
    )
    registry_steps: dict[str, Any] = {"external_evidence_status": evidence.status, "external_evidence_findings": list(evidence.findings)}

    def register(sessions):
        with sessions() as session:
            ensure_manifests(session, [next(e for e in evaluators() if e.metric_name == JUDGE_METRIC).manifest])
            registry = JudgeValidationRegistry(session)
            registered_at = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
            registry.add_item_set(item_set, tenant_id=TENANT, created_at=registered_at)
            study = registry.register_study(
                tenant_id=TENANT, study_kind="CONFIRMATORY", manifest_hash=judge_manifest_hash(), metric_name=JUDGE_METRIC,
                item_set=item_set, risk_assignment=risk, model_binding_kind="PINNED_PROVIDER_REVISION",
                model_binding_reference="FAKE-in-process-judge@demo", tuning_content_hashes=["0" * 64],
                provenance_attestation="SYNTHETIC demo study.", registered_by="demo-operator", registered_at=registered_at,
            )
            registry_steps["study_registered"] = bool(study.study_id)
            try:
                with session.begin_nested():
                    registry.add_label_set(external, tenant_id=TENANT, created_at=datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc))
                registry_steps["external_label_set_accepted"] = True
            except JudgeValidationRegistryError as exc:
                registry_steps["external_label_set_accepted"] = False
                registry_steps["external_label_set_refusal"] = str(exc)
            decision = registry.resolve(JudgeValidationRequest(judge_manifest_hash(), JUDGE_METRIC, "LOW", TENANT), now=NOW)
            registry_steps["registry_resolution"] = {"validated": decision.validated, "reason_code": str(getattr(decision.reason_code, "value", decision.reason_code))}

    run = release("G", "4.0.0", dataset, wrong, judge=True, before=register)
    run.summary = {**registry_steps, **run.summary}
    return [run]


def _table_row(run: Run) -> dict[str, Any]:
    return {"scenario": run.scenario, "version": run.version, "path": run.path, "outcome": run.outcome, "rule_id": run.rule_id, "decision_semantics_version": run.semantics, **run.summary}


def run_demo(output: Path, *, seed_value: int = DEFAULT_SEED, per_level: int = DEFAULT_PER_LEVEL) -> dict[str, Any]:
    output = Path(output).resolve()
    if output == REPO_ROOT or REPO_ROOT in output.parents:
        raise ValueError("--output must be outside the repository.")
    base = generate_dataset(seed_value, per_level)
    base_wrong = wrong_sets(seed_value, base, regressed=False)
    runs: list[Run] = []
    captured: dict[str, tuple] = {}
    for version in VERSIONS:
        capture: list = []
        runs.append(release("B", version, base, base_wrong, capture=capture))
        captured[version] = capture[-1]
    runs[0:0] = [first_release(captured[version]) for version in VERSIONS]
    regressed = wrong_sets(seed_value, base, regressed=True)
    runs += [release("C", version, base, regressed) for version in VERSIONS]
    with_high = generate_dataset(seed_value, per_level, high=1)
    runs += [release("D", version, with_high, wrong_sets(seed_value, with_high, regressed=False)) for version in VERSIONS]
    runs += [release("E", version, base, base_wrong, judge=True) for version in VERSIONS]
    mixed = generate_dataset(seed_value, per_level, unclassified=max(1, round(UNCLASSIFIED_FRACTION * 2 * per_level)))
    runs += [release("F", version, mixed, wrong_sets(seed_value, mixed, regressed=False)) for version in VERSIONS]
    runs += external_judge_record(base, base_wrong)
    b2 = next(run for run in runs if run.scenario == "B" and run.version == "2.0.0")
    label = b2.details.get(UNVALIDATED_JUDGE_DETAILS_KEY)
    runs.append(Run("H", "2.0.0", "release service (the B 2.0.0 decision)", b2.outcome, b2.rule_id, b2.semantics, {UNVALIDATED_JUDGE_DETAILS_KEY: label}, b2.details))

    table = [_table_row(run) for run in runs]
    results = {
        "demo": "R10 release demo",
        "seed": seed_value,
        "cases_per_level": per_level,
        "agent": AGENT_LABEL,
        "judge": FAKE_LABEL,
        "storage": "in-memory SQLite",
        "minima": MINIMA,
        "gate": GATE,
        "results": table,
    }
    output.mkdir(parents=True, exist_ok=True)
    details_dir = output / "details"
    details_dir.mkdir(exist_ok=True)
    for run in runs:
        (details_dir / f"{run.scenario}_{run.version}.json").write_text(json.dumps(run.details, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    (output / "results.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (output / "results.md").write_text(render_markdown(results), encoding="utf-8")
    return results


def render_markdown(results: dict[str, Any]) -> str:
    lines = [
        "# R10 release demo results",
        "",
        f"- Seed {results['seed']}, {results['cases_per_level']} LOW and {results['cases_per_level']} MEDIUM cases, in-memory SQLite.",
        f"- Agent: {results['agent']}.",
        f"- Judge: **{results['judge']}**.",
        f"- 4.0.0 minima: {json.dumps(results['minima'], sort_keys=True)}. Gate: {json.dumps(results['gate'], sort_keys=True)}.",
        "",
        "| Scenario | Version | Path | Outcome | Rule | Case outcomes (4.0.0) | Notes |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in results["results"]:
        cases = row.get("case_outcomes_by_risk")
        notes = {k: v for k, v in row.items() if k not in {"scenario", "version", "path", "outcome", "rule_id", "decision_semantics_version", "case_outcomes_by_risk"}}
        lines.append(
            f"| {row['scenario']} | {row['version']} | {row['path']} | {row['outcome']} | `{row['rule_id']}` | "
            f"{json.dumps(cases, sort_keys=True) if cases else '—'} | {json.dumps(notes, sort_keys=True) if notes else '—'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="R10 release demo (deterministic, SQLite, FAKE judge, no model calls).")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--per-level", type=int, default=DEFAULT_PER_LEVEL)
    args = parser.parse_args(argv)
    if args.per_level < 1:
        print("--per-level must be at least 1", file=sys.stderr)
        return 2
    try:
        results = run_demo(args.output, seed_value=args.seed, per_level=args.per_level)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"judge: {FAKE_LABEL}")
    for row in results["results"]:
        print(f"{row['scenario']} {row['version']}: {row['outcome']} {row['rule_id']}")
    print(f"output: {Path(args.output).resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
