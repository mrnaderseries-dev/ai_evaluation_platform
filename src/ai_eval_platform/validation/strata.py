"""Per-risk-level evidence: answer labels plus judge outcomes to counts and origins (plan 5.4, E8, F2, F4)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .item_set import AnswerOrigin, ItemSet, RiskAssignment, RiskLevel
from .judge_outcomes import AnswerLabel, AnswerObservation, JudgeOutcome, StratumCounts, count_outcomes


class StratumEvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class JudgeReceipt:
    item_id: str
    outcome: JudgeOutcome
    ambiguous_verdict_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, str) or not self.item_id:
            raise StratumEvidenceError("a receipt needs a non-empty item_id.")
        if not isinstance(self.outcome, JudgeOutcome):
            raise StratumEvidenceError("a receipt outcome must be a JudgeOutcome.")
        if type(self.ambiguous_verdict_count) is not int or self.ambiguous_verdict_count < 0:
            raise StratumEvidenceError("ambiguous_verdict_count must be a non-negative integer.")


@dataclass(frozen=True)
class StratumEvidence:
    risk_level: RiskLevel
    item_ids: tuple[str, ...]
    counts: StratumCounts
    real_bad_answer_count: int
    planted_bad_answer_count: int
    synthetic_bad_answer_count: int
    unreadable_reply_count: int
    abstention_count: int
    ambiguous_answer_count: int


def stratum_evidence(
    item_set: ItemSet,
    risk_assignment: RiskAssignment,
    answer_labels: Mapping[str, AnswerLabel],
    receipts: Sequence[JudgeReceipt],
    risk_level: RiskLevel | str,
) -> StratumEvidence:
    if risk_assignment.item_set_content_hash != item_set.content_hash:
        raise StratumEvidenceError("the risk assignment belongs to another item set.")
    if set(answer_labels) != set(item_set.item_ids):
        raise StratumEvidenceError("answer labels must cover exactly the items of the item set.")
    level = RiskLevel(risk_level)
    ids = risk_assignment.items_at(level)
    by_item = {}
    for receipt in receipts:
        if not isinstance(receipt, JudgeReceipt):
            raise StratumEvidenceError("every receipt must be a JudgeReceipt.")
        if receipt.item_id in by_item:
            raise StratumEvidenceError("an item has more than one receipt.")
        by_item[receipt.item_id] = receipt
    if set(by_item) != set(ids):
        raise StratumEvidenceError("receipts must cover exactly the items assigned to this risk level.")

    observations = [
        AnswerObservation(item_id, answer_labels[item_id], by_item[item_id].outcome, by_item[item_id].ambiguous_verdict_count)
        for item_id in ids
    ]
    counts = count_outcomes(observations)
    bad_origins = [item_set.item(item_id).answer_origin for item_id in ids if answer_labels[item_id] is AnswerLabel.BAD]
    outcomes = [by_item[item_id].outcome for item_id in ids]
    return StratumEvidence(
        risk_level=level,
        item_ids=ids,
        counts=counts,
        real_bad_answer_count=bad_origins.count(AnswerOrigin.REAL_AGENT_OUTPUT),
        planted_bad_answer_count=bad_origins.count(AnswerOrigin.PLANTED_ERROR),
        synthetic_bad_answer_count=bad_origins.count(AnswerOrigin.SYNTHETIC_NO_PLANTED_ERROR),
        unreadable_reply_count=outcomes.count(JudgeOutcome.UNREADABLE),
        abstention_count=outcomes.count(JudgeOutcome.ABSTAIN),
        ambiguous_answer_count=outcomes.count(JudgeOutcome.AMBIGUOUS),
    )


__all__ = ["JudgeReceipt", "StratumEvidence", "StratumEvidenceError", "stratum_evidence"]
