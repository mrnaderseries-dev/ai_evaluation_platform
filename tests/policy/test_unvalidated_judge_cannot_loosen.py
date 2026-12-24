"""Characterization: an unvalidated llm_judge result must never make a 2.0.0 or 3.0.0 decision more permissive.

Policy code is not changed by these tests. A scenario where the property is false
is a strict xfail whose reason is the exact counterexample, reported in
docs/reports/R10_semantics_4_slice1.md as an owner decision.
"""

from __future__ import annotations

import importlib
import itertools
import json
import threading
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.evaluation.evaluators.claim_support import ClaimSupportEvaluator
from ai_eval_platform.policy.engine import (
    ExecutionStatus,
    MetricMeasurement,
    MetricRegression,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
)
from ai_eval_platform.policy.rule_catalog import PolicyOutcome
from ai_eval_platform.policy.statistical_gate import StatisticalGateEvidence, StatisticalGateRules
from ai_eval_platform.release.fixture import FixtureAgentExecutor, fixture_evaluators
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.storage.models import Base, EvaluationResult

from tests.policy.test_statistical_gate_engine import _metric
from tests.release.conftest import CANDIDATE_VERSION, build_plan
from tests.release.test_statistical_gate_release import _gated_rules, _plan, _seed, _wrong

importlib.import_module("ai_eval_platform.memory.models")

PRECEDENCE = {PolicyOutcome.BLOCKED: 0, PolicyOutcome.REVIEW: 1, PolicyOutcome.INCONCLUSIVE: 2, PolicyOutcome.ALLOWED: 3}
G = "groundedness"
SCORES = ((0.8, 0.9), (0.8, 0.8), (0.9, 0.8), (0.9, 0.5))
SCORE_LABELS = {(0.8, 0.9): "higher", (0.8, 0.8): "equal", (0.9, 0.8): "lower", (0.9, 0.5): "much_lower"}


def _measurement(name, mean, rows=100):
    return MetricMeasurement(metric_name=name, measured_rows=rows, total_rows=rows, successful_rows=rows, mean_score=mean)


def _engine_rules(version, threshold, gate_groundedness):
    thresholds = {G: threshold} if threshold is not None else {}
    if version == "2.0.0":
        if not thresholds:
            return PolicyRules(policy_version="2.0.0-c1")
        return PolicyRules(policy_version="2.0.0-c1", metric_thresholds={"exact_match": 0.5, **thresholds})
    gated = {"exact_match"} | ({G} if gate_groundedness else set())
    return PolicyRules(
        policy_version="3.0.0-c1",
        metric_thresholds=thresholds,
        ungated_metrics=frozenset({"exact_match"}) if thresholds else frozenset(),
        statistical_gate=StatisticalGateRules(
            gating_metrics=frozenset(gated),
            margins={name: 0.05 for name in gated},
            alpha=0.05,
            statistically_ungated_metrics=frozenset() if gate_groundedness else frozenset({G}),
        ),
    )


def _engine_subject(version, base, cand, *, present, declared, gate_groundedness, other):
    critical = ("exact_match", G) if declared else ("exact_match",)
    measurements = (_measurement("exact_match", 0.9),) + ((_measurement(G, cand),) if present else ())
    baseline = (_measurement("exact_match", 0.9),) + ((_measurement(G, base),) if present else ())
    regressions = ()
    if present and cand < base:
        regressions = (
            MetricRegression(
                metric_name=G,
                differential_analysis_id="da-1",
                adjusted_p_value=0.001,
                alpha=0.05,
                median_difference=cand - base,
                baseline_median=base,
                candidate_median=cand,
            ),
        )
    gate = None
    if version == "3.0.0":
        metrics = [_metric("exact_match", "NON_INFERIOR", scale="binary")]
        if gate_groundedness:
            reasons = ("judge_not_validated",) if present else ("effective_pairs_below_minimum",)
            metrics.append(_metric(G, "UNMEASURABLE", reasons=reasons))
        gate = StatisticalGateEvidence(
            method_version="paired-gate/2", alpha=0.05, metrics=tuple(sorted(metrics, key=lambda m: m.metric_name))
        )
    payload = dict(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id="cand",
        baseline_version_id="base",
        total_cases=100,
        passed_cases=100,
        failed_cases=0,
        candidate_evidence_count=1,
        baseline_evidence_count=1,
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
        metric_measurements=measurements,
        baseline_metric_measurements=baseline,
        release_critical_metrics=critical,
        comparison_regressions=regressions,
        statistical_gate=gate,
    )
    if other == "failed_cases":
        payload.update(passed_cases=97, failed_cases=3)
    if other == "small_sample":
        payload.update(total_cases=3, passed_cases=3)
    return PolicySubject(**payload)


def _scenarios():
    for version, threshold, scores, gate_groundedness, other in itertools.product(
        ("2.0.0", "3.0.0"), (None, 0.7), SCORES, (False, True), ("clean", "failed_cases", "small_sample")
    ):
        if version == "2.0.0" and gate_groundedness:
            continue
        yield version, threshold, scores, gate_groundedness, other


def _scenario_id(version, threshold, scores, gate_groundedness, other):
    gate = "gated" if gate_groundedness else "not_gated"
    return f"{version}-threshold_{threshold}-candidate_{SCORE_LABELS[scores]}-{gate}-{other}"


ROWS_REMOVED_COUNTEREXAMPLES = {
    "2.0.0-threshold_None-candidate_higher-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/declared_metric_unmeasured without",
    "2.0.0-threshold_None-candidate_equal-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/declared_metric_unmeasured without",
    "2.0.0-threshold_0.7-candidate_higher-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/metric_threshold_not_measured without",
    "2.0.0-threshold_0.7-candidate_equal-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/metric_threshold_not_measured without",
    "3.0.0-threshold_None-candidate_higher-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/declared_metric_unmeasured without",
    "3.0.0-threshold_None-candidate_equal-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/declared_metric_unmeasured without",
    "3.0.0-threshold_None-candidate_lower-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/declared_metric_unmeasured without",
    "3.0.0-threshold_None-candidate_much_lower-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows (candidate 0.5 vs baseline 0.9, statistically ungated); inconclusive/declared_metric_unmeasured without",
    "3.0.0-threshold_0.7-candidate_higher-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/metric_threshold_not_measured without",
    "3.0.0-threshold_0.7-candidate_equal-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/metric_threshold_not_measured without",
    "3.0.0-threshold_0.7-candidate_lower-not_gated-clean": "allowed/all_requirements_satisfied with groundedness rows; inconclusive/metric_threshold_not_measured without",
}


def _rows_removed_params():
    params = []
    for scenario in _scenarios():
        scenario_id = _scenario_id(*scenario)
        marks = ()
        if scenario_id in ROWS_REMOVED_COUNTEREXAMPLES:
            reason = "C1 counterexample (groundedness release-critical, rows removed): " + ROWS_REMOVED_COUNTEREXAMPLES[scenario_id]
            marks = (pytest.mark.xfail(strict=True, reason=reason),)
        params.append(pytest.param(*scenario, id=scenario_id, marks=marks))
    return params


def _plan_unused_params():
    return [pytest.param(*scenario, id=_scenario_id(*scenario)) for scenario in _scenarios()]


@pytest.mark.parametrize(("version", "threshold", "scores", "gate_groundedness", "other"), _rows_removed_params())
def test_groundedness_rows_never_make_the_decision_more_permissive_than_without_them(version, threshold, scores, gate_groundedness, other):
    base, cand = scores
    rules = _engine_rules(version, threshold, gate_groundedness)
    present = evaluate_release_policy(
        _engine_subject(version, base, cand, present=True, declared=True, gate_groundedness=gate_groundedness, other=other),
        1.0,
        1.0,
        rules=rules,
    )
    removed = evaluate_release_policy(
        _engine_subject(version, base, cand, present=False, declared=True, gate_groundedness=gate_groundedness, other=other),
        1.0,
        1.0,
        rules=rules,
    )
    assert PRECEDENCE[present.outcome] <= PRECEDENCE[removed.outcome], (
        f"{present.outcome.value}/{present.rule_id.value} with groundedness, {removed.outcome.value}/{removed.rule_id.value} without"
    )


@pytest.mark.parametrize(("version", "threshold", "scores", "gate_groundedness", "other"), _plan_unused_params())
def test_a_plan_that_adds_the_groundedness_judge_is_never_more_permissive_than_one_without_it(version, threshold, scores, gate_groundedness, other):
    base, cand = scores
    with_judge = evaluate_release_policy(
        _engine_subject(version, base, cand, present=True, declared=True, gate_groundedness=gate_groundedness, other=other),
        1.0,
        1.0,
        rules=_engine_rules(version, threshold, gate_groundedness),
    )
    without_judge = evaluate_release_policy(
        _engine_subject(version, base, cand, present=False, declared=False, gate_groundedness=False, other=other),
        1.0,
        1.0,
        rules=_engine_rules(version, None, False),
    )
    assert PRECEDENCE[with_judge.outcome] <= PRECEDENCE[without_judge.outcome], (
        f"{with_judge.outcome.value}/{with_judge.rule_id.value} with the judge, {without_judge.outcome.value}/{without_judge.rule_id.value} without"
    )


def test_a_gated_groundedness_metric_is_never_allowed_under_3_0_0():
    for threshold, scores, other in itertools.product((None, 0.7), SCORES, ("clean", "failed_cases", "small_sample")):
        base, cand = scores
        evaluation = evaluate_release_policy(
            _engine_subject("3.0.0", base, cand, present=True, declared=True, gate_groundedness=True, other=other),
            1.0,
            1.0,
            rules=_engine_rules("3.0.0", threshold, True),
        )
        assert evaluation.outcome is not PolicyOutcome.ALLOWED


class FakeClaimSupportModel:
    model = "fake-claim-support"
    provider_host = "fake.invalid"

    def __init__(self, mode):
        self.mode = mode

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        if self.mode == "error":
            return "not json"
        lines = prompt.split("\n")
        payload = json.loads(lines[lines.index("<<<DATA>>>") + 1])
        return json.dumps(
            {claim["claim_id"]: {"reason": "Not stated.", "quote": "", "verdict": "NOT_SUPPORTED"} for claim in payload["claims"]}
        )


def _session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", future=True, connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    lock = threading.RLock()

    @contextmanager
    def factory():
        with lock:
            session = Session(engine, autoflush=False, expire_on_commit=False)
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

    return factory


N_RELEASE_CASES = 40
_RELEASE_CACHE: dict[tuple[str, int, str], tuple[PolicyOutcome, str, list]] = {}


def _release(version, wrong, claim_support):
    key = (version, wrong, claim_support)
    if key in _RELEASE_CACHE:
        return _RELEASE_CACHE[key]
    session_factory = _session_factory()
    _seed(session_factory, N_RELEASE_CASES)
    plan = build_plan() if version == "2.0.0" else _plan()
    rules = PolicyRules() if version == "2.0.0" else _gated_rules()
    evaluators = fixture_evaluators()
    metrics = None
    if claim_support != "absent":
        evaluators = (*evaluators, ClaimSupportEvaluator(FakeClaimSupportModel(claim_support)))
        declared = sorted({metric for requirement in plan.requirements for metric in requirement.required_metrics})
        available = {evaluator.metric_name for evaluator in evaluators}
        metrics = tuple(metric for metric in declared if metric in available) + ("claim_support",)
    executor = FixtureAgentExecutor(
        answers={CANDIDATE_VERSION: _wrong(wrong)} if wrong else {}, evaluators=evaluators, metrics=metrics
    )
    result = ReleaseEvaluationService(session_factory=session_factory, executor=executor, rules=rules).run(
        plan, idempotency_key=f"c1-{version}-{wrong}-{claim_support}"
    )
    assert result.decision_semantics_version == version
    with session_factory() as session:
        rows = session.scalars(select(EvaluationResult).where(EvaluationResult.metric_name == "claim_support")).all()
        shapes = sorted({(row.passed, row.score, (row.metrics or {}).get("status")) for row in rows}, key=str)
    _RELEASE_CACHE[key] = (result.outcome, result.rule_id.value, shapes)
    return _RELEASE_CACHE[key]


RELEASE_SCENARIOS = tuple(itertools.product(("2.0.0", "3.0.0"), (0, 3, 30)))

ERROR_ROW_CHANGES = {
    ("2.0.0", 0): "allowed/all_requirements_satisfied without claim_support rows; inconclusive/measurement_success_ratio_insufficient with error rows",
    ("2.0.0", 3): "blocked/pass_rate_regression without claim_support rows; review/candidate_case_failures with error rows (baseline pass rate 1.0 -> 0.0, candidate 0.925 -> 0.0)",
    ("2.0.0", 30): "blocked/pass_rate_regression without claim_support rows; review/candidate_case_failures with error rows",
    ("3.0.0", 0): "inconclusive/metric_noninferiority_not_shown without claim_support rows; inconclusive/measurement_success_ratio_insufficient with error rows",
}
ERROR_ROW_LOOSENING = {key: value for key, value in ERROR_ROW_CHANGES.items() if key in {("2.0.0", 3), ("2.0.0", 30)}}


def _release_params(counterexamples):
    params = []
    for version, wrong in RELEASE_SCENARIOS:
        marks = ()
        if (version, wrong) in counterexamples:
            marks = (pytest.mark.xfail(strict=True, reason="C1 counterexample: " + counterexamples[(version, wrong)]),)
        params.append(pytest.param(version, wrong, id=f"{version}-wrong_{wrong}", marks=marks))
    return params


@pytest.mark.parametrize(("version", "wrong"), [pytest.param(v, w, id=f"{v}-wrong_{w}") for v, w in RELEASE_SCENARIOS])
def test_successful_claim_support_rows_never_change_a_decision(version, wrong):
    without = _release(version, wrong, "absent")
    with_rows = _release(version, wrong, "success")
    assert with_rows[2] == [(None, None, "success")]
    assert without[2] == []
    assert (with_rows[0], with_rows[1]) == (without[0], without[1])


@pytest.mark.parametrize(("version", "wrong"), _release_params(ERROR_ROW_CHANGES))
def test_claim_support_error_rows_never_change_a_decision(version, wrong):
    without = _release(version, wrong, "absent")
    with_rows = _release(version, wrong, "error")
    assert with_rows[2] == [(None, None, "error")]
    assert (with_rows[0], with_rows[1]) == (without[0], without[1])


@pytest.mark.parametrize(("version", "wrong"), _release_params(ERROR_ROW_LOOSENING))
def test_claim_support_error_rows_never_make_a_decision_more_permissive(version, wrong):
    without = _release(version, wrong, "absent")
    with_rows = _release(version, wrong, "error")
    assert PRECEDENCE[with_rows[0]] <= PRECEDENCE[without[0]], (
        f"{with_rows[0].value}/{with_rows[1]} with error rows, {without[0].value}/{without[1]} without"
    )
