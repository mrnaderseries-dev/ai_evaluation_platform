"""External human-labelled sets whose annotator details are not ours: PILOT or INCONCLUSIVE, never VALIDATED."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import replace

import pytest

from ai_eval_platform.validation.external import (
    EXTERNAL_LABELS_SCHEMA_VERSION,
    EXTERNAL_SOURCE_SCHEMA_VERSION,
    UNVERIFIABLE_FINDING,
    ExternalLabelError,
    ExternalLabelSource,
    build_external_label_set,
    external_evidence,
    external_source_from_payload,
)
from ai_eval_platform.validation.item_set import build_risk_assignment
from ai_eval_platform.validation.judge_outcomes import AnswerLabel, JudgeOutcome
from ai_eval_platform.validation.rates import FALSE_ACCEPT_LIMITS, RateClass
from ai_eval_platform.validation.strata import JudgeReceipt

from judge_validation_fixtures import study_items

POLICY = {"confidence_level": 0.95, "false_accept_limits": dict(FALSE_ACCEPT_LIMITS), "false_reject_limit": 0.15}


def source(**changes):
    values = dict(
        name="Invented contract inference set",
        source_reference="https://example.invalid/invented-set",
        licence="CC BY 4.0",
        file_hashes=(("dev.json", "a" * 64), ("test.json", "b" * 64)),
        labelling_statement="The source states that expert annotators labelled each hypothesis; we cannot check how.",
    )
    values.update(changes)
    return ExternalLabelSource(**values)


def labelled(bad=22, good=22):
    item_set, label_set = study_items(bad, good)
    finals = {(a.item_id, a.claim_id): a.final_label for a in label_set.annotations}
    return item_set, build_external_label_set(source(), item_set, finals)


def receipts(item_set, external, *, accepted_bad=0):
    result, accepted = [], 0
    for item_id, label in external.answer_labels:
        if label is AnswerLabel.BAD:
            outcome = JudgeOutcome.ACCEPT if accepted < accepted_bad else JudgeOutcome.REJECT
            accepted += 1
        else:
            outcome = JudgeOutcome.ACCEPT
        result.append(JudgeReceipt(item_id, outcome, 0))
    return tuple(result)


def test_the_source_description_is_hashed_and_strict():
    described = source()
    payload = described.payload()
    assert EXTERNAL_SOURCE_SCHEMA_VERSION == "external-label-source/1"
    assert payload == {
        "schema_version": "external-label-source/1",
        "name": "Invented contract inference set",
        "source_reference": "https://example.invalid/invented-set",
        "licence": "CC BY 4.0",
        "file_hashes": {"dev.json": "a" * 64, "test.json": "b" * 64},
        "labelling_statement": described.labelling_statement,
        "annotation_rules_verifiable": False,
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    assert described.content_hash == hashlib.sha256(text.encode()).hexdigest()
    assert external_source_from_payload(payload).content_hash == described.content_hash
    assert source(licence="MIT").content_hash != described.content_hash

    def broken(mutate):
        candidate = copy.deepcopy(payload)
        mutate(candidate)
        with pytest.raises(ExternalLabelError):
            external_source_from_payload(candidate)

    broken(lambda p: p.update(annotation_rules_verifiable=True))
    broken(lambda p: p.update(annotator_count=2))
    broken(lambda p: p.pop("licence"))
    broken(lambda p: p.update(file_hashes={}))
    broken(lambda p: p.update(file_hashes={"dev.json": "XYZ"}))
    broken(lambda p: p.update(labelling_statement="  "))
    broken(lambda p: p.update(schema_version="external-label-source/2"))


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ""},
        {"source_reference": " "},
        {"licence": ""},
        {"file_hashes": ()},
        {"file_hashes": (("dev.json", "a" * 63),)},
        {"file_hashes": (("dev.json", "a" * 64), ("dev.json", "b" * 64))},
        {"labelling_statement": ""},
    ],
)
def test_source_refusals(changes):
    with pytest.raises(ExternalLabelError):
        source(**changes)


def test_the_external_label_set_covers_the_item_set_and_binds_its_source():
    item_set, external = labelled(3, 2)
    assert EXTERNAL_LABELS_SCHEMA_VERSION == "external-labels/1"
    assert external.annotation_rules_verifiable is False
    assert external.payload()["source_content_hash"] == source().content_hash
    assert external.item_set_content_hash == item_set.content_hash
    assert [label for _, label in external.answer_labels].count(AnswerLabel.BAD) == 3
    finals = {(it.item_id, "c1"): "supported" for it in item_set.items}
    other = build_external_label_set(source(licence="Other"), item_set, finals)
    assert other.content_hash != build_external_label_set(source(), item_set, finals).content_hash
    with pytest.raises(ExternalLabelError, match="cover"):
        build_external_label_set(source(), item_set, dict(list(finals.items())[1:]))
    with pytest.raises(ExternalLabelError, match="label"):
        build_external_label_set(source(), item_set, {**finals, ("item-001", "c1"): "entailment"})


def test_a_pilot_gets_the_measured_rates_and_at_best_pilot_inconclusive():
    item_set, external = labelled()
    risk = build_risk_assignment(item_set, {i: "LOW" for i in item_set.item_ids})
    result = external_evidence(external, risk, receipts(item_set, external), "LOW", study_kind="PILOT", **POLICY)
    assert result.status == "PILOT_INCONCLUSIVE"
    assert [rate.classification for rate in result.rates.rates] == [RateClass.PASS] * 3
    assert result.findings == (UNVERIFIABLE_FINDING,)
    assert (result.stratum.counts.bad, result.stratum.counts.good) == (22, 22)
    assert result.source_content_hash == source().content_hash
    assert result.label_content_hash == external.content_hash


def test_a_pilot_breach_is_pilot_rejected():
    item_set, external = labelled()
    risk = build_risk_assignment(item_set, {i: "LOW" for i in item_set.item_ids})
    result = external_evidence(external, risk, receipts(item_set, external, accepted_bad=10), "LOW", study_kind="PILOT", **POLICY)
    assert result.status == "PILOT_REJECTED"


@pytest.mark.parametrize("accepted_bad", [0, 1, 10])
def test_a_confirmatory_study_on_external_labels_is_inconclusive_never_validated(accepted_bad):
    item_set, external = labelled()
    risk = build_risk_assignment(item_set, {i: "LOW" for i in item_set.item_ids})
    result = external_evidence(
        external, risk, receipts(item_set, external, accepted_bad=accepted_bad), "LOW", study_kind="CONFIRMATORY", **POLICY
    )
    assert result.status == "INCONCLUSIVE"
    assert UNVERIFIABLE_FINDING in result.findings


def test_no_external_input_reaches_validated():
    statuses = set()
    for bad, good in ((22, 22), (73, 30), (5, 5)):
        item_set, external = labelled(bad, good)
        for level in ("HIGH", "MEDIUM", "LOW"):
            risk = build_risk_assignment(item_set, {i: level for i in item_set.item_ids})
            for kind in ("PILOT", "CONFIRMATORY"):
                for accepted in (0, 1, bad):
                    result = external_evidence(
                        external, risk, receipts(item_set, external, accepted_bad=accepted), level, study_kind=kind, **POLICY
                    )
                    statuses.add(result.status)
    assert "VALIDATED" not in statuses
    assert statuses <= {"PILOT_REJECTED", "PILOT_INCONCLUSIVE", "INCONCLUSIVE"}


def test_external_evidence_refuses_unapproved_values_and_unknown_kinds():
    item_set, external = labelled(3, 3)
    risk = build_risk_assignment(item_set, {i: "LOW" for i in item_set.item_ids})
    rows = receipts(item_set, external)
    for policy in ({"confidence_level": 0.9}, {"false_reject_limit": 0.2}, {"false_accept_limits": {"LOW": 0.15}}):
        with pytest.raises(ExternalLabelError):
            external_evidence(external, risk, rows, "LOW", study_kind="PILOT", **dict(POLICY, **policy))
    with pytest.raises(ExternalLabelError):
        external_evidence(external, risk, rows, "LOW", study_kind="VALIDATION", **POLICY)
    with pytest.raises(ExternalLabelError):
        external_evidence(external, risk, rows[1:], "LOW", study_kind="PILOT", **POLICY)
    error_rows = (replace(rows[0], outcome=JudgeOutcome.ERROR),) + rows[1:]
    with pytest.raises(ValueError):
        external_evidence(external, risk, error_rows, "LOW", study_kind="PILOT", **POLICY)
