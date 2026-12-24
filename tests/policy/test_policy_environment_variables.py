from __future__ import annotations

import json

import pytest

from ai_eval_platform.policy import engine as engine_module
from ai_eval_platform.policy.engine import (
    DEFAULT_RULES,
    PolicyRules,
    rules_content_hash,
    rules_from_environment,
)

REVIEW = "AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE"
UNGATED = "AI_EVAL_POLICY_UNGATED_METRICS"
VERSION = "AI_EVAL_POLICY_VERSION"
THRESHOLDS = "AI_EVAL_POLICY_METRIC_THRESHOLDS"
GATE = "AI_EVAL_POLICY_STATISTICAL_GATE"


def _gate_json(**extra):
    payload = {"gating_metrics": ["exact_match"], "margins": {"exact_match": 0.05}, "alpha": 0.05}
    payload.update(extra)
    return json.dumps(payload)


def test_the_variable_names_are_exported():
    assert engine_module.ENV_REVIEW_ON_CANDIDATE_CASE_FAILURE == REVIEW
    assert engine_module.ENV_UNGATED_METRICS == UNGATED


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {REVIEW: ""},
        {UNGATED: "  "},
        {REVIEW: "", UNGATED: ""},
    ],
)
def test_unset_or_blank_means_exactly_todays_default(environ):
    rules = rules_from_environment(environ)

    assert rules == PolicyRules()
    assert rules_content_hash(rules) == rules_content_hash(DEFAULT_RULES)


def test_unset_keeps_the_thresholded_and_gated_rulesets_unchanged():
    thresholded = {THRESHOLDS: "exact_match=0.8"}
    gated = {VERSION: "3.0.0-env", GATE: _gate_json()}

    assert rules_content_hash(rules_from_environment(thresholded)) == rules_content_hash(
        PolicyRules(metric_thresholds={"exact_match": 0.8}, policy_version="1.7.1")
    )
    assert rules_content_hash(rules_from_environment(gated)) == rules_content_hash(
        PolicyRules(
            policy_version="3.0.0-env",
            statistical_gate=engine_module.parse_statistical_gate(_gate_json()),
        )
    )


@pytest.mark.parametrize("raw, expected", [("false", False), ("true", True), (" false ", False)])
def test_the_review_flag_is_set_from_the_environment(raw, expected):
    rules = rules_from_environment({REVIEW: raw, VERSION: "1.8.0-env"})

    assert rules.review_on_candidate_case_failure is expected
    assert rules.policy_version == "1.8.0-env"


@pytest.mark.parametrize("raw", ["False", "TRUE", "0", "1", "yes", "no", "off", "false,true"])
def test_the_review_flag_is_strict_and_the_error_never_shows_the_value(raw):
    with pytest.raises(ValueError) as caught:
        rules_from_environment({REVIEW: raw, VERSION: "1.8.0-env"})

    message = str(caught.value)
    assert REVIEW in message
    assert raw not in message.replace(REVIEW, "").replace("'true'", "").replace("'false'", "")


def test_ungated_metrics_are_set_from_the_environment():
    rules = rules_from_environment(
        {THRESHOLDS: "exact_match=0.8", UNGATED: "retrieval, citation", VERSION: "1.8.0-env"}
    )

    assert rules.ungated_metrics == frozenset({"citation", "retrieval"})
    assert rules.metric_thresholds == {"exact_match": 0.8}


@pytest.mark.parametrize(
    "raw",
    [
        "retrieval,,citation",
        "retrieval,",
        "retrieval,retrieval",
        "not_a_metric",
        "latency",
    ],
)
def test_ungated_metrics_are_strict_and_the_error_never_shows_the_value(raw):
    with pytest.raises(ValueError) as caught:
        rules_from_environment({UNGATED: raw, VERSION: "1.8.0-env"})

    message = str(caught.value)
    assert UNGATED in message
    for part in {item.strip() for item in raw.split(",") if item.strip()}:
        assert part not in message.replace(UNGATED, "")


def test_a_metric_both_thresholded_and_waived_is_refused_without_showing_it():
    with pytest.raises(ValueError) as caught:
        rules_from_environment({THRESHOLDS: "groundedness=0.8", UNGATED: "groundedness", VERSION: "1.8.0-env"})

    message = str(caught.value)
    assert UNGATED in message
    assert "groundedness" not in message.replace(UNGATED, "").replace(THRESHOLDS, "")


@pytest.mark.parametrize("environ", [{REVIEW: "false"}, {UNGATED: "retrieval"}, {REVIEW: "false", THRESHOLDS: "exact_match=0.8"}])
def test_setting_either_variable_requires_an_explicit_policy_version(environ):
    with pytest.raises(ValueError, match=VERSION):
        rules_from_environment(environ)


@pytest.mark.parametrize("version", ["1.7.0", "1.7.1"])
def test_either_variable_may_not_reuse_a_default_policy_version(version):
    with pytest.raises(ValueError, match=VERSION):
        rules_from_environment({REVIEW: "false", VERSION: version})


def test_a_complete_gated_policy_can_be_configured_from_the_environment_only():
    rules = rules_from_environment(
        {
            VERSION: "3.0.0-env-complete",
            THRESHOLDS: "exact_match=0.75",
            UNGATED: "citation,groundedness,retrieval",
            REVIEW: "false",
            GATE: _gate_json(statistically_ungated_metrics=["citation", "groundedness", "retrieval"]),
        }
    )

    assert rules.review_on_candidate_case_failure is False
    assert rules.ungated_metrics == frozenset({"citation", "groundedness", "retrieval"})
    assert rules.metric_thresholds == {"exact_match": 0.75}
    assert rules.statistical_gate.statistically_ungated_metrics == frozenset({"citation", "groundedness", "retrieval"})
    assert rules.policy_version == "3.0.0-env-complete"
