from __future__ import annotations

import json
from pathlib import Path

import pytest

from ai_eval_platform.policy.engine import (
    PolicyRuleId,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
)
from ai_eval_platform.policy.rule_catalog import DECISION_SEMANTICS_VERSION, serialize_findings

GOLDEN = json.loads((Path(__file__).parent / "golden" / "decision_semantics_2_0_0.json").read_text(encoding="utf-8"))


def test_the_golden_file_covers_every_2_0_0_rule_as_primary_or_matched():
    matched = {
        finding["rule_id"]
        for entry in GOLDEN
        for finding in entry["expected_evaluation"]["findings"]
        if finding["status"] == "matched"
    }
    assert len(GOLDEN) >= 100
    assert len(matched) >= 15


@pytest.mark.parametrize("index", range(len(GOLDEN)))
def test_an_ungated_policy_replays_the_2_0_0_golden_output(index):
    entry = GOLDEN[index]
    rules = PolicyRules.model_validate(entry["rules"])
    assert rules.statistical_gate is None
    order = entry["rule_evaluation_order"]

    result = evaluate_release_policy(
        PolicySubject.model_validate(entry["subject"]),
        entry["candidate_pass_rate"],
        entry["baseline_pass_rate"],
        rules=rules,
        rule_evaluation_order=None if order is None else tuple(PolicyRuleId(r) for r in order),
    )

    assert result.decision_semantics_version == DECISION_SEMANTICS_VERSION == "2.0.0"
    assert result.model_dump(mode="json") == entry["expected_evaluation"]
    assert serialize_findings(result.findings) == entry["expected_serialized_findings"]
