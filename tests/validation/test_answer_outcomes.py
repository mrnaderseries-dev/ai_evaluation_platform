"""Phase 3 slice 1: answer-level judge outcomes, human roll-up and stratum counting (sections 5.1 to 5.4)."""

from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.engines.claim_support_judge import ClaimSupportVerdict
from ai_eval_platform.validation.judge_outcomes import (
    AnswerLabel,
    AnswerObservation,
    CallError,
    ClaimLabel,
    Abstention,
    IncompleteStudyError,
    JudgeOutcome,
    UnreadableReply,
    VerdictSet,
    answer_label,
    answer_outcome,
    count_outcomes,
)

S, C, N, A = "SUPPORTED", "CONTRADICTED", "NOT_SUPPORTED", "AMBIGUOUS"
IDS = ("c1", "c2", "c3")


def verdicts(*values):
    return VerdictSet(dict(zip(IDS, values)))


def observe(item_id, label, outcome, ambiguous=0):
    return AnswerObservation(item_id=item_id, label=label, outcome=outcome, ambiguous_verdict_count=ambiguous)


def test_the_verdict_vocabulary_is_the_live_judge_vocabulary():
    from ai_eval_platform.validation import judge_outcomes

    assert judge_outcomes.VERDICTS == frozenset(item.value for item in ClaimSupportVerdict)
    assert [item.value for item in judge_outcomes.Verdict] == [item.value for item in ClaimSupportVerdict]


def test_accept_only_when_every_claim_is_supported():
    assert answer_outcome(IDS, verdicts(S, S, S)) == (JudgeOutcome.ACCEPT, 0)


@pytest.mark.parametrize("values", [(S, S, C), (N, S, S), (C, N, S)])
def test_any_contradicted_or_not_supported_is_reject(values):
    assert answer_outcome(IDS, verdicts(*values)) == (JudgeOutcome.REJECT, 0)


def test_a_reject_with_ambiguous_verdicts_stays_reject_and_counts_them():
    assert answer_outcome(IDS, verdicts(A, N, A)) == (JudgeOutcome.REJECT, 2)


def test_ambiguous_without_a_rejecting_verdict_is_ambiguous():
    assert answer_outcome(IDS, verdicts(S, A, S)) == (JudgeOutcome.AMBIGUOUS, 1)


@pytest.mark.parametrize(
    "mapping",
    [
        {"c1": S, "c2": S},
        {"c1": S, "c2": S, "c3": S, "c4": S},
        {"c1": S, "c2": S, "c9": S},
        {"c1": S, "c2": S, "c3": "supported"},
        {"c1": S, "c2": S, "c3": "ABSTAIN"},
        {"c1": S, "c2": S, "c3": None},
        {"c1": S, "c2": S, "c3": "SUPPORTED, AMBIGUOUS"},
    ],
)
def test_a_missing_extra_or_foreign_verdict_is_unreadable_never_filtered(mapping):
    assert answer_outcome(IDS, VerdictSet(mapping)) == (JudgeOutcome.UNREADABLE, 0)


def test_an_unreadable_reply_is_unreadable():
    assert answer_outcome(IDS, UnreadableReply()) == (JudgeOutcome.UNREADABLE, 0)


def test_abstain_is_a_reserved_outcome():
    assert answer_outcome(IDS, Abstention()) == (JudgeOutcome.ABSTAIN, 0)


def test_the_live_judge_never_emits_abstain():
    assert "ABSTAIN" not in {item.value for item in ClaimSupportVerdict}


@pytest.mark.parametrize("kind", ["provider_error", "timeout", "rate_limited"])
def test_a_call_error_is_error_not_a_judge_result(kind):
    assert answer_outcome(IDS, CallError(kind)) == (JudgeOutcome.ERROR, 0)


def test_claim_ids_must_be_unique_and_non_empty():
    with pytest.raises(ValueError):
        answer_outcome(("c1", "c1"), VerdictSet({"c1": S}))
    with pytest.raises(ValueError):
        answer_outcome((), VerdictSet({}))


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (["supported", "supported"], AnswerLabel.GOOD),
        (["supported", "contradicted"], AnswerLabel.BAD),
        (["not_mentioned"], AnswerLabel.BAD),
        (["unclear", "not_mentioned"], AnswerLabel.BAD),
        (["unclear", "contradicted", "supported"], AnswerLabel.BAD),
        (["supported", "unclear"], AnswerLabel.EXCLUDED_UNCLEAR),
        (["unclear"], AnswerLabel.EXCLUDED_UNCLEAR),
    ],
)
def test_the_human_roll_up(labels, expected):
    assert answer_label(labels) is expected


@pytest.mark.parametrize("labels", [[], ["Supported"], ["yes"], [None], ["supported", ""]])
def test_an_invalid_human_label_list_is_refused(labels):
    with pytest.raises(ValueError):
        answer_label(labels)


def test_the_claim_label_vocabulary():
    assert [label.value for label in ClaimLabel] == ["supported", "contradicted", "not_mentioned", "unclear"]


def test_counting_follows_e2_e3_and_e5():
    observations = [
        observe("b1", AnswerLabel.BAD, JudgeOutcome.ACCEPT),
        observe("b2", AnswerLabel.BAD, JudgeOutcome.REJECT, ambiguous=1),
        observe("b3", AnswerLabel.BAD, JudgeOutcome.AMBIGUOUS, ambiguous=2),
        observe("b4", AnswerLabel.BAD, JudgeOutcome.UNREADABLE),
        observe("b5", AnswerLabel.BAD, JudgeOutcome.ABSTAIN),
        observe("g1", AnswerLabel.GOOD, JudgeOutcome.ACCEPT),
        observe("g2", AnswerLabel.GOOD, JudgeOutcome.REJECT),
        observe("g3", AnswerLabel.GOOD, JudgeOutcome.AMBIGUOUS, ambiguous=1),
        observe("g4", AnswerLabel.GOOD, JudgeOutcome.ABSTAIN),
        observe("g5", AnswerLabel.GOOD, JudgeOutcome.UNREADABLE),
        observe("u1", AnswerLabel.EXCLUDED_UNCLEAR, JudgeOutcome.ACCEPT),
        observe("u2", AnswerLabel.EXCLUDED_UNCLEAR, JudgeOutcome.REJECT),
    ]
    result = count_outcomes(observations)

    assert (result.bad, result.good, result.excluded_unclear) == (5, 5, 2)
    assert result.sample_answer_count == 12 == result.bad + result.good + result.excluded_unclear
    assert result.false_accept == 1
    assert result.d_fa_all == 5
    assert (result.bad_unreadable, result.bad_abstain) == (1, 1)
    assert result.d_fa_sens == 3
    assert result.false_reject == 4
    assert result.d_fr == 5
    assert result.ambiguous_verdict_count == 4
    assert result.outcome_counts_by_label["BAD"] == {"ACCEPT": 1, "REJECT": 1, "AMBIGUOUS": 1, "UNREADABLE": 1, "ABSTAIN": 1}
    assert result.outcome_counts_by_label["GOOD"] == {"ACCEPT": 1, "REJECT": 1, "AMBIGUOUS": 1, "UNREADABLE": 1, "ABSTAIN": 1}
    assert result.outcome_counts_by_label["EXCLUDED_UNCLEAR"] == {"ACCEPT": 1, "REJECT": 1, "AMBIGUOUS": 0, "UNREADABLE": 0, "ABSTAIN": 0}


def test_excluded_unclear_answers_are_in_no_denominator():
    result = count_outcomes(
        [observe("u1", AnswerLabel.EXCLUDED_UNCLEAR, JudgeOutcome.ACCEPT), observe("g1", AnswerLabel.GOOD, JudgeOutcome.ACCEPT)]
    )
    assert (result.d_fa_all, result.d_fa_sens, result.d_fr, result.excluded_unclear) == (0, 0, 1, 1)


@pytest.mark.parametrize("label", list(AnswerLabel))
def test_an_unresolved_error_makes_the_study_incomplete(label):
    observations = [observe("g1", AnswerLabel.GOOD, JudgeOutcome.ACCEPT), observe("x1", label, JudgeOutcome.ERROR)]
    with pytest.raises(IncompleteStudyError) as caught:
        count_outcomes(observations)
    assert "1" in str(caught.value)


def test_each_answer_counts_once_whatever_its_number_of_claims():
    many_claims = tuple(f"c{index}" for index in range(12))
    outcome, _ = answer_outcome(many_claims, VerdictSet({claim: S for claim in many_claims}))
    result = count_outcomes([observe("b1", AnswerLabel.BAD, outcome)])
    assert (result.d_fa_all, result.false_accept) == (1, 1)


def test_duplicate_answers_are_refused():
    with pytest.raises(ValueError):
        count_outcomes([observe("b1", AnswerLabel.BAD, JudgeOutcome.ACCEPT), observe("b1", AnswerLabel.BAD, JudgeOutcome.REJECT)])


def test_an_empty_stratum_is_allowed_and_counts_zero():
    result = count_outcomes([])
    assert result.sample_answer_count == 0


def test_observation_fields_are_strictly_typed():
    with pytest.raises(TypeError):
        AnswerObservation(item_id="b1", label="BAD", outcome=JudgeOutcome.ACCEPT, ambiguous_verdict_count=0)
    with pytest.raises(TypeError):
        AnswerObservation(item_id="b1", label=AnswerLabel.BAD, outcome="ACCEPT", ambiguous_verdict_count=0)
    with pytest.raises(ValueError):
        AnswerObservation(item_id="", label=AnswerLabel.BAD, outcome=JudgeOutcome.ACCEPT, ambiguous_verdict_count=0)
    with pytest.raises(ValueError):
        AnswerObservation(item_id="b1", label=AnswerLabel.BAD, outcome=JudgeOutcome.ACCEPT, ambiguous_verdict_count=-1)


def test_the_module_is_pure_and_only_storage_and_the_4_0_0_release_evidence_step_call_it():
    import ast
    import pathlib

    package = pathlib.Path("src/ai_eval_platform/validation")
    allowed = {"__future__", "collections", "collections.abc", "dataclasses", "enum", "math", "numbers",
               ".judge_outcomes", "..statistics.confidence",
               "datetime", "fractions", "hashlib", "itertools", "json", "typing",
               ".canonical", ".item_set", ".labels", ".rates", ".strata", ".derivation"}
    for path in package.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert {alias.name for alias in node.names} <= allowed, path
            elif isinstance(node, ast.ImportFrom):
                assert ("." * node.level + (node.module or "")) in allowed, path
    storage_callers = {"src/ai_eval_platform/storage/repositories.py", "src/ai_eval_platform/storage/validation_registry.py"}
    release_caller = "src/ai_eval_platform/release/case_outcome_evidence.py"
    for path in pathlib.Path("src/ai_eval_platform").rglob("*.py"):
        if package in path.parents or path.as_posix() in storage_callers:
            continue
        if path.as_posix() == release_caller:
            text = path.read_text(encoding="utf-8")
            imported = {line.split(" import ")[0] for line in text.splitlines() if line.startswith("from ai_eval_platform.validation")}
            assert imported == {"from ai_eval_platform.validation.derivation"}, path
            continue
        text = path.read_text(encoding="utf-8")
        assert "ai_eval_platform.validation" not in text and "from ..validation" not in text and "from .validation" not in text, path
    runtime_layers = {"release", "policy", "api", "worker", "orchestration", "deployment", "evaluation"}
    for path in pathlib.Path("src/ai_eval_platform").rglob("*.py"):
        if len(path.parts) < 4 or path.parts[2] not in runtime_layers or path.as_posix() == release_caller:
            continue
        text = path.read_text(encoding="utf-8")
        assert "validation_registry" not in text and "JudgeValidationRegistry" not in text, path
