"""Decision semantics 4.0.0 catalog: 3.0.0 minus candidate_case_failures plus five case rules."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from ai_eval_platform.policy.rule_catalog import (
    CASE_OUTCOME_DECISION_SEMANTICS_VERSION,
    DEPLOYABLE_DECISION_SEMANTICS_VERSIONS,
    SUPPORTED_DECISION_SEMANTICS_VERSIONS,
    PolicyOutcome,
    PolicyRuleCategory,
    PolicyRuleId,
    catalog_for_version,
    category_for,
    outcome_for,
    priority_for,
)

V4 = "4.0.0"

NEW_RULES = {
    PolicyRuleId.CASE_OUTCOME_FAILED: (PolicyOutcome.BLOCKED, PolicyRuleCategory.HUMAN_REVIEW),
    PolicyRuleId.CASE_REVIEW_REQUIRED: (PolicyOutcome.REVIEW, PolicyRuleCategory.HUMAN_REVIEW),
    PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE: (PolicyOutcome.INCONCLUSIVE, PolicyRuleCategory.MEASUREMENT_TRUST),
    PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT: (PolicyOutcome.INCONCLUSIVE, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY),
    PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED: (PolicyOutcome.BLOCKED, PolicyRuleCategory.DATASET_INTEGRITY),
}

PINNED_CATALOG_HASHES = {
    "1.0.0": "436dec09883c97ad663ce0ff4d415b3c99fbd76486868df86e0c5e68dc993b37",
    "2.0.0": "9bbc4b2b65450f7eb59f18a65c9aaaf12cb3636e6cc0dd123f3b5a54e68bc772",
    "3.0.0": "e6f3eed1a0bf9000e2312e5120312b642fd58c3bc8d0b220f138e5de7cad0f78",
}


def _catalog_hash(version):
    payload = json.dumps([e.model_dump(mode="json") for e in catalog_for_version(version)], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def test_the_version_constant():
    assert CASE_OUTCOME_DECISION_SEMANTICS_VERSION == V4


def test_the_rule_ids_are_the_approved_strings():
    assert PolicyRuleId.CASE_OUTCOME_FAILED == "case_outcome_failed"
    assert PolicyRuleId.CASE_REVIEW_REQUIRED == "case_review_required"
    assert PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE == "case_outcome_inconclusive"
    assert PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT == "case_risk_coverage_insufficient"
    assert PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED == "dataset_not_fully_classified"
    assert "mixed_classification_dataset" not in {rule.value for rule in PolicyRuleId}


def test_4_0_0_is_3_0_0_minus_candidate_case_failures_plus_five_rules():
    v3 = {e.rule_id for e in catalog_for_version("3.0.0")}
    v4 = {e.rule_id for e in catalog_for_version(V4)}
    assert v4 == (v3 - {PolicyRuleId.CANDIDATE_CASE_FAILURES}) | set(NEW_RULES)
    assert PolicyRuleId.CANDIDATE_CASE_FAILURES in v3
    assert PolicyRuleId.CANDIDATE_CASE_FAILURES in {e.rule_id for e in catalog_for_version("2.0.0")}


def test_inherited_rules_keep_outcome_category_and_priority():
    v3 = {e.rule_id: e for e in catalog_for_version("3.0.0")}
    for entry in catalog_for_version(V4):
        if entry.rule_id in NEW_RULES:
            continue
        assert entry == v3[entry.rule_id]


@pytest.mark.parametrize("rule_id", sorted(NEW_RULES))
def test_new_rules_have_the_approved_outcome_and_category(rule_id):
    outcome, category = NEW_RULES[rule_id]
    assert outcome_for(rule_id, V4) is outcome
    assert category_for(rule_id, V4) is category
    for version in ("1.0.0", "2.0.0", "3.0.0"):
        with pytest.raises(ValueError):
            outcome_for(rule_id, version)


def test_priorities_are_unique_sorted_and_total():
    entries = catalog_for_version(V4)
    priorities = [e.priority for e in entries]
    assert priorities == sorted(priorities)
    assert len(set(priorities)) == len(priorities)
    assert sum(1 for e in entries if e.outcome is PolicyOutcome.ALLOWED) == 1
    assert entries[-1].rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED


def test_new_rules_rank_within_their_outcome_as_documented():
    assert priority_for(PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED, V4) == 175
    assert priority_for(PolicyRuleId.CASE_OUTCOME_FAILED, V4) == 187
    assert priority_for(PolicyRuleId.CASE_REVIEW_REQUIRED, V4) == 191
    assert priority_for(PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE, V4) == 192
    assert priority_for(PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT, V4) == 193


@pytest.mark.parametrize("version", sorted(PINNED_CATALOG_HASHES))
def test_earlier_catalogs_are_byte_identical(version):
    assert _catalog_hash(version) == PINNED_CATALOG_HASHES[version]


def test_4_0_0_is_supported_and_deployable_and_1_0_0_is_not_deployable():
    assert SUPPORTED_DECISION_SEMANTICS_VERSIONS == frozenset({"1.0.0", "2.0.0", "3.0.0", "4.0.0", "5.0.0"})
    assert DEPLOYABLE_DECISION_SEMANTICS_VERSIONS == frozenset({"2.0.0", "3.0.0", "4.0.0", "5.0.0"})
    assert V4 in DEPLOYABLE_DECISION_SEMANTICS_VERSIONS
    assert "1.0.0" not in DEPLOYABLE_DECISION_SEMANTICS_VERSIONS


def test_an_unknown_version_is_still_refused():
    for version in ("4.0.1", "6.0.0", ""):
        with pytest.raises(ValueError):
            catalog_for_version(version)


def test_the_rules_doc_states_every_rule_s_4_0_0_outcome_as_in_the_catalog():
    doc = (Path(__file__).resolve().parents[2] / "docs" / "policy" / "rules.md").read_text(encoding="utf-8")
    catalog = {entry.rule_id: entry for entry in catalog_for_version(V4)}
    for rule_id in PolicyRuleId:
        section = doc.split(f"## `{rule_id.value}`", 1)[1].split("\n## ", 1)[0]
        lines = re.findall(r"^- Outcome in 4\.0\.0: (.*)$", section, re.M)
        assert len(lines) == 1, rule_id.value
        entry = catalog.get(rule_id)
        if entry is None:
            assert lines[0].startswith("\u2014"), rule_id.value
        else:
            assert lines[0] == f"{entry.outcome.value} (category `{entry.category.value}`, priority {entry.priority})", rule_id.value
