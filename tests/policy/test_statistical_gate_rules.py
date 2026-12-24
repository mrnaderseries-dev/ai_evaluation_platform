from __future__ import annotations

import json

import pytest

from ai_eval_platform.policy.engine import (
    ENV_METRIC_THRESHOLDS,
    ENV_POLICY_VERSION,
    THRESHOLDED_POLICY_VERSION,
    PolicyRules,
    rules_content_hash,
    rules_from_environment,
)
from ai_eval_platform.policy.statistical_gate import (
    ENV_STATISTICAL_GATE,
    StatisticalGateRules,
    parse_statistical_gate,
)
from ai_eval_platform.statistics.paired_gate import METHOD_VERSION

DEFAULT_HASH = "30e70e3db2fb30e1f58e4fff31630e8e7c80348cbbb19502215383e515172685"
THRESHOLDED_HASH = "34dee159405b548932ded8cce40ac2587a863a3b8360fa43e428788efae72564"


def _gate(**overrides) -> StatisticalGateRules:
    payload = dict(
        gating_metrics=frozenset({"exact_match", "semantic_similarity"}),
        margins={"exact_match": 0.05, "semantic_similarity": 0.05},
        alpha=0.05,
    )
    payload.update(overrides)
    return StatisticalGateRules(**payload)


def _gated_rules(**overrides) -> PolicyRules:
    payload = dict(policy_version="3.0.0-gate", statistical_gate=_gate())
    payload.update(overrides)
    return PolicyRules(**payload)


def test_pinned_hashes_are_unchanged_without_a_gate():
    assert rules_content_hash(PolicyRules()) == DEFAULT_HASH
    thresholded = PolicyRules(metric_thresholds={"groundedness": 0.7}, policy_version=THRESHOLDED_POLICY_VERSION)
    assert rules_content_hash(thresholded) == THRESHOLDED_HASH


def test_an_ungated_dump_has_no_statistical_gate_key():
    assert "statistical_gate" not in PolicyRules().model_dump(mode="json")
    assert "statistical_gate" not in PolicyRules().model_dump()


def test_a_persisted_ungated_ruleset_reloads_to_the_same_hash():
    stored = PolicyRules().model_dump(mode="json")

    assert rules_content_hash(PolicyRules.model_validate(stored)) == DEFAULT_HASH


def test_a_gated_ruleset_dumps_the_gate_and_hashes_differently():
    rules = _gated_rules()
    dumped = rules.model_dump(mode="json")

    assert dumped["statistical_gate"]["gating_metrics"] == ["exact_match", "semantic_similarity"]
    assert dumped["statistical_gate"]["margins"] == {"exact_match": 0.05, "semantic_similarity": 0.05}
    assert dumped["statistical_gate"]["method_version"] == METHOD_VERSION
    assert rules_content_hash(rules) != DEFAULT_HASH
    reloaded = PolicyRules.model_validate(dumped)
    assert reloaded == rules
    assert rules_content_hash(reloaded) == rules_content_hash(rules)


def test_gate_defaults_follow_the_owner_decisions():
    gate = _gate()

    assert gate.min_effective_pairs == 15
    assert gate.min_pairs_continuous_noninferiority == 100
    assert gate.max_unpaired_fraction == 0.0
    assert gate.permutation_resamples == 20000
    assert gate.exact_enumeration_max_pairs == 16
    assert gate.seed == 0


def test_a_different_margin_is_a_different_policy():
    first = _gated_rules()
    second = _gated_rules(statistical_gate=_gate(margins={"exact_match": 0.04, "semantic_similarity": 0.05}))

    assert rules_content_hash(first) != rules_content_hash(second)


def test_a_gating_metric_without_a_margin_is_a_validation_error():
    with pytest.raises(ValueError, match="margin"):
        _gate(margins={"exact_match": 0.05})


def test_a_margin_for_a_metric_that_is_not_gated_is_refused():
    with pytest.raises(ValueError, match="margin"):
        _gate(margins={"exact_match": 0.05, "semantic_similarity": 0.05, "retrieval": 0.05})


@pytest.mark.parametrize(
    "overrides",
    [
        {"gating_metrics": frozenset(), "margins": {}},
        {"gating_metrics": frozenset({"nonexistent"}), "margins": {"nonexistent": 0.05}},
        {"gating_metrics": frozenset({"latency"}), "margins": {"latency": 0.05}},
        {"margins": {"exact_match": 0.0, "semantic_similarity": 0.05}},
        {"margins": {"exact_match": -0.05, "semantic_similarity": 0.05}},
        {"margins": {"exact_match": 1.0, "semantic_similarity": 0.05}},
        {"margins": {"exact_match": 0.05, "semantic_similarity": 2.0}},
        {"margins": {"exact_match": float("nan"), "semantic_similarity": 0.05}},
        {"alpha": 0.0},
        {"alpha": 0.5},
        {"min_effective_pairs": 9},
        {"min_pairs_continuous_noninferiority": 99},
        {"max_unpaired_fraction": 1.0},
        {"max_unpaired_fraction": -0.1},
        {"permutation_resamples": 1999},
        {"exact_enumeration_max_pairs": 0},
        {"exact_enumeration_max_pairs": 21},
        {"seed": -1},
        {"method_version": "paired-gate/1"},
    ],
)
def test_invalid_gate_configuration_is_refused(overrides):
    with pytest.raises(ValueError):
        _gate(**overrides)


def test_alpha_has_no_default():
    with pytest.raises(ValueError):
        StatisticalGateRules(gating_metrics=frozenset({"exact_match"}), margins={"exact_match": 0.05})


def test_semantic_similarity_margin_is_checked_against_its_signed_range():
    assert _gate(margins={"exact_match": 0.05, "semantic_similarity": 1.5}).margins["semantic_similarity"] == 1.5


@pytest.mark.parametrize("version", ["1.7.0", THRESHOLDED_POLICY_VERSION])
def test_a_gated_ruleset_cannot_reuse_an_ungated_default_version(version):
    with pytest.raises(ValueError, match="policy_version"):
        _gated_rules(policy_version=version)


def test_environment_without_the_gate_is_unchanged():
    assert rules_from_environment({}) == PolicyRules()
    assert rules_from_environment({ENV_STATISTICAL_GATE: "  "}) == PolicyRules()


def _gate_json(**overrides):
    payload = {
        "gating_metrics": ["exact_match"],
        "margins": {"exact_match": 0.05},
        "alpha": 0.05,
    }
    payload.update(overrides)
    return json.dumps(payload)


def test_environment_with_a_gate_and_a_version_builds_a_gated_ruleset():
    rules = rules_from_environment({ENV_STATISTICAL_GATE: _gate_json(), ENV_POLICY_VERSION: "3.0.0-gate"})

    assert rules.policy_version == "3.0.0-gate"
    assert rules.statistical_gate.gating_metrics == frozenset({"exact_match"})
    assert rules.metric_thresholds == {}


def test_environment_gate_composes_with_thresholds():
    rules = rules_from_environment(
        {
            ENV_STATISTICAL_GATE: _gate_json(),
            ENV_METRIC_THRESHOLDS: "groundedness=0.7",
            ENV_POLICY_VERSION: "3.0.0-gate",
        }
    )

    assert rules.metric_thresholds == {"groundedness": 0.7}
    assert rules.statistical_gate is not None


def test_environment_gate_requires_an_explicit_version():
    with pytest.raises(ValueError) as error:
        rules_from_environment({ENV_STATISTICAL_GATE: _gate_json()})

    assert ENV_POLICY_VERSION in str(error.value)
    assert ENV_STATISTICAL_GATE in str(error.value)


@pytest.mark.parametrize(
    "raw",
    [
        "{not json secret-token-123",
        json.dumps(["secret-token-123"]),
        _gate_json(margins={}, extra_field="secret-token-123"),
        _gate_json(alpha="secret-token-123"),
    ],
)
def test_invalid_environment_gate_names_the_variable_but_never_the_value(raw):
    with pytest.raises(ValueError) as error:
        parse_statistical_gate(raw)

    message = str(error.value)
    assert ENV_STATISTICAL_GATE in message
    assert "secret-token-123" not in message


def test_parse_returns_none_for_an_empty_value():
    assert parse_statistical_gate("") is None
    assert parse_statistical_gate("   ") is None
