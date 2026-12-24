"""Answer-level judge outcomes, the human answer roll-up and stratum counting (plan 5.1 to 5.4)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum


class Verdict(StrEnum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    AMBIGUOUS = "AMBIGUOUS"


VERDICTS = frozenset(item.value for item in Verdict)
_REJECTING = frozenset({Verdict.CONTRADICTED.value, Verdict.NOT_SUPPORTED.value})


class ClaimLabel(StrEnum):
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    NOT_MENTIONED = "not_mentioned"
    UNCLEAR = "unclear"


class AnswerLabel(StrEnum):
    GOOD = "GOOD"
    BAD = "BAD"
    EXCLUDED_UNCLEAR = "EXCLUDED_UNCLEAR"


class JudgeOutcome(StrEnum):
    ACCEPT = "ACCEPT"
    REJECT = "REJECT"
    AMBIGUOUS = "AMBIGUOUS"
    UNREADABLE = "UNREADABLE"
    ABSTAIN = "ABSTAIN"
    ERROR = "ERROR"


JUDGE_RESULT_OUTCOMES = (
    JudgeOutcome.ACCEPT,
    JudgeOutcome.REJECT,
    JudgeOutcome.AMBIGUOUS,
    JudgeOutcome.UNREADABLE,
    JudgeOutcome.ABSTAIN,
)


class IncompleteStudyError(ValueError):
    pass


@dataclass(frozen=True)
class VerdictSet:
    verdicts: Mapping[str, object]


@dataclass(frozen=True)
class UnreadableReply:
    pass


@dataclass(frozen=True)
class Abstention:
    pass


@dataclass(frozen=True)
class CallError:
    kind: str


JudgeResult = VerdictSet | UnreadableReply | Abstention | CallError


def answer_label(final_claim_labels: Sequence[str]) -> AnswerLabel:
    labels = list(final_claim_labels)
    if not labels:
        raise ValueError("an answer needs at least one final claim label.")
    allowed = {label.value for label in ClaimLabel}
    if not all(isinstance(label, str) and label in allowed for label in labels):
        raise ValueError("a final claim label is outside supported, contradicted, not_mentioned, unclear.")
    if any(label in {ClaimLabel.CONTRADICTED.value, ClaimLabel.NOT_MENTIONED.value} for label in labels):
        return AnswerLabel.BAD
    if all(label == ClaimLabel.SUPPORTED.value for label in labels):
        return AnswerLabel.GOOD
    return AnswerLabel.EXCLUDED_UNCLEAR


def answer_outcome(claim_ids: Sequence[str], result: JudgeResult) -> tuple[JudgeOutcome, int]:
    ids = list(claim_ids)
    if not ids or len(set(ids)) != len(ids) or not all(isinstance(claim_id, str) and claim_id for claim_id in ids):
        raise ValueError("claim ids must be a non-empty sequence of unique, non-empty strings.")

    if isinstance(result, CallError):
        return JudgeOutcome.ERROR, 0
    if isinstance(result, UnreadableReply):
        return JudgeOutcome.UNREADABLE, 0
    if isinstance(result, Abstention):
        return JudgeOutcome.ABSTAIN, 0
    if not isinstance(result, VerdictSet):
        raise TypeError("the judge result must be a VerdictSet, UnreadableReply, Abstention or CallError.")

    verdicts = result.verdicts
    if set(verdicts) != set(ids) or len(verdicts) != len(ids):
        return JudgeOutcome.UNREADABLE, 0
    values = [verdicts[claim_id] for claim_id in ids]
    if not all(isinstance(value, str) and value in VERDICTS for value in values):
        return JudgeOutcome.UNREADABLE, 0

    ambiguous = sum(1 for value in values if value == Verdict.AMBIGUOUS.value)
    if any(value in _REJECTING for value in values):
        return JudgeOutcome.REJECT, ambiguous
    if ambiguous:
        return JudgeOutcome.AMBIGUOUS, ambiguous
    return JudgeOutcome.ACCEPT, 0


@dataclass(frozen=True)
class AnswerObservation:
    item_id: str
    label: AnswerLabel
    outcome: JudgeOutcome
    ambiguous_verdict_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, str):
            raise TypeError("item_id must be a string.")
        if not self.item_id:
            raise ValueError("item_id must not be empty.")
        if not isinstance(self.label, AnswerLabel):
            raise TypeError("label must be an AnswerLabel.")
        if not isinstance(self.outcome, JudgeOutcome):
            raise TypeError("outcome must be a JudgeOutcome.")
        if type(self.ambiguous_verdict_count) is not int:
            raise TypeError("ambiguous_verdict_count must be an integer.")
        if self.ambiguous_verdict_count < 0:
            raise ValueError("ambiguous_verdict_count must not be negative.")


@dataclass(frozen=True)
class StratumCounts:
    bad: int
    good: int
    excluded_unclear: int
    false_accept: int
    false_reject: int
    bad_unreadable: int
    bad_abstain: int
    ambiguous_verdict_count: int
    outcome_counts_by_label: Mapping[str, Mapping[str, int]]

    @property
    def d_fa_all(self) -> int:
        return self.bad

    @property
    def d_fa_sens(self) -> int:
        return self.bad - self.bad_unreadable - self.bad_abstain

    @property
    def d_fr(self) -> int:
        return self.good

    @property
    def sample_answer_count(self) -> int:
        return self.bad + self.good + self.excluded_unclear


def count_outcomes(observations: Sequence[AnswerObservation]) -> StratumCounts:
    seen: set[str] = set()
    errors = 0
    for observation in observations:
        if not isinstance(observation, AnswerObservation):
            raise TypeError("every observation must be an AnswerObservation.")
        if observation.item_id in seen:
            raise ValueError("an answer appears more than once; each answer counts once.")
        seen.add(observation.item_id)
        if observation.outcome is JudgeOutcome.ERROR:
            errors += 1
    if errors:
        raise IncompleteStudyError(
            f"{errors} answers have an unresolved ERROR; the study is incomplete and no record can be created."
        )

    table = {label.value: {outcome.value: 0 for outcome in JUDGE_RESULT_OUTCOMES} for label in AnswerLabel}
    for observation in observations:
        table[observation.label.value][observation.outcome.value] += 1

    bad = table[AnswerLabel.BAD.value]
    good = table[AnswerLabel.GOOD.value]
    return StratumCounts(
        bad=sum(bad.values()),
        good=sum(good.values()),
        excluded_unclear=sum(table[AnswerLabel.EXCLUDED_UNCLEAR.value].values()),
        false_accept=bad[JudgeOutcome.ACCEPT.value],
        false_reject=sum(good.values()) - good[JudgeOutcome.ACCEPT.value],
        bad_unreadable=bad[JudgeOutcome.UNREADABLE.value],
        bad_abstain=bad[JudgeOutcome.ABSTAIN.value],
        ambiguous_verdict_count=sum(observation.ambiguous_verdict_count for observation in observations),
        outcome_counts_by_label=table,
    )


__all__ = [
    "Abstention",
    "AnswerLabel",
    "AnswerObservation",
    "CallError",
    "ClaimLabel",
    "IncompleteStudyError",
    "JUDGE_RESULT_OUTCOMES",
    "JudgeOutcome",
    "JudgeResult",
    "StratumCounts",
    "UnreadableReply",
    "VERDICTS",
    "Verdict",
    "VerdictSet",
    "answer_label",
    "answer_outcome",
    "count_outcomes",
]
