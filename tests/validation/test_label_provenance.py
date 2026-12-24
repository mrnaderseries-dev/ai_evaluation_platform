"""Item set, risk assignment and human label set (Phase 3 slice 2, plan sections 3.1 to 3.3, 5.3, 7.1, 14)."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import replace
from fractions import Fraction

import pytest

from ai_eval_platform.evaluation.manifest import canonical_json as manifest_canonical_json
from ai_eval_platform.validation.canonical import canonical_json, sha256_hex
from ai_eval_platform.validation.item_set import (
    ITEM_SET_SCHEMA_VERSION,
    RISK_ASSIGNMENT_SCHEMA_VERSION,
    AnswerOrigin,
    ItemClaim,
    ItemSetError,
    RiskLevel,
    SourceDocument,
    blind_view,
    build_item_set,
    build_risk_assignment,
    item_set_from_payload,
    risk_assignment_from_payload,
)
from ai_eval_platform.validation.judge_outcomes import AnswerLabel
from ai_eval_platform.validation.labels import (
    LABEL_SET_SCHEMA_VERSION,
    MIN_ANNOTATORS,
    ClaimAnnotation,
    KappaStatus,
    LabelSetError,
    ResolutionMethod,
    agreement,
    build_label_set,
    label_set_from_payload,
)

from judge_validation_fixtures import agreed, document, item, sha, small_item_set, small_label_set


def plain_hash(obj):
    text = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_the_canonical_rule_equals_the_manifest_rule():
    sample = {"b": [1, "é", None], "a": {"z": True, "y": 0.5}}
    assert canonical_json(sample) == manifest_canonical_json(sample)
    assert sha256_hex("abc") == hashlib.sha256(b"abc").hexdigest()


def test_the_item_set_hash_follows_section_3_1_exactly():
    item_set = small_item_set()
    expected = {
        "schema_version": "validation-item-set/1",
        "items": [
            {
                "item_id": it.item_id,
                "question": it.question,
                "source_document": {
                    "document_id": it.source_document.document_id,
                    "content_hash": sha(it.source_document.text),
                    "text": it.source_document.text,
                },
                "answer": it.answer,
                "answer_origin": it.answer_origin.value,
                "claims": [{"claim_id": c.claim_id, "text": c.text} for c in sorted(it.claims, key=lambda c: c.claim_id)],
            }
            for it in sorted(item_set.items, key=lambda it: it.item_id)
        ],
    }
    assert ITEM_SET_SCHEMA_VERSION == "validation-item-set/1"
    assert item_set.content_hash == plain_hash(expected)
    assert item_set.source_document_content_hashes == tuple(sorted(sha(it.source_document.text) for it in item_set.items))
    assert item_set.item_count == 3


def test_item_and_claim_order_do_not_change_the_hash():
    a = build_item_set([item(2), item(1, claims=3)])
    reordered = item(1, claims=3)
    reordered = replace(reordered, claims=tuple(reversed(reordered.claims)))
    b = build_item_set([reordered, item(2)])
    assert a.content_hash == b.content_hash
    assert [it.item_id for it in b.items] == ["item-001", "item-002"]


@pytest.mark.parametrize(
    "change",
    [
        lambda it: replace(it, question=it.question + "?"),
        lambda it: replace(it, answer=it.answer + " Really."),
        lambda it: replace(it, answer_origin=AnswerOrigin.PLANTED_ERROR),
        lambda it: replace(it, source_document=document(1, "Another invented text.")),
        lambda it: replace(it, claims=(ItemClaim("c1", "A different claim."),)),
        lambda it: replace(it, item_id="item-999"),
    ],
)
def test_every_item_field_binds_the_hash(change):
    base = build_item_set([item(1), item(2)])
    changed = build_item_set([change(item(1)), item(2)])
    assert changed.content_hash != base.content_hash


def test_one_source_document_per_set():
    twin = replace(item(2), source_document=replace(document(1), document_id="doc-other"))
    with pytest.raises(ItemSetError, match="source document"):
        build_item_set([item(1), twin])


@pytest.mark.parametrize(
    ("make", "fragment"),
    [
        (lambda: [], "at least one item"),
        (lambda: [item(1), item(1)], "item_id"),
        (lambda: [replace(item(1), claims=())], "at least one claim"),
        (lambda: [replace(item(1), claims=(ItemClaim("c1", "x"), ItemClaim("c1", "y")))], "claim_id"),
        (lambda: [replace(item(1), question="  ")], "question"),
        (lambda: [replace(item(1), answer="")], "answer"),
        (lambda: [replace(item(1), item_id=" item-001")], "item_id"),
        (lambda: [replace(item(1), answer_origin="REAL_AGENT_OUTPUT")], "answer_origin"),
        (lambda: [replace(item(1), source_document=SourceDocument("doc-1", sha("other"), "text"))], "content_hash"),
        (lambda: [replace(item(1), source_document=SourceDocument("doc-1", "ABC", "text"))], "content_hash"),
        (lambda: [replace(item(1), answer="bad \ud800 text")], "surrogate"),
    ],
)
def test_item_set_refusals(make, fragment):
    with pytest.raises(ItemSetError, match=fragment):
        build_item_set(make())


def test_answer_origin_has_exactly_three_values():
    assert {origin.value for origin in AnswerOrigin} == {"REAL_AGENT_OUTPUT", "PLANTED_ERROR", "SYNTHETIC_NO_PLANTED_ERROR"}


def test_the_item_set_payload_round_trips_and_is_strict():
    item_set = small_item_set()
    payload = item_set.payload()
    assert item_set_from_payload(payload).content_hash == item_set.content_hash
    with_provenance = dict(payload, dataset_version_id="dataset-v1")
    parsed = item_set_from_payload(with_provenance)
    assert parsed.dataset_version_id == "dataset-v1" and parsed.content_hash == item_set.content_hash

    def broken(mutate):
        candidate = copy.deepcopy(payload)
        mutate(candidate)
        with pytest.raises(ItemSetError):
            item_set_from_payload(candidate)

    broken(lambda p: p.update(schema_version="validation-item-set/2"))
    broken(lambda p: p.update(extra=1))
    broken(lambda p: p.pop("items"))
    broken(lambda p: p["items"][0].update(expected_answer="the generator's answer"))
    broken(lambda p: p["items"][0].update(model_label="SUPPORTED"))
    broken(lambda p: p["items"][0].pop("answer_origin"))
    broken(lambda p: p["items"][0]["source_document"].update(content_hash="0" * 64))
    broken(lambda p: p["items"][0]["claims"][0].update(extra="x"))
    broken(lambda p: p["items"][0].update(answer_origin="HUMAN_WRITTEN"))
    broken(lambda p: p.update(dataset_version_id=""))
    broken(lambda p: p.update(items={}))


def test_origin_and_risk_never_reach_the_blind_view():
    item_set = small_item_set()
    assignment = build_risk_assignment(item_set, {"item-001": "HIGH", "item-002": "LOW", "item-003": "MEDIUM"})
    for it in item_set.items:
        view = blind_view(it)
        assert set(view) == {"item_id", "question", "source_document", "answer", "claims"}
        text = json.dumps(view)
        for hidden in [*(o.value for o in AnswerOrigin), *(r.value for r in RiskLevel), "answer_origin", "risk"]:
            assert hidden not in text
        assert assignment.level_of(it.item_id) in RiskLevel


def test_the_risk_assignment_has_its_own_hash():
    item_set = small_item_set()
    levels = {"item-001": "HIGH", "item-002": "LOW", "item-003": "MEDIUM"}
    assignment = build_risk_assignment(item_set, levels)
    assert RISK_ASSIGNMENT_SCHEMA_VERSION == "validation-risk-assignment/1"
    assert assignment.content_hash == plain_hash(
        {"schema_version": "validation-risk-assignment/1", "item_set_content_hash": item_set.content_hash, "levels": levels}
    )
    assert assignment.items_at(RiskLevel.HIGH) == ("item-001",)
    other = build_risk_assignment(item_set, dict(levels, **{"item-001": "LOW"}))
    assert other.content_hash != assignment.content_hash
    assert item_set.content_hash == small_item_set().content_hash
    assert risk_assignment_from_payload(item_set, assignment.payload()).content_hash == assignment.content_hash


@pytest.mark.parametrize(
    "levels",
    [
        {"item-001": "HIGH", "item-002": "LOW"},
        {"item-001": "HIGH", "item-002": "LOW", "item-003": "LOW", "item-004": "LOW"},
        {"item-001": "high", "item-002": "LOW", "item-003": "LOW"},
        {"item-001": "CRITICAL", "item-002": "LOW", "item-003": "LOW"},
    ],
)
def test_risk_assignment_refusals(levels):
    with pytest.raises(ItemSetError):
        build_risk_assignment(small_item_set(), levels)


def test_a_risk_payload_for_another_item_set_is_refused():
    item_set = small_item_set()
    payload = build_risk_assignment(item_set, {"item-001": "LOW", "item-002": "LOW", "item-003": "LOW"}).payload()
    payload["item_set_content_hash"] = "0" * 64
    with pytest.raises(ItemSetError, match="item set"):
        risk_assignment_from_payload(item_set, payload)


def test_the_label_set_rolls_up_answers_and_counts():
    label_set = small_label_set()
    assert LABEL_SET_SCHEMA_VERSION == "validation-labels/1"
    assert dict(label_set.answer_labels) == {
        "item-001": AnswerLabel.GOOD,
        "item-002": AnswerLabel.BAD,
        "item-003": AnswerLabel.EXCLUDED_UNCLEAR,
    }
    assert (label_set.good_count, label_set.bad_count, label_set.excluded_unclear_count) == (1, 1, 1)
    assert label_set.annotator_count == 2 and label_set.disagreement_count == 1
    assert label_set.item_set_content_hash == label_set.item_set.content_hash


def test_percentage_agreement_and_cohen_kappa_are_exact():
    label_set = small_label_set()
    a = ["supported", "supported", "contradicted", "unclear"]
    b = ["supported", "supported", "contradicted", "supported"]
    p_o = Fraction(3, 4)
    p_e = sum(Fraction(a.count(k), 4) * Fraction(b.count(k), 4) for k in set(a) | set(b))
    result = label_set.agreement
    assert result.percent_agreement == float(p_o)
    assert result.cohen_kappa_status is KappaStatus.DEFINED
    assert result.cohen_kappa == float((p_o - p_e) / (1 - p_e))


def test_kappa_is_undefined_when_expected_agreement_is_one():
    item_set = build_item_set([item(1), item(2)])
    label_set = build_label_set(
        item_set,
        [agreed("item-001", "c1", "supported"), agreed("item-002", "c1", "supported")],
        annotators=("ann-a", "ann-b"),
        label_origin="human",
        annotation_isolation_attested=True,
    )
    assert label_set.agreement.percent_agreement == 1.0
    assert label_set.agreement.cohen_kappa is None
    assert label_set.agreement.cohen_kappa_status is KappaStatus.UNDEFINED_EXPECTED_AGREEMENT_ONE


def test_three_annotators_use_the_mean_of_the_pairwise_kappas():
    item_set = build_item_set([item(1), item(2), item(3)])
    names = ("ann-a", "ann-b", "ann-c")
    rows = {
        "item-001": {"ann-a": "supported", "ann-b": "supported", "ann-c": "supported"},
        "item-002": {"ann-a": "contradicted", "ann-b": "contradicted", "ann-c": "supported"},
        "item-003": {"ann-a": "supported", "ann-b": "contradicted", "ann-c": "contradicted"},
    }
    annotations = [
        ClaimAnnotation(
            item_id,
            "c1",
            labels,
            "contradicted" if item_id != "item-001" else "supported",
            ResolutionMethod.NOT_NEEDED if len(set(labels.values())) == 1 else ResolutionMethod.ADJUDICATION,
            None if len(set(labels.values())) == 1 else "adjudication-7",
        )
        for item_id, labels in rows.items()
    ]
    result = agreement(names, annotations)

    def kappa(x, y):
        p_o = Fraction(sum(1 for i in rows if rows[i][x] == rows[i][y]), 3)
        p_e = sum(
            Fraction(sum(1 for i in rows if rows[i][x] == k), 3) * Fraction(sum(1 for i in rows if rows[i][y] == k), 3)
            for k in ("supported", "contradicted")
        )
        return (p_o - p_e) / (1 - p_e)

    expected = (kappa("ann-a", "ann-b") + kappa("ann-a", "ann-c") + kappa("ann-b", "ann-c")) / 3
    assert result.percent_agreement == float(Fraction(1, 3))
    assert result.cohen_kappa == float(expected)
    assert build_label_set(item_set, annotations, annotators=names, label_origin="human", annotation_isolation_attested=True)


def label_refusal(fragment, *, annotations=None, **overrides):
    item_set = small_item_set()
    base = list(small_label_set(item_set).annotations)
    kwargs = dict(annotators=("ann-a", "ann-b"), label_origin="human", annotation_isolation_attested=True)
    kwargs.update(overrides)
    with pytest.raises(LabelSetError, match=fragment):
        build_label_set(item_set, annotations if annotations is not None else base, **kwargs)


def test_label_set_refusals():
    assert MIN_ANNOTATORS == 2
    base = list(small_label_set().annotations)
    label_refusal("human", label_origin="model")
    label_refusal("human", label_origin="judge")
    label_refusal("isolation", annotation_isolation_attested=False)
    label_refusal("at least 2 annotators", annotators=("ann-a",), annotations=[
        replace(a, annotator_labels={"ann-a": a.final_label}, resolution_method=ResolutionMethod.NOT_NEEDED, resolution_ref=None)
        for a in base
    ])
    label_refusal("missing", annotations=base[:-1])
    label_refusal("more than once", annotations=base + [base[0]])
    label_refusal("not in the item set", annotations=base + [agreed("item-009", "c1", "supported")])
    label_refusal("not in the item set", annotations=base + [agreed("item-001", "c9", "supported")])
    label_refusal("annotators", annotations=[replace(base[0], annotator_labels={"ann-a": "supported"})] + base[1:])
    label_refusal("annotators", annotations=[replace(base[0], annotator_labels={"ann-a": "supported", "ann-b": "supported", "ann-x": "supported"})] + base[1:])
    label_refusal("label", annotations=[replace(base[0], annotator_labels={"ann-a": "SUPPORTED", "ann-b": "supported"})] + base[1:])
    label_refusal("final", annotations=[replace(base[0], final_label="entailment")] + base[1:])
    label_refusal("resolution", annotations=base[:3] + [replace(base[3], resolution_method=ResolutionMethod.NOT_NEEDED, resolution_ref=None)])
    label_refusal("resolution", annotations=base[:3] + [replace(base[3], resolution_ref=None)])
    label_refusal("needs a recorded human resolution", annotations=base[:3] + [replace(base[3], resolution_method=ResolutionMethod.NOT_NEEDED)])
    label_refusal("resolution", annotations=base[:3] + [replace(base[3], resolution_ref="  ")])
    label_refusal("resolution", annotations=[replace(base[0], resolution_method=ResolutionMethod.DISCUSSION, resolution_ref="x")] + base[1:])
    label_refusal("agreed", annotations=[replace(base[0], final_label="contradicted")] + base[1:])
    label_refusal("resolution", annotations=base[:3] + [replace(base[3], resolution_method="DISCUSSION")])


def test_every_label_and_resolution_binds_the_label_hash():
    base = small_label_set()
    changes = [
        [replace(base.annotations[0], final_label="unclear", annotator_labels={"ann-a": "unclear", "ann-b": "unclear"})],
        [replace(base.annotations[3], resolution_ref="resolution-note-2")],
        [replace(base.annotations[3], resolution_method=ResolutionMethod.ADJUDICATION)],
        [replace(base.annotations[3], final_label="supported")],
    ]
    for change in changes:
        replaced = {(a.item_id, a.claim_id): a for a in base.annotations}
        for new in change:
            replaced[(new.item_id, new.claim_id)] = new
        other = build_label_set(
            base.item_set, list(replaced.values()), annotators=("ann-a", "ann-b"), label_origin="human",
            annotation_isolation_attested=True,
        )
        assert other.content_hash != base.content_hash
    renamed = build_label_set(
        base.item_set,
        [
            replace(a, annotator_labels={("ann-z" if k == "ann-b" else k): v for k, v in dict(a.annotator_labels).items()})
            for a in base.annotations
        ],
        annotators=("ann-a", "ann-z"),
        label_origin="human",
        annotation_isolation_attested=True,
    )
    assert renamed.content_hash != base.content_hash


def test_the_label_payload_round_trips_and_is_strict():
    label_set = small_label_set()
    payload = label_set.payload()
    assert payload["schema_version"] == "validation-labels/1"
    assert payload["item_set_content_hash"] == label_set.item_set.content_hash
    assert label_set.content_hash == plain_hash(payload)
    assert label_set_from_payload(label_set.item_set, payload).content_hash == label_set.content_hash

    def broken(mutate, fragment):
        candidate = copy.deepcopy(payload)
        mutate(candidate)
        with pytest.raises(LabelSetError, match=fragment):
            label_set_from_payload(label_set.item_set, candidate)

    broken(lambda p: p.update(item_set_content_hash="0" * 64), "item set")
    broken(lambda p: p.update(schema_version="validation-labels/2"), "schema_version")
    broken(lambda p: p.update(expected_answer="x"), "fields")
    broken(lambda p: p["claims"][0].update(judge_verdict="SUPPORTED"), "fields")
    broken(lambda p: p.pop("percent_agreement"), "fields")
    broken(lambda p: p.pop("cohen_kappa_status"), "fields")
    broken(lambda p: p.update(cohen_kappa_status="UNKNOWN"), "cohen_kappa_status")
    broken(lambda p: p.update(cohen_kappa=None), "cohen_kappa")
    broken(lambda p: p.update(cohen_kappa=0.5), "cohen_kappa")
    broken(lambda p: p.update(percent_agreement=0.5), "percent_agreement")
    broken(lambda p: p.update(percent_agreement="0.75"), "percent_agreement")
    broken(lambda p: p["answers"][0].update(answer_label="BAD"), "answer_label")
    broken(lambda p: p["answers"].pop(), "answers")
    broken(lambda p: p["claims"][0].update(disagreement=True), "disagreement")
    broken(lambda p: p.update(label_origin="model"), "human")
    broken(lambda p: p.update(annotation_isolation_attested="yes"), "isolation")
    broken(lambda p: p.update(annotator_count=3), "annotator_count")


def test_an_undefined_kappa_payload_is_accepted_and_a_contradicting_value_refused():
    item_set = build_item_set([item(1)])
    label_set = build_label_set(
        item_set, [agreed("item-001", "c1", "supported")], annotators=("ann-a", "ann-b"), label_origin="human",
        annotation_isolation_attested=True,
    )
    payload = label_set.payload()
    assert payload["cohen_kappa"] is None and payload["cohen_kappa_status"] == "UNDEFINED_EXPECTED_AGREEMENT_ONE"
    assert label_set_from_payload(item_set, payload).agreement.cohen_kappa is None
    payload["cohen_kappa"] = 1.0
    with pytest.raises(LabelSetError, match="cohen_kappa"):
        label_set_from_payload(item_set, payload)
    payload["cohen_kappa"] = None
    payload["cohen_kappa_status"] = "DEFINED"
    with pytest.raises(LabelSetError, match="cohen_kappa"):
        label_set_from_payload(item_set, payload)


def test_the_new_modules_are_pure():
    import ast
    import pathlib

    allowed_external = {"__future__", "collections", "collections.abc", "dataclasses", "datetime", "enum", "fractions",
                        "hashlib", "itertools", "json", "math", "numbers", "typing"}
    for name in ("canonical", "item_set", "labels", "strata", "derivation", "external"):
        path = pathlib.Path(f"src/ai_eval_platform/validation/{name}.py")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert {alias.name for alias in node.names} <= allowed_external, path
            elif isinstance(node, ast.ImportFrom):
                module = "." * node.level + (node.module or "")
                assert module in allowed_external or (node.level == 1 and node.module) or module == "..statistics.confidence", (path, module)
            elif isinstance(node, ast.Name):
                assert node.id not in {"open", "print", "input", "__import__", "eval", "exec"}, path
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {"now", "utcnow", "today", "getenv", "time", "monotonic"}, (path, node.func.attr)
            elif isinstance(node, ast.Attribute):
                assert node.attr != "environ", path
