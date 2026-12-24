"""Configuring per-metric thresholds without editing Python.

``PolicyRules.metric_thresholds`` is only a gate if a deployment can switch it
on. These tests hold the environment path to the properties that make that safe:

* absent configuration is the previous ruleset, byte for byte — no version bump,
  no changed decision;
* configured thresholds produce a *different* policy version and content hash, so
  a decision can be traced to the numbers it was judged against;
* a malformed spec raises at startup instead of silently dropping a gate.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ai_eval_platform.policy.engine import (
    ENV_METRIC_THRESHOLDS,
    ENV_POLICY_VERSION,
    THRESHOLDED_POLICY_VERSION,
    ExecutionStatus,
    MetricMeasurement,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
    parse_metric_thresholds,
    rules_content_hash,
    rules_from_environment,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _subject(mean_score: float) -> PolicySubject:
    return PolicySubject(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id="v2",
        baseline_version_id=None,
        total_cases=5,
        passed_cases=5,
        failed_cases=0,
        candidate_evidence_count=1,
        baseline_evidence_count=0,
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
        metric_measurements=(
            MetricMeasurement(
                metric_name="groundedness",
                measured_rows=2,
                total_rows=2,
                mean_score=mean_score,
            ),
        ),
    )


# -- parsing --------------------------------------------------------------


def test_pairs_are_parsed_and_whitespace_is_tolerated():
    assert parse_metric_thresholds(
        " groundedness = 0.7 , semantic_similarity=0.85 "
    ) == {"groundedness": 0.7, "semantic_similarity": 0.85}


@pytest.mark.parametrize("spec", ["", "   ", ",", " , "])
def test_an_empty_spec_means_no_thresholds(spec):
    assert parse_metric_thresholds(spec) == {}


@pytest.mark.parametrize(
    "spec",
    [
        "groundedness",  # no score
        "=0.7",  # no metric
        "groundedness=high",  # not a number
        "groundedness=1.5",  # outside a 0..1 score
        "groundedness=-0.1",
        "groundedness=0.7,groundedness=0.9",  # contradictory
    ],
)
def test_a_malformed_spec_raises_instead_of_dropping_the_gate(spec):
    with pytest.raises(ValueError):
        parse_metric_thresholds(spec)

    with pytest.raises(ValueError):
        rules_from_environment({ENV_METRIC_THRESHOLDS: spec})


# -- the ruleset ----------------------------------------------------------


def test_without_configuration_the_ruleset_is_unchanged():
    rules = rules_from_environment({})

    assert rules.metric_thresholds == {}
    assert rules == PolicyRules()
    assert rules_content_hash(rules) == rules_content_hash(PolicyRules())


def test_configured_thresholds_land_in_the_ruleset_under_their_own_version():
    rules = rules_from_environment(
        {ENV_METRIC_THRESHOLDS: "groundedness=0.7,semantic_similarity=0.8"}
    )

    assert rules.metric_thresholds == {
        "groundedness": 0.7,
        "semantic_similarity": 0.8,
    }
    assert rules.policy_version == THRESHOLDED_POLICY_VERSION

    # A thresholded policy is a different policy: neither its version nor its
    # content hash may collide with the unthresholded one.
    assert rules.policy_version != PolicyRules().policy_version
    assert rules_content_hash(rules) != rules_content_hash(PolicyRules())


def test_the_deployment_can_name_the_policy_version():
    rules = rules_from_environment(
        {
            ENV_METRIC_THRESHOLDS: "groundedness=0.75",
            ENV_POLICY_VERSION: "2026.11.0",
        }
    )

    assert rules.policy_version == "2026.11.0"
    assert rules.metric_thresholds == {"groundedness": 0.75}


def test_a_version_without_thresholds_is_refused():
    """Relabelling an unchanged ruleset must not masquerade as a policy change."""
    with pytest.raises(ValueError):
        rules_from_environment({ENV_POLICY_VERSION: "2026.11.0"})


# -- the gate -------------------------------------------------------------


def test_an_environment_threshold_blocks_a_low_measured_score():
    rules = rules_from_environment({ENV_METRIC_THRESHOLDS: "groundedness=0.9"})

    evaluation = evaluate_release_policy(_subject(0.4), 1.0, None, rules=rules)

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "metric_below_threshold"
    assert evaluation.missing_requirements == ("metric.threshold:groundedness",)


def test_a_fresh_process_with_the_variable_set_plans_under_the_same_version():
    """The default ruleset is resolved at import, and planning follows it.

    ``planning.planner.DEFAULT_POLICY_VERSION`` is derived from
    ``DEFAULT_RULES``, and a plan pinned to a different version than the
    service's ruleset is refused before execution. Reading the environment at
    two different moments would let those disagree, so the agreement is checked
    in a process that actually started with the variable set.
    """
    script = (
        "from ai_eval_platform.policy.engine import DEFAULT_RULES;"
        "from ai_eval_platform.planning.planner import DEFAULT_POLICY_VERSION;"
        "print(DEFAULT_RULES.policy_version);"
        "print(DEFAULT_RULES.metric_thresholds['groundedness']);"
        "print(DEFAULT_POLICY_VERSION)"
    )

    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=PROJECT_ROOT,
        env={
            **os.environ,
            ENV_METRIC_THRESHOLDS: "groundedness=0.66",
            "PYTHONPATH": str(PROJECT_ROOT),
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    version, threshold, planned = completed.stdout.split()

    assert version == THRESHOLDED_POLICY_VERSION
    assert float(threshold) == 0.66
    assert planned == version


def test_an_environment_threshold_allows_a_score_that_clears_it():
    rules = rules_from_environment({ENV_METRIC_THRESHOLDS: "groundedness=0.9"})

    evaluation = evaluate_release_policy(_subject(0.95), 1.0, None, rules=rules)

    assert evaluation.outcome.value == "allowed"
    assert evaluation.metrics["metric_thresholds"] == {
        "groundedness": {
            "threshold": 0.9,
            "mean_score": pytest.approx(0.95),
            "measured_rows": 2,
            "total_rows": 2,
            "unit": "ratio",
            "direction": "higher_is_better",
        }
    }


_DECLARED_SCORE_METRICS = frozenset(
    {
        "citation",
        "exact_match",
        "groundedness",
        "retrieval",
        "semantic_similarity",
        "tool_usage",
    }
)


def _thresholded_rules() -> PolicyRules:
    return PolicyRules(
        policy_version="2.0.0",
        metric_thresholds={"groundedness": 0.7},
        ungated_metrics=_DECLARED_SCORE_METRICS - {"groundedness"},
    )


def test_the_rules_content_hash_is_equal_across_python_hash_seeds():
    script = (
        "from ai_eval_platform.policy.engine import PolicyRules, rules_content_hash;"
        "metrics = frozenset({"
        "'citation', 'exact_match', 'groundedness', 'retrieval', "
        "'semantic_similarity', 'tool_usage'"
        "});"
        "rules = PolicyRules("
        "policy_version='2.0.0',"
        "metric_thresholds={'groundedness': 0.7},"
        "ungated_metrics=metrics - {'groundedness'}"
        ");"
        "print(rules_content_hash(rules))"
    )

    hashes = []
    for hash_seed in ("0", "1"):
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=PROJECT_ROOT,
            env={
                **os.environ,
                "PYTHONHASHSEED": hash_seed,
                "PYTHONPATH": str(PROJECT_ROOT),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        hashes.append(completed.stdout.strip())

    assert hashes[0] == hashes[1]


def test_the_rules_content_hash_survives_a_dump_and_load_round_trip():
    rules = _thresholded_rules()
    payload = rules.model_dump(mode="json")
    loaded = PolicyRules.model_validate(payload)

    assert rules_content_hash(rules) == rules_content_hash(loaded)
    assert payload["ungated_metrics"] == sorted(payload["ungated_metrics"])
