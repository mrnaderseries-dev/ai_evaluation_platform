from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import replace
from itertools import combinations_with_replacement, permutations
from pathlib import Path

import pytest

from ai_eval_platform.evaluation import investigation
from ai_eval_platform.evaluation.agent_failure import AgentFailureCode, DetailCode
from ai_eval_platform.evaluation.investigation import (
    ControlKind,
    Experiment,
    ExperimentResult,
    FailingVersion,
    InvestigationReason,
    InvestigationStop,
    Knowledge,
    NextStep,
    RequestOutcome,
    SeenFailure,
    StatementOrigin,
    Verdict,
    VerdictCode,
    Worth,
    decide_verdict,
    next_experiment,
    worth_investigating,
)
from ai_eval_platform.schemas.events.lifecycle_events import ClaimedStopCode, StopReason

NEW, OLD = FailingVersion.NEW, FailingVersion.OLD
SAME, OTHER, CONTROL = (
    Experiment.SAME_CASE,
    Experiment.OTHER_VERSION,
    Experiment.CONTROL_CASE,
)
ANSWERED_BEFORE, NOT_ASKED_BEFORE, NO_OTHER_CASE = (
    ControlKind.ANSWERED_BEFORE,
    ControlKind.NOT_ASKED_BEFORE,
    ControlKind.NONE,
)

ENVIRONMENT = VerdictCode.SUSPECT_ENVIRONMENT
NEW_VERSION = VerdictCode.SUSPECT_NEW_VERSION
OLD_VERSION = VerdictCode.SUSPECT_OLD_VERSION
NEVER_WORKED = VerdictCode.SUSPECT_VERSION_NEVER_WORKED
OLD_DEFECT = VerdictCode.SUSPECT_OLD_DEFECT_OR_CASE
UNSTABLE = VerdictCode.SUSPECT_UNSTABLE
NOT_REPRODUCED = VerdictCode.NOT_REPRODUCED
UNKNOWN = VerdictCode.UNKNOWN

FOUND = InvestigationStop.VERDICT_FOUND
NO_VERDICT = InvestigationStop.NO_VERDICT_POSSIBLE
LIMIT = InvestigationStop.LIMIT_REACHED
CONTRADICTORY = InvestigationStop.CONTRADICTORY_INPUT

SERVER_ERROR = SeenFailure(
    failure_code=AgentFailureCode.SERVER_ERROR, stop_reason=StopReason.AGENT_ERROR
)
CONNECTION_LOST = SeenFailure(
    failure_code=AgentFailureCode.CONNECTION_LOST, stop_reason=StopReason.AGENT_ERROR
)
MODEL_CLAIM = SeenFailure(
    stop_reason=StopReason.AGENT_ERROR,
    claimed_stop_code=ClaimedStopCode.MODEL_UNAVAILABLE,
)
MODEL_CLAIM_WITH_STEPS = replace(MODEL_CLAIM, steps_agree=True)
STEP_LIMIT = SeenFailure(stop_reason=StopReason.STEP_LIMIT)

LETTERS = "PFDL"


def _result(
    experiment: Experiment, letter: str, original: SeenFailure = SERVER_ERROR
) -> ExperimentResult:
    if letter == "P":
        return ExperimentResult(experiment, RequestOutcome.PASSED)
    if letter == "L":
        return ExperimentResult(experiment, RequestOutcome.NO_RESULT)
    return ExperimentResult(
        experiment,
        RequestOutcome.FAILED,
        original if letter == "F" else CONNECTION_LOST,
    )


def _known(
    control: str = "",
    same: str = "",
    other: str = "",
    *,
    failing: FailingVersion = NEW,
    original: SeenFailure = SERVER_ERROR,
    kind: ControlKind = ANSWERED_BEFORE,
) -> Knowledge:
    return Knowledge(
        original=original,
        failing_version=failing,
        control_kind=kind,
        results=tuple(
            _result(experiment, letter, original)
            for experiment, letters in ((CONTROL, control), (SAME, same), (OTHER, other))
            for letter in letters
        ),
    )


# P: answered, F: the same failure, D: a different failure, L: sent, result lost
VERDICT_TABLE = [
    (NEW, "", "", "", UNKNOWN),
    (NEW, "F", "", "", ENVIRONMENT),
    (NEW, "F", "FFF", "", ENVIRONMENT),
    (NEW, "F", "FFF", "PP", ENVIRONMENT),
    (NEW, "F", "PPP", "", ENVIRONMENT),
    (NEW, "D", "", "", UNKNOWN),
    (NEW, "D", "FFF", "PP", UNKNOWN),
    (NEW, "D", "PPP", "", UNKNOWN),
    (NEW, "L", "", "", UNKNOWN),
    (NEW, "L", "FFF", "PP", UNKNOWN),
    (NEW, "P", "", "", UNKNOWN),
    (NEW, "P", "F", "", UNKNOWN),
    (NEW, "P", "FF", "PP", UNKNOWN),
    (NEW, "P", "FFF", "", UNKNOWN),
    (NEW, "P", "FFF", "P", UNKNOWN),
    (NEW, "P", "FFF", "PP", NEW_VERSION),
    (NEW, "P", "FFF", "F", UNKNOWN),
    (NEW, "P", "FFF", "FF", OLD_DEFECT),
    (NEW, "P", "FFF", "PF", UNKNOWN),
    (NEW, "P", "FFF", "PD", UNKNOWN),
    (NEW, "P", "FFF", "FD", UNKNOWN),
    (NEW, "P", "FFF", "DD", UNKNOWN),
    (NEW, "P", "FFF", "PL", UNKNOWN),
    (NEW, "P", "FFF", "FL", UNKNOWN),
    (NEW, "P", "FFD", "PP", UNKNOWN),
    (NEW, "P", "FFL", "PP", UNKNOWN),
    (NEW, "P", "FFL", "FF", UNKNOWN),
    (NEW, "P", "DDD", "PP", UNKNOWN),
    (NEW, "P", "", "PP", UNKNOWN),
    (NEW, "P", "PF", "", UNSTABLE),
    (NEW, "P", "FP", "", UNSTABLE),
    (NEW, "P", "FFP", "", UNSTABLE),
    (NEW, "P", "PPF", "", UNSTABLE),
    (NEW, "P", "PFD", "", UNSTABLE),
    (NEW, "P", "PFL", "", UNSTABLE),
    (NEW, "P", "PF", "PP", UNSTABLE),
    (NEW, "P", "PD", "", UNKNOWN),
    (NEW, "P", "PPD", "", UNKNOWN),
    (NEW, "P", "P", "", UNKNOWN),
    (NEW, "P", "PP", "", UNKNOWN),
    (NEW, "P", "PPL", "", UNKNOWN),
    (NEW, "P", "PPP", "", NOT_REPRODUCED),
    (NEW, "P", "PPP", "FF", NOT_REPRODUCED),
    (NEW, "", "FFF", "PP", UNKNOWN),
    (NEW, "", "FFF", "FF", UNKNOWN),
    (NEW, "", "PF", "", UNKNOWN),
    (NEW, "", "PPP", "", UNKNOWN),
    (OLD, "F", "", "", ENVIRONMENT),
    (OLD, "P", "FFF", "PP", OLD_VERSION),
    (OLD, "P", "FFF", "P", UNKNOWN),
    (OLD, "P", "FFF", "PF", UNKNOWN),
    (OLD, "", "FFF", "PP", UNKNOWN),
    (OLD, "L", "FFF", "PP", UNKNOWN),
    (OLD, "P", "FFF", "FF", OLD_DEFECT),
    (OLD, "P", "PF", "", UNSTABLE),
    (OLD, "P", "PPP", "", NOT_REPRODUCED),
]


@pytest.mark.parametrize(("failing", "control", "same", "other", "code"), VERDICT_TABLE)
def test_verdict_table(failing, control, same, other, code):
    assert decide_verdict(_known(control, same, other, failing=failing)).code is code


FAILING_FIRST_CONTROL_TABLE = [
    ("F", "", "", UNKNOWN),
    ("F", "F", "", UNKNOWN),
    ("F", "FF", "PP", UNKNOWN),
    ("F", "FFF", "", UNKNOWN),
    ("F", "FFF", "P", UNKNOWN),
    ("F", "FFF", "PP", NEVER_WORKED),
    ("F", "FFF", "F", UNKNOWN),
    ("F", "FFF", "FF", ENVIRONMENT),
    ("F", "FFF", "PF", UNKNOWN),
    ("F", "FFF", "PD", UNKNOWN),
    ("F", "FFF", "FD", UNKNOWN),
    ("F", "FFF", "DD", UNKNOWN),
    ("F", "FFF", "PL", UNKNOWN),
    ("F", "FFF", "FL", UNKNOWN),
    ("F", "FFD", "PP", UNKNOWN),
    ("F", "FFL", "PP", UNKNOWN),
    ("F", "FFL", "FF", UNKNOWN),
    ("F", "DDD", "PP", UNKNOWN),
    ("F", "", "PP", UNKNOWN),
    ("F", "", "FF", UNKNOWN),
    ("F", "PF", "", UNSTABLE),
    ("F", "FFP", "", UNSTABLE),
    ("F", "PFD", "", UNSTABLE),
    ("F", "PF", "PP", UNSTABLE),
    ("F", "PP", "", UNKNOWN),
    ("F", "PPP", "", UNKNOWN),
    ("F", "PPP", "FF", UNKNOWN),
    ("F", "PPD", "", UNKNOWN),
    ("", "FFF", "PP", UNKNOWN),
    ("", "FFF", "FF", UNKNOWN),
    ("", "PF", "", UNKNOWN),
    ("", "PPP", "", UNKNOWN),
    ("D", "", "", UNKNOWN),
    ("D", "FFF", "PP", UNKNOWN),
    ("D", "FFF", "FF", UNKNOWN),
    ("D", "PF", "", UNKNOWN),
    ("L", "", "", UNKNOWN),
    ("L", "FFF", "PP", UNKNOWN),
    ("L", "FFF", "FF", UNKNOWN),
    ("L", "PF", "", UNKNOWN),
]


@pytest.mark.parametrize("failing", FailingVersion)
@pytest.mark.parametrize(
    ("control", "same", "other", "code"), FAILING_FIRST_CONTROL_TABLE
)
def test_verdict_table_of_a_control_not_asked_before(
    control, same, other, code, failing
):
    known = _known(control, same, other, failing=failing, kind=NOT_ASKED_BEFORE)

    assert decide_verdict(known).code is code


PASSING_CONTROL_TABLE = [
    (NEW, "FFF", "PP", NEW_VERSION),
    (OLD, "FFF", "PP", OLD_VERSION),
    (NEW, "FFF", "FF", OLD_DEFECT),
    (OLD, "FFF", "FF", OLD_DEFECT),
    (NEW, "FP", "", UNSTABLE),
    (OLD, "PPP", "", NOT_REPRODUCED),
    (NEW, "FFF", "PF", UNKNOWN),
    (NEW, "", "", UNKNOWN),
]


@pytest.mark.parametrize("kind", [ANSWERED_BEFORE, NOT_ASKED_BEFORE])
@pytest.mark.parametrize(("failing", "same", "other", "code"), PASSING_CONTROL_TABLE)
def test_a_passing_control_means_the_same_for_both_kinds(
    failing, same, other, code, kind
):
    known = _known("P", same, other, failing=failing, kind=kind)

    assert decide_verdict(known).code is code


@pytest.mark.parametrize("same", ["", "FFF", "PP", "PPP", "PF"])
@pytest.mark.parametrize("other", ["", "PP", "FF"])
def test_without_a_control_case_the_verdict_is_unknown(same, other):
    known = _known("", same, other, kind=NO_OTHER_CASE)

    assert decide_verdict(known).code is UNKNOWN


def _play(
    control: str,
    same: str,
    other: str,
    *,
    limit: int,
    has_other_version: bool = True,
    failing: FailingVersion = NEW,
    kind: ControlKind = ANSWERED_BEFORE,
) -> tuple[str, Knowledge, NextStep]:
    letters = {CONTROL: iter(control), SAME: iter(same), OTHER: iter(other)}
    names = {CONTROL: "C", SAME: "S", OTHER: "O"}
    known = _known(failing=failing, kind=kind)
    sent = ""

    while True:
        step = next_experiment(
            known,
            requests_left=limit - len(sent),
            has_other_version=has_other_version,
        )
        if step.experiment is None:
            return sent, known, step
        sent += names[step.experiment]
        letter = next(letters[step.experiment])
        known = replace(
            known, results=(*known.results, _result(step.experiment, letter))
        )


# control, same case, other version, limit, requests in order, stop, verdict
ORDER_TABLE = [
    ("F", "", "", 0, "", LIMIT, UNKNOWN),
    ("F", "", "", 1, "C", FOUND, ENVIRONMENT),
    ("F", "", "", 6, "C", FOUND, ENVIRONMENT),
    ("F", "", "", 7, "C", FOUND, ENVIRONMENT),
    ("D", "", "", 6, "C", NO_VERDICT, UNKNOWN),
    ("L", "", "", 6, "C", NO_VERDICT, UNKNOWN),
    ("P", "FFF", "PP", 0, "", LIMIT, UNKNOWN),
    ("P", "FFF", "PP", 1, "C", LIMIT, UNKNOWN),
    ("P", "FFF", "PP", 2, "C", LIMIT, UNKNOWN),
    ("P", "FFF", "PP", 3, "CSS", LIMIT, UNKNOWN),
    ("P", "FFF", "PP", 4, "CSSS", LIMIT, UNKNOWN),
    ("P", "FFF", "PP", 5, "CSSS", LIMIT, UNKNOWN),
    ("P", "FFF", "PP", 6, "CSSSOO", FOUND, NEW_VERSION),
    ("P", "FFF", "PP", 7, "CSSSOO", FOUND, NEW_VERSION),
    ("P", "FFF", "FF", 5, "CSSS", LIMIT, UNKNOWN),
    ("P", "FFF", "FF", 6, "CSSSOO", FOUND, OLD_DEFECT),
    ("P", "FFF", "PF", 6, "CSSSOO", NO_VERDICT, UNKNOWN),
    ("P", "FFF", "D", 6, "CSSSO", NO_VERDICT, UNKNOWN),
    ("P", "FFF", "L", 6, "CSSSO", NO_VERDICT, UNKNOWN),
    ("P", "PF", "", 2, "C", LIMIT, UNKNOWN),
    ("P", "PF", "", 3, "CSS", FOUND, UNSTABLE),
    ("P", "FP", "", 6, "CSS", FOUND, UNSTABLE),
    ("P", "FFP", "", 3, "CSS", LIMIT, UNKNOWN),
    ("P", "FFP", "", 4, "CSSS", FOUND, UNSTABLE),
    ("P", "PPP", "", 3, "CSS", LIMIT, UNKNOWN),
    ("P", "PPP", "", 4, "CSSS", FOUND, NOT_REPRODUCED),
    ("P", "PPP", "", 7, "CSSS", FOUND, NOT_REPRODUCED),
    ("P", "DD", "", 6, "CSS", NO_VERDICT, UNKNOWN),
    ("P", "DFP", "", 6, "CSSS", FOUND, UNSTABLE),
    ("P", "FFD", "", 6, "CSSS", NO_VERDICT, UNKNOWN),
    ("P", "FFL", "", 6, "CSSS", NO_VERDICT, UNKNOWN),
    ("P", "PPF", "", 6, "CSSS", FOUND, UNSTABLE),
]


@pytest.mark.parametrize(
    ("control", "same", "other", "limit", "sent", "stop", "code"), ORDER_TABLE
)
def test_order_and_early_stops(control, same, other, limit, sent, stop, code):
    played, known, step = _play(control, same, other, limit=limit)

    assert played == sent
    assert step.stop is stop
    assert decide_verdict(known).code is code


NOT_ASKED_BEFORE_ORDER_TABLE = [
    ("F", "FFF", "PP", 0, "", LIMIT, UNKNOWN),
    ("F", "FFF", "PP", 1, "", LIMIT, UNKNOWN),
    ("F", "FFF", "PP", 2, "", LIMIT, UNKNOWN),
    ("F", "FFF", "PP", 3, "CSS", LIMIT, UNKNOWN),
    ("F", "FFF", "PP", 4, "CSSS", LIMIT, UNKNOWN),
    ("F", "FFF", "PP", 5, "CSSS", LIMIT, UNKNOWN),
    ("F", "FFF", "PP", 6, "CSSSOO", FOUND, NEVER_WORKED),
    ("F", "FFF", "PP", 7, "CSSSOO", FOUND, NEVER_WORKED),
    ("F", "FFF", "FF", 5, "CSSS", LIMIT, UNKNOWN),
    ("F", "FFF", "FF", 6, "CSSSOO", FOUND, ENVIRONMENT),
    ("F", "FFF", "PF", 6, "CSSSOO", NO_VERDICT, UNKNOWN),
    ("F", "FFF", "D", 6, "CSSSO", NO_VERDICT, UNKNOWN),
    ("F", "FFF", "L", 6, "CSSSO", NO_VERDICT, UNKNOWN),
    ("F", "FP", "", 2, "", LIMIT, UNKNOWN),
    ("F", "FP", "", 3, "CSS", FOUND, UNSTABLE),
    ("F", "PPF", "", 6, "CSSS", FOUND, UNSTABLE),
    ("F", "PPP", "", 3, "CSS", LIMIT, UNKNOWN),
    ("F", "PPP", "", 6, "CSSS", NO_VERDICT, UNKNOWN),
    ("F", "DD", "", 6, "CSS", NO_VERDICT, UNKNOWN),
    ("F", "FFD", "", 6, "CSSS", NO_VERDICT, UNKNOWN),
    ("D", "", "", 6, "C", NO_VERDICT, UNKNOWN),
    ("L", "", "", 6, "C", NO_VERDICT, UNKNOWN),
    ("P", "FFF", "FF", 6, "CSSSOO", FOUND, OLD_DEFECT),
    ("P", "FP", "", 6, "CSS", FOUND, UNSTABLE),
    ("P", "PPP", "", 6, "CSSS", FOUND, NOT_REPRODUCED),
]


@pytest.mark.parametrize("failing", FailingVersion)
@pytest.mark.parametrize(
    ("control", "same", "other", "limit", "sent", "stop", "code"),
    NOT_ASKED_BEFORE_ORDER_TABLE,
)
def test_order_with_a_control_not_asked_before(
    control, same, other, limit, sent, stop, code, failing
):
    played, known, step = _play(
        control, same, other, limit=limit, failing=failing, kind=NOT_ASKED_BEFORE
    )

    assert (played, step.stop, decide_verdict(known).code) == (sent, stop, code)


@pytest.mark.parametrize("failing", FailingVersion)
@pytest.mark.parametrize("other", ["PP", "FF", "PF", "D", "L"])
def test_one_hard_case_at_the_start_never_blames_a_working_version(other, failing):
    _sent, known, _step = _play(
        "P", "FFF", other, limit=6, failing=failing, kind=NOT_ASKED_BEFORE
    )

    assert decide_verdict(known).code not in (NEVER_WORKED, ENVIRONMENT)


def test_one_hard_case_is_covered_in_every_combination():
    for known in _all_known():
        if _outcomes(known, CONTROL) == [RequestOutcome.PASSED]:
            assert decide_verdict(known).code not in (NEVER_WORKED, ENVIRONMENT)


@pytest.mark.parametrize("limit", range(8))
def test_without_a_control_case_nothing_is_sent(limit):
    sent, known, step = _play("", "", "", limit=limit, kind=NO_OTHER_CASE)

    assert sent == ""
    assert step.stop is NO_VERDICT
    assert decide_verdict(known).code is UNKNOWN


@pytest.mark.parametrize(
    ("same", "sent", "stop", "code"),
    [
        ("FFF", "CSSS", NO_VERDICT, UNKNOWN),
        ("PPP", "CSSS", FOUND, NOT_REPRODUCED),
        ("FP", "CSS", FOUND, UNSTABLE),
    ],
)
def test_without_another_version_the_other_verdicts_stay_possible(
    same, sent, stop, code
):
    played, known, step = _play("P", same, "", limit=6, has_other_version=False)

    assert (played, step.stop, decide_verdict(known).code) == (sent, stop, code)


def test_a_failing_old_version_is_blamed_itself_and_never_the_new_one():
    sent, known, step = _play("P", "FFF", "PP", limit=6, failing=OLD)

    assert (sent, step.stop) == ("CSSSOO", FOUND)
    assert decide_verdict(known).code is OLD_VERSION


def _letter_groups(most: int) -> list[str]:
    return [
        "".join(letters)
        for size in range(most + 1)
        for letters in combinations_with_replacement(LETTERS, size)
    ]


def _all_known() -> Iterator[Knowledge]:
    controls = {
        ANSWERED_BEFORE: _letter_groups(1),
        NOT_ASKED_BEFORE: _letter_groups(1),
        NO_OTHER_CASE: [""],
    }
    for failing in FailingVersion:
        for kind, groups in controls.items():
            for control in groups:
                for same in _letter_groups(3):
                    for other in _letter_groups(2):
                        yield _known(control, same, other, failing=failing, kind=kind)


def test_all_combinations_are_covered():
    assert sum(1 for _known_case in _all_known()) == 2 * (5 + 5 + 1) * 35 * 15


def _with_less_information(known: Knowledge) -> Iterator[Knowledge]:
    for index, result in enumerate(known.results):
        before, after = known.results[:index], known.results[index + 1 :]
        yield replace(known, results=before + after)
        lost = ExperimentResult(result.experiment, RequestOutcome.NO_RESULT)
        yield replace(known, results=(*before, lost, *after))


def test_less_information_is_never_more_certain_within_one_kind_of_control():
    for known in _all_known():
        code = decide_verdict(known).code
        for less in _with_less_information(known):
            assert less.control_kind is known.control_kind
            assert decide_verdict(less).code in (code, UNKNOWN), (known, less)


def _outcomes(known: Knowledge, experiment: Experiment) -> list[RequestOutcome]:
    return [item.outcome for item in known.results if item.experiment is experiment]


def test_blaming_a_version_needs_a_passing_control_or_an_answering_other_version():
    blaming = {NEW_VERSION, OLD_VERSION, NEVER_WORKED, OLD_DEFECT}
    seen = set()

    for known in _all_known():
        code = decide_verdict(known).code
        if code not in blaming:
            continue
        seen.add(code)
        passing_control = _outcomes(known, CONTROL) == [RequestOutcome.PASSED]
        failing_first_control = (
            known.control_kind is NOT_ASKED_BEFORE
            and decide_verdict(known).control_case.same_failure == 1
            and _outcomes(known, OTHER) == [RequestOutcome.PASSED] * 2
        )
        assert passing_control or failing_first_control
        assert (code is NEVER_WORKED) == failing_first_control

    assert seen == blaming


def test_an_unstable_agent_needs_a_result_of_the_control_case():
    for known in _all_known():
        verdict = decide_verdict(known)
        if verdict.code is UNSTABLE:
            assert verdict.control_case.passed or (
                known.control_kind is NOT_ASKED_BEFORE
                and verdict.control_case.same_failure
            )


def test_only_the_version_that_failed_is_blamed():
    failing = {NEW_VERSION: NEW, OLD_VERSION: OLD}

    for known in _all_known():
        code = decide_verdict(known).code
        assert failing.get(code, known.failing_version) is known.failing_version


def _check_every_path(
    known: Knowledge, limit: int, has_other_version: bool
) -> int:
    sent = len(known.results)
    assert sent <= limit
    assert sent <= 6
    step = next_experiment(
        known, requests_left=limit - sent, has_other_version=has_other_version
    )

    if step.experiment is None:
        assert step.stop is not None
        assert (step.stop is FOUND) == (decide_verdict(known).code is not UNKNOWN)
        return 1

    assert step.stop is None
    assert has_other_version or step.experiment is not OTHER
    assert (step.experiment is CONTROL) == (sent == 0)
    return sum(
        _check_every_path(
            replace(known, results=(*known.results, _result(step.experiment, letter))),
            limit,
            has_other_version,
        )
        for letter in LETTERS
    )


@pytest.mark.parametrize("failing", FailingVersion)
@pytest.mark.parametrize("kind", ControlKind)
@pytest.mark.parametrize("has_other_version", [True, False])
@pytest.mark.parametrize("limit", range(8))
def test_the_number_of_requests_never_exceeds_the_limit(
    limit, has_other_version, kind, failing
):
    known = _known(failing=failing, kind=kind)

    assert _check_every_path(known, limit, has_other_version) >= 1


def test_the_order_of_the_results_does_not_matter():
    known = _known("P", "FPD", "PP")
    expected = decide_verdict(known)

    for results in permutations(known.results):
        assert decide_verdict(replace(known, results=results)) == expected


@pytest.mark.parametrize(
    "found",
    [
        CONNECTION_LOST,
        replace(SERVER_ERROR, detail_code=DetailCode.NOT_JSON),
        replace(SERVER_ERROR, stop_reason=StopReason.TIMEOUT),
        MODEL_CLAIM,
    ],
)
def test_a_different_kind_of_failure_is_not_the_same_failure(found):
    known = Knowledge(
        original=SERVER_ERROR,
        failing_version=NEW,
        control_kind=ANSWERED_BEFORE,
        results=(ExperimentResult(CONTROL, RequestOutcome.FAILED, found),),
    )
    verdict = decide_verdict(known)

    assert verdict.code is UNKNOWN
    assert verdict.control_case.other_failure == 1
    assert verdict.control_case.same_failure == 0


def test_steps_that_agree_do_not_make_it_another_kind_of_failure():
    known = Knowledge(
        original=MODEL_CLAIM,
        failing_version=NEW,
        control_kind=ANSWERED_BEFORE,
        results=(
            ExperimentResult(CONTROL, RequestOutcome.FAILED, MODEL_CLAIM_WITH_STEPS),
        ),
    )

    assert decide_verdict(known).code is ENVIRONMENT


def test_the_verdict_carries_the_counts():
    verdict = decide_verdict(_known("P", "FFF", "PP"))

    assert verdict.same_case.failed_the_same_way == "3 of 3"
    assert verdict.same_case.answered == "0 of 3"
    assert verdict.other_version.answered == "2 of 2"
    assert verdict.control_case.answered == "1 of 1"


def test_a_lost_result_still_counts_as_a_sent_request():
    verdict = decide_verdict(_known("P", "FDL"))

    assert verdict.same_case.failed_the_same_way == "1 of 3"
    assert verdict.same_case.other_failure == 1
    assert verdict.same_case.no_result == 1


def test_no_verdict_speaks_of_proof_or_percentages():
    for known in _all_known():
        shown = repr(decide_verdict(known)).lower()
        assert "%" not in shown
        assert "percent" not in shown
        assert "prove" not in shown


SAID = StatementOrigin.SAID
WITH_STEPS = StatementOrigin.SAID_WITH_STEPS
OBSERVED = StatementOrigin.OBSERVED


@pytest.mark.parametrize(
    ("original", "control", "same", "other", "code", "origin"),
    [
        (SERVER_ERROR, "F", "", "", ENVIRONMENT, OBSERVED),
        (SERVER_ERROR, "P", "FFF", "PP", NEW_VERSION, OBSERVED),
        (SERVER_ERROR, "", "", "", UNKNOWN, OBSERVED),
        (MODEL_CLAIM, "F", "", "", ENVIRONMENT, SAID),
        (MODEL_CLAIM, "P", "FFF", "PP", NEW_VERSION, SAID),
        (MODEL_CLAIM, "P", "PF", "", UNSTABLE, SAID),
        (MODEL_CLAIM, "", "", "", UNKNOWN, SAID),
        (MODEL_CLAIM_WITH_STEPS, "F", "", "", ENVIRONMENT, WITH_STEPS),
        (MODEL_CLAIM_WITH_STEPS, "P", "FFF", "FF", OLD_DEFECT, WITH_STEPS),
        (STEP_LIMIT, "P", "FFF", "PP", NEW_VERSION, SAID),
        (replace(STEP_LIMIT, steps_agree=True), "P", "PF", "", UNSTABLE, WITH_STEPS),
        (MODEL_CLAIM, "P", "PPP", "", NOT_REPRODUCED, OBSERVED),
        (STEP_LIMIT, "P", "PPP", "", NOT_REPRODUCED, OBSERVED),
    ],
)
def test_origin_of_a_verdict(original, control, same, other, code, origin):
    verdict = decide_verdict(_known(control, same, other, original=original))

    assert (verdict.code, verdict.origin) == (code, origin)


def test_one_claim_without_steps_lowers_the_origin():
    known = _known("P", "FFF", "PP", original=MODEL_CLAIM_WITH_STEPS)
    unsupported = ExperimentResult(SAME, RequestOutcome.FAILED, MODEL_CLAIM)
    results = (known.results[0], unsupported, *known.results[2:])

    verdict = decide_verdict(replace(known, results=results))

    assert (verdict.code, verdict.origin) == (NEW_VERSION, SAID)


PASSED, FAILED = RequestOutcome.PASSED, RequestOutcome.FAILED
CONTRADICTIONS = [
    _known("PP", "FFF", "PP"),
    _known("P", "FFFF", "PP"),
    _known("P", "FFF", "PPP"),
    _known("FF"),
    replace(_known("F"), failing_version=None),
    replace(_known("F"), failing_version="NEW"),
    replace(_known("F"), original=None),
    replace(_known("F"), results=None),
    replace(_known("F"), results=("F",)),
    replace(_known(), results=(ExperimentResult(CONTROL, PASSED, SERVER_ERROR),)),
    replace(_known(), results=(ExperimentResult(CONTROL, FAILED),)),
    replace(
        _known(),
        results=(
            ExperimentResult(CONTROL, RequestOutcome.NO_RESULT, SERVER_ERROR),
        ),
    ),
    replace(_known(), results=(ExperimentResult(CONTROL, "FAILED", SERVER_ERROR),)),
    replace(
        _known(), results=(ExperimentResult("CONTROL_CASE", FAILED, SERVER_ERROR),)
    ),
    _known("P", "FFF", "PP", kind=NO_OTHER_CASE),
    _known("F", kind=NO_OTHER_CASE),
    _known("L", kind=NO_OTHER_CASE),
    _known("F", kind=None),
    _known("F", kind="ANSWERED_BEFORE"),
    _known("F", original=SeenFailure()),
    _known("F", original=SeenFailure(stop_reason=StopReason.COMPLETED)),
    _known("F", original=SeenFailure(stop_reason=StopReason.AGENT_REFUSED)),
    _known("F", original=SeenFailure(failure_code="SERVER_ERROR")),
    _known("F", original=replace(SERVER_ERROR, steps_agree=True)),
    _known("F", original=replace(MODEL_CLAIM, steps_agree=None)),
    _known(
        "F", original=replace(MODEL_CLAIM, failure_code=AgentFailureCode.SERVER_ERROR)
    ),
    _known("F", original=replace(MODEL_CLAIM, stop_reason=StopReason.STEP_LIMIT)),
    _known("F", original=replace(STEP_LIMIT, detail_code=DetailCode.NOT_JSON)),
]


@pytest.mark.parametrize("known", CONTRADICTIONS)
def test_contradictory_input_gives_unknown_and_sends_nothing(known):
    verdict = decide_verdict(known)

    assert (verdict.code, verdict.origin) == (UNKNOWN, SAID)
    assert next_experiment(known, requests_left=6, has_other_version=True) == NextStep(
        None, CONTRADICTORY
    )


@pytest.mark.parametrize("requests_left", [-1, True, None, 1.0, "3"])
def test_an_unusable_limit_sends_nothing(requests_left):
    assert next_experiment(
        _known(), requests_left=requests_left, has_other_version=True
    ) == NextStep(None, CONTRADICTORY)


@pytest.mark.parametrize("has_other_version", [None, 1, "yes"])
def test_an_unclear_other_version_sends_nothing(has_other_version):
    assert next_experiment(
        _known(), requests_left=6, has_other_version=has_other_version
    ) == NextStep(None, CONTRADICTORY)


@pytest.mark.parametrize(
    ("control", "same", "other", "answered", "failed"),
    [
        ("F", "FFF", "PP", "0 of 2", "2 of 2"),
        ("F", "FFF", "FF", "0 of 2", "2 of 2"),
        ("P", "FFF", "PP", "1 of 2", "1 of 2"),
        ("P", "PPP", "", "2 of 2", "0 of 2"),
        ("F", "PF", "", "1 of 2", "1 of 2"),
        ("F", "", "", "0 of 1", "1 of 1"),
        ("L", "", "", "0 of 1", "0 of 1"),
        ("", "", "", "0 of 0", "0 of 0"),
    ],
)
def test_the_verdict_counts_different_cases(control, same, other, answered, failed):
    verdict = decide_verdict(_known(control, same, other, kind=NOT_ASKED_BEFORE))

    assert verdict.cases_answered == answered
    assert verdict.cases_failed_the_same_way == failed


def test_the_verdict_codes_are_stable():
    assert [code.value for code in VerdictCode] == [
        "SUSPECT_ENVIRONMENT",
        "SUSPECT_NEW_VERSION",
        "SUSPECT_OLD_VERSION",
        "SUSPECT_VERSION_NEVER_WORKED",
        "SUSPECT_OLD_DEFECT_OR_CASE",
        "SUSPECT_UNSTABLE",
        "NOT_REPRODUCED",
        "UNKNOWN",
    ]
    assert [origin.value for origin in StatementOrigin] == [
        "SAID",
        "SAID_WITH_STEPS",
        "OBSERVED",
    ]
    assert isinstance(decide_verdict(_known()), Verdict)


def test_the_module_is_pure():
    tree = ast.parse(Path(investigation.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    } | {
        name.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for name in node.names
    }

    assert imported == {
        "__future__",
        "dataclasses",
        "enum",
        "ai_eval_platform.evaluation.agent_failure",
        "ai_eval_platform.schemas.events.lifecycle_events",
    }


YES = InvestigationReason.CAN_BE_COMPARED
ACCESS = InvestigationReason.ACCESS_OR_ADDRESS
NOT_NAMED = InvestigationReason.CAUSE_NOT_NAMED
ANSWERED = InvestigationReason.AGENT_ANSWERED
PLATFORM_STOPPED = InvestigationReason.PLATFORM_STOPPED
STEP_REFUSED = InvestigationReason.STEP_REFUSED
CONTRADICTORY_CODES = InvestigationReason.CONTRADICTORY_CODES

WORTH_BY_FAILURE_CODE = {
    AgentFailureCode.CONNECTION_FAILED: YES,
    AgentFailureCode.CONNECTION_LOST: YES,
    AgentFailureCode.SERVICE_UNAVAILABLE: YES,
    AgentFailureCode.SERVER_ERROR: YES,
    AgentFailureCode.REQUEST_REJECTED: YES,
    AgentFailureCode.INVALID_RESPONSE: YES,
    AgentFailureCode.PLATFORM_TIMEOUT: YES,
    AgentFailureCode.AUTH_REJECTED: ACCESS,
    AgentFailureCode.ENDPOINT_NOT_FOUND: ACCESS,
    AgentFailureCode.RATE_LIMITED: InvestigationReason.RATE_LIMITED,
    AgentFailureCode.UNKNOWN: NOT_NAMED,
}
WORTH_BY_STOP_REASON = {
    StopReason.STEP_LIMIT: YES,
    StopReason.TIMEOUT: NOT_NAMED,
    StopReason.INVALID_OUTPUT: NOT_NAMED,
    StopReason.AGENT_ERROR: NOT_NAMED,
    StopReason.COMPLETED: ANSWERED,
    StopReason.AGENT_REFUSED: ANSWERED,
    StopReason.CANCELLED: PLATFORM_STOPPED,
    StopReason.WORKER_LOST: PLATFORM_STOPPED,
}


def test_the_worth_of_every_code_is_decided():
    assert set(WORTH_BY_FAILURE_CODE) == set(AgentFailureCode)
    assert set(WORTH_BY_STOP_REASON) == set(StopReason)
    failures = [
        *(SeenFailure(failure_code=code) for code in AgentFailureCode),
        *(SeenFailure(stop_reason=reason) for reason in StopReason),
        *(SeenFailure(claimed_stop_code=code) for code in ClaimedStopCode),
        *(replace(SERVER_ERROR, detail_code=code) for code in DetailCode),
    ]
    undecided = InvestigationReason.CODE_WITHOUT_DECISION
    assert [item for item in failures if worth_investigating(item).reason is undecided] == []


@pytest.mark.parametrize(("failure", "reason"), [
    *((SeenFailure(failure_code=code), reason) for code, reason in WORTH_BY_FAILURE_CODE.items()),
    *((SeenFailure(code, StopReason.AGENT_ERROR), reason) for code, reason in WORTH_BY_FAILURE_CODE.items()),
    *((SeenFailure(stop_reason=stop), reason) for stop, reason in WORTH_BY_STOP_REASON.items()),
    *((SeenFailure(None, StopReason.AGENT_ERROR, code), YES) for code in ClaimedStopCode),
    *(
        (
            SeenFailure(AgentFailureCode.INVALID_RESPONSE, StopReason.INVALID_OUTPUT, None, code),
            STEP_REFUSED if code is DetailCode.STEP_REFUSED else YES,
        )
        for code in DetailCode
    ),
    (SeenFailure(AgentFailureCode.PLATFORM_TIMEOUT, StopReason.TIMEOUT), YES),
    (SeenFailure(AgentFailureCode.SERVER_ERROR, StopReason.CANCELLED), PLATFORM_STOPPED),
    (SeenFailure(AgentFailureCode.SERVER_ERROR, StopReason.COMPLETED), ANSWERED),
    (SeenFailure(), NOT_NAMED),
    (SeenFailure(AgentFailureCode.SERVER_ERROR, StopReason.STEP_LIMIT), CONTRADICTORY_CODES),
    (SeenFailure(None, StopReason.TIMEOUT, ClaimedStopCode.CONTEXT_LIMIT), CONTRADICTORY_CODES),
    (replace(SERVER_ERROR, steps_agree=True), CONTRADICTORY_CODES),
    (SeenFailure(failure_code="SERVER_ERROR"), CONTRADICTORY_CODES),
    (SeenFailure(stop_reason="NEW_REASON"), CONTRADICTORY_CODES),
    ("SERVER_ERROR", CONTRADICTORY_CODES),
    (None, CONTRADICTORY_CODES),
])
def test_what_is_worth_investigating(failure, reason):
    assert worth_investigating(failure) == Worth(reason is YES, reason)


def test_a_code_nobody_decided_about_sends_nothing(monkeypatch):
    monkeypatch.setattr(investigation, "_WORTH_BY_FAILURE_CODE", {})
    assert worth_investigating(SERVER_ERROR) == Worth(False, InvestigationReason.CODE_WITHOUT_DECISION)
