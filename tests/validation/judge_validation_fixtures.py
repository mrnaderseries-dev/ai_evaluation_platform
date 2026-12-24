"""Small invented fixtures for the judge validation tests. No real data."""

from __future__ import annotations

import hashlib

from ai_eval_platform.validation.item_set import (
    AnswerOrigin,
    ItemClaim,
    SourceDocument,
    ValidationItem,
    build_item_set,
    build_risk_assignment,
)
from ai_eval_platform.validation.labels import ClaimAnnotation, ResolutionMethod, build_label_set


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def document(index: int, text: str | None = None) -> SourceDocument:
    body = text if text is not None else f"Invented document number {index}. The lamp is blue."
    return SourceDocument(document_id=f"doc-{index}", content_hash=sha(body), text=body)


def item(index: int, *, origin=AnswerOrigin.REAL_AGENT_OUTPUT, claims=1, text=None) -> ValidationItem:
    return ValidationItem(
        item_id=f"item-{index:03d}",
        question=f"What colour is lamp {index}?",
        source_document=document(index, text),
        answer=f"Lamp {index} is blue.",
        answer_origin=origin,
        claims=tuple(ItemClaim(claim_id=f"c{n}", text=f"Lamp {index} is blue, part {n}.") for n in range(1, claims + 1)),
    )


def agreed(item_id, claim_id, label, annotators=("ann-a", "ann-b")) -> ClaimAnnotation:
    return ClaimAnnotation(
        item_id=item_id,
        claim_id=claim_id,
        annotator_labels={name: label for name in annotators},
        final_label=label,
        resolution_method=ResolutionMethod.NOT_NEEDED,
        resolution_ref=None,
    )


def small_item_set():
    return build_item_set(
        [
            item(1, claims=2),
            item(2, origin=AnswerOrigin.PLANTED_ERROR),
            item(3, origin=AnswerOrigin.SYNTHETIC_NO_PLANTED_ERROR),
        ]
    )


def small_label_set(item_set=None):
    item_set = item_set or small_item_set()
    annotations = [
        agreed("item-001", "c1", "supported"),
        agreed("item-001", "c2", "supported"),
        agreed("item-002", "c1", "contradicted"),
        ClaimAnnotation(
            item_id="item-003",
            claim_id="c1",
            annotator_labels={"ann-a": "unclear", "ann-b": "supported"},
            final_label="unclear",
            resolution_method=ResolutionMethod.DISCUSSION,
            resolution_ref="resolution-note-1",
        ),
    ]
    return build_label_set(
        item_set, annotations, annotators=("ann-a", "ann-b"), label_origin="human", annotation_isolation_attested=True
    )


def study_items(bad: int, good: int, *, bad_origin=AnswerOrigin.REAL_AGENT_OUTPUT, extra_planted_bad: int = 0):
    items = []
    labels = []
    index = 0
    for _ in range(bad):
        index += 1
        items.append(item(index, origin=bad_origin))
        labels.append(agreed(f"item-{index:03d}", "c1", "contradicted"))
    for _ in range(extra_planted_bad):
        index += 1
        items.append(item(index, origin=AnswerOrigin.PLANTED_ERROR))
        labels.append(agreed(f"item-{index:03d}", "c1", "contradicted"))
    for _ in range(good):
        index += 1
        items.append(item(index))
        labels.append(agreed(f"item-{index:03d}", "c1", "supported"))
    item_set = build_item_set(items)
    label_set = build_label_set(
        item_set, labels, annotators=("ann-a", "ann-b"), label_origin="human", annotation_isolation_attested=True
    )
    return item_set, label_set


def all_at(item_set, level):
    return build_risk_assignment(item_set, {it.item_id: level for it in item_set.items})
