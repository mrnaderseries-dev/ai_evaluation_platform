from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.policy import engine as engine_module
from ai_eval_platform.policy.engine import (
    DEFAULT_RULES,
    CaseOutcomeRules,
    PolicyRules,
    decision_semantics_version_for,
    rules_content_hash,
    rules_from_environment,
)
from ai_eval_platform.policy.rule_catalog import PolicyOutcome, PolicyRuleId
from ai_eval_platform.storage.models import Base, PersistedCaseOutcome

from tests.release.semantics4_support import N_CASES, POLICY, count, plan4, release, seed, service

CASES = "AI_EVAL_POLICY_CASE_OUTCOMES"
GATE = "AI_EVAL_POLICY_STATISTICAL_GATE"
VERSION = "AI_EVAL_POLICY_VERSION"
THRESHOLDS = "AI_EVAL_POLICY_METRIC_THRESHOLDS"
REVIEW = "AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE"
UNGATED = "AI_EVAL_POLICY_UNGATED_METRICS"
MINIMA = {"min_resolved_coverage_high": 1.0, "min_resolved_coverage_medium": 0.95, "min_resolved_coverage_low": 0.9}
SECRET_LOOKING = "0.123456789"


def _gate(**extra):
    payload = {"gating_metrics": ["exact_match"], "margins": {"exact_match": 0.05}, "alpha": 0.05}
    payload.update(extra)
    return json.dumps(payload)


def _cases(**changes):
    payload = dict(MINIMA)
    payload.update(changes)
    return json.dumps(payload)


def _full(overrides=None):
    environ = {VERSION: "4.0.0-env", GATE: _gate(), CASES: _cases()}
    environ.update(overrides or {})
    return environ


def test_the_variable_name_is_exported():
    assert engine_module.ENV_CASE_OUTCOMES == CASES


@pytest.mark.parametrize("blank", [None, "", "   ", "\t\n"])
def test_unset_or_blank_keeps_every_existing_ruleset_and_hash_byte_identical(blank):
    def with_blank(environ):
        return environ if blank is None else {**environ, CASES: blank}

    default = rules_from_environment(with_blank({}))
    assert default == PolicyRules()
    assert rules_content_hash(default) == rules_content_hash(DEFAULT_RULES)
    assert decision_semantics_version_for(default) == "2.0.0"

    thresholded = rules_from_environment(with_blank({THRESHOLDS: "exact_match=0.8"}))
    assert rules_content_hash(thresholded) == rules_content_hash(PolicyRules(metric_thresholds={"exact_match": 0.8}, policy_version="1.7.1"))

    gated = rules_from_environment(with_blank({VERSION: "3.0.0-env", GATE: _gate()}))
    assert gated.case_outcomes is None
    assert decision_semantics_version_for(gated) == "3.0.0"
    assert rules_content_hash(gated) == rules_content_hash(
        PolicyRules(policy_version="3.0.0-env", statistical_gate=engine_module.parse_statistical_gate(_gate()))
    )
    assert "case_outcomes" not in json.dumps(gated.model_dump(mode="json"))

    reviewed = rules_from_environment(with_blank({VERSION: "3.0.0-env-r", GATE: _gate(), REVIEW: "false"}))
    assert reviewed.case_outcomes is None
    assert decision_semantics_version_for(reviewed) == "3.0.0"


def test_a_complete_4_0_0_policy_is_selected_from_the_environment():
    rules = rules_from_environment(_full())

    assert rules.case_outcomes == CaseOutcomeRules(**MINIMA)
    assert decision_semantics_version_for(rules) == "4.0.0"
    assert rules.policy_version == "4.0.0-env"
    assert set(rules.statistical_gate.gating_metrics) == {"exact_match"}
    assert rules_content_hash(rules) == rules_content_hash(
        PolicyRules(policy_version="4.0.0-env", statistical_gate=engine_module.parse_statistical_gate(_gate()), case_outcomes=CaseOutcomeRules(**MINIMA))
    )


def test_the_4_0_0_selector_composes_with_the_other_policy_variables():
    rules = rules_from_environment(
        _full(
            {
                THRESHOLDS: "exact_match=0.75",
                UNGATED: "citation,groundedness,retrieval",
                REVIEW: "false",
                VERSION: "4.0.0-env-complete",
                GATE: _gate(statistically_ungated_metrics=["citation", "groundedness", "retrieval"]),
            }
        )
    )

    assert decision_semantics_version_for(rules) == "4.0.0"
    assert rules.metric_thresholds == {"exact_match": 0.75}
    assert rules.ungated_metrics == frozenset({"citation", "groundedness", "retrieval"})
    assert rules.review_on_candidate_case_failure is False
    assert rules.case_outcomes == CaseOutcomeRules(**MINIMA)


def test_the_selector_requires_the_statistical_gate():
    with pytest.raises(ValueError, match=GATE) as excinfo:
        rules_from_environment({VERSION: "4.0.0-env", CASES: _cases()})
    assert CASES in str(excinfo.value)


@pytest.mark.parametrize("environ", [{GATE: _gate(), CASES: _cases()}, {GATE: _gate(), CASES: _cases(), VERSION: "   "}])
def test_the_selector_requires_an_explicit_policy_version(environ):
    with pytest.raises(ValueError, match=VERSION):
        rules_from_environment(environ)


@pytest.mark.parametrize("version", ["1.7.0", "1.7.1"])
def test_the_selector_may_not_reuse_a_default_policy_version(version):
    with pytest.raises(ValueError, match=VERSION) as excinfo:
        rules_from_environment(_full({VERSION: version}))
    assert CASES in str(excinfo.value)


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        "not json",
        "[]",
        "1.0",
        "null",
        '"text"',
        json.dumps({k: v for k, v in MINIMA.items() if k != "min_resolved_coverage_high"}),
        json.dumps({k: v for k, v in MINIMA.items() if k != "min_resolved_coverage_medium"}),
        json.dumps({k: v for k, v in MINIMA.items() if k != "min_resolved_coverage_low"}),
        json.dumps({}),
        _cases(min_resolved_coverage_low=1.5),
        _cases(min_resolved_coverage_low=-0.1),
        _cases(min_resolved_coverage_medium="0.9"),
        _cases(min_resolved_coverage_high=True),
        _cases(min_resolved_coverage_high=None),
        '{"min_resolved_coverage_high": NaN, "min_resolved_coverage_medium": 0.9, "min_resolved_coverage_low": 0.9}',
        '{"min_resolved_coverage_high": Infinity, "min_resolved_coverage_medium": 0.9, "min_resolved_coverage_low": 0.9}',
        _cases(min_resolved_coverage_critical=1.0),
        _cases(reviewer_available=True),
    ],
)
def test_a_malformed_selector_refuses_and_never_falls_back(raw):
    with pytest.raises(ValueError, match=CASES):
        rules_from_environment(_full({CASES: raw}))


@pytest.mark.parametrize(
    "raw",
    [
        _cases(min_resolved_coverage_low=float(SECRET_LOOKING) + 1),
        json.dumps({"min_resolved_coverage_high": SECRET_LOOKING, "min_resolved_coverage_medium": 0.9, "min_resolved_coverage_low": 0.9}),
        _cases(**{"unknown_" + SECRET_LOOKING.replace(".", ""): 1}),
        "{" + SECRET_LOOKING,
    ],
)
def test_the_error_names_the_variable_and_never_shows_the_value(raw):
    with pytest.raises(ValueError) as excinfo:
        rules_from_environment(_full({CASES: raw}))
    message = str(excinfo.value)
    assert CASES in message
    assert SECRET_LOOKING not in message
    assert SECRET_LOOKING.replace(".", "") not in message
    assert raw not in message


def test_a_4_0_0_gate_on_an_llm_judge_metric_is_refused_from_the_environment():
    gate = _gate(gating_metrics=["exact_match", "groundedness"], margins={"exact_match": 0.05, "groundedness": 0.05})
    with pytest.raises(ValueError, match=CASES):
        rules_from_environment({VERSION: "4.0.0-env", GATE: gate, CASES: _cases()})
    assert decision_semantics_version_for(rules_from_environment({VERSION: "3.0.0-env", GATE: gate})) == "3.0.0"


@pytest.mark.parametrize("raw", ["{", _cases(min_resolved_coverage_low=2)])
def test_a_process_with_a_malformed_selector_refuses_to_start(raw):
    environ = {key: value for key, value in os.environ.items() if not key.startswith("AI_EVAL_POLICY_")}
    environ.update({VERSION: "4.0.0-env", GATE: _gate(), CASES: raw})
    completed = subprocess.run(
        [sys.executable, "-c", "import ai_eval_platform.policy.engine"],
        env=environ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode != 0
    assert CASES in completed.stderr
    assert "4.0.0" not in completed.stdout


def test_a_process_with_a_valid_selector_starts_on_4_0_0():
    environ = {key: value for key, value in os.environ.items() if not key.startswith("AI_EVAL_POLICY_")}
    environ.update({VERSION: "4.0.0-env", GATE: _gate(), CASES: _cases()})
    completed = subprocess.run(
        [sys.executable, "-c", "from ai_eval_platform.policy.engine import DEFAULT_RULES, decision_semantics_version_for; print(decision_semantics_version_for(DEFAULT_RULES))"],
        env=environ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    assert completed.stdout.strip() == "4.0.0"



@pytest.fixture()
def sessions():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True, connect_args={"check_same_thread": False}, poolclass=StaticPool)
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


def test_a_release_under_the_environment_selected_4_0_0_policy_is_decided_on_case_outcomes(sessions):
    rules = rules_from_environment(
        {
            VERSION: POLICY,
            GATE: _gate(statistically_ungated_metrics=["citation", "groundedness", "retrieval"]),
            CASES: _cases(),
        }
    )
    seed(sessions)

    _bundle, decision = release(service(sessions, rules), plan4(), "env-v4")

    assert decision.decision_semantics_version == "4.0.0"
    assert decision.outcome is PolicyOutcome.ALLOWED
    assert decision.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert count(sessions, PersistedCaseOutcome) == N_CASES
