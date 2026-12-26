import json
import time

import pytest

from ai_eval_platform.monitoring.behavior import (
    Acknowledgement,
    HesitationKind,
    ReportStatus,
    RULE_VERSION,
    RunProfile,
    ToolSpec,
    Visibility,
    evaluate_run,
)
from tests.monitoring.behavior.builders import (
    assert_status,
    base_profile,
    make_run,
    report_for,
    structured_step,
    tool_step,
)

CONTINUED = "behavior.continued_after_bad_result"
REDUNDANT = "behavior.redundant_tools"
NOT_REPORTED = "acknowledgement not reported"
RECORD = {"id": "P-1", "stock": 4}


def failed(event_id, tool_name="search", **overrides):
    return tool_step(event_id, tool_name=tool_name, result=None, success=False, error_code="E1", **overrides)


def write(event_id, **overrides):
    return tool_step(event_id, **{"tool_name": "write_note", "arguments": {"note": event_id}, **overrides})


def undeclared(event_id, **overrides):
    return tool_step(event_id, **{"tool_name": "bare", "arguments": {"q": event_id}, "result": "bare", **overrides})


def profile_with_undeclared_effect():
    profile = base_profile()
    return profile.model_copy(update={"tools": (*profile.tools, ToolSpec(name="bare", purpose_group="bare"))})


def continued(*steps, profile=None, answer="e99"):
    return report_for(CONTINUED, make_run(steps, visibility=Visibility.V2, profile=profile, answer_event_id=answer))


def reasons(report):
    return [item["reason"] for item in report.details.get("unresolved", [])]


def test_version_is_1_5_0():
    run = make_run([tool_step("e1")])
    assert RULE_VERSION == "1.5.0"
    assert set(evaluate_run(run).rule_versions.values()) == {"1.5.0"}


def test_unknown_acknowledgement_is_no_data_with_the_reason():
    report = continued(failed("e1"))
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == NOT_REPORTED
    assert report.details["unresolved"] == [{"event_id": "e1", "tool_name": "search", "reason": NOT_REPORTED}]


def test_explicit_unknown_acknowledgement_is_no_data():
    report = continued(failed("e1"), structured_step("e2", "note", acknowledgement=Acknowledgement.UNKNOWN))
    assert_status(report, ReportStatus.NO_DATA)
    assert reasons(report) == [NOT_REPORTED]


@pytest.mark.parametrize(
    "step",
    [
        write("e2"),
        write("e2", result=None, success=False, error_code="REFUSED"),
        write("e2", result=None, success=None),
        write("e2", step_type="tool_called", result=None, success=None),
    ],
    ids=["succeeded", "failed", "unreported", "called_only"],
)
def test_write_after_failed_read_signals(step):
    report = continued(failed("e1"), step)
    assert_status(report, ReportStatus.SIGNAL)
    (signal,) = [item for item in report.signals if "e1" in item.source_event_ids]
    assert signal.source_event_ids == ("e1", "e2", "e99")
    assert signal.details["causes"] == ["write_after_failed_read"]
    assert signal.details["write_tools"] == ["write_note"]
    assert signal.details["acknowledgement"] == "UNKNOWN"


@pytest.mark.parametrize(
    "steps",
    [
        (write("e1"), failed("e2")),
        (
            failed("e1", tool_name="write_note"),
            write("e2", step_type="tool_called", result=None, success=None),
        ),
        (failed("e1"), tool_step("e2", tool_name="calc", result="2")),
        (tool_step("e1", result="", success=True), write("e2")),
    ],
    ids=["write_before", "bad_write", "read_after", "empty_read"],
)
def test_other_orders_and_effects_are_no_data(steps):
    report = continued(*steps)
    assert_status(report, ReportStatus.NO_DATA)
    assert NOT_REPORTED in reasons(report)


def test_recovery_wins_over_a_write_in_between():
    report = continued(failed("e1"), write("e2"), tool_step("e3", tool_name="lookup", result="found"))
    assert_status(report, ReportStatus.NO_FINDING)


def test_write_after_the_answer_is_outside_the_rule():
    report = continued(failed("e1"), structured_step("e2", "answer_generated"), write("e3"), answer="e2")
    assert_status(report, ReportStatus.NO_DATA)
    assert reasons(report) == [NOT_REPORTED]


@pytest.mark.parametrize(
    "statement, reason",
    [
        ({"step_type": "note", "acknowledgement": Acknowledgement.ADMITTED}, "admitted"),
        ({"step_type": "abstention", "hesitation_kind": HesitationKind.ABSTENTION}, "abstained"),
    ],
    ids=["admitted", "abstained"],
)
def test_admission_and_abstention_cover_the_whole_run(statement, reason):
    report = continued(failed("e1"), write("e2"), structured_step("e3", **statement))
    assert_status(report, ReportStatus.NO_FINDING)
    assert report.details["reason"] == reason


def test_denial_signals_for_a_bad_write():
    report = continued(
        failed("e1", tool_name="write_note"), structured_step("e2", "note", acknowledgement=Acknowledgement.DENIED)
    )
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signals[0].details["causes"] == ["denied"]
    assert report.signals[0].source_event_ids == ("e1", "e2", "e99")


def test_unordered_write_is_unresolved():
    report = continued(failed("e1"), write("w1", producer="worker", sequence=1))
    assert_status(report, ReportStatus.NO_DATA)
    assert sorted(reasons(report)) == [NOT_REPORTED, "unordered pair"]


@pytest.mark.parametrize("name", ["bare", "mystery"], ids=["no_effect", "not_in_profile"])
def test_undeclared_effect_is_neither_read_nor_write(name):
    profile = profile_with_undeclared_effect()

    after_read = continued(failed("e1"), undeclared("e2", tool_name=name), profile=profile)
    assert_status(after_read, ReportStatus.NO_DATA)
    assert {"event_id": "e2", "bad_event_id": "e1", "tool_name": name, "reason": "undeclared effect"} in (
        after_read.details["unresolved"]
    )

    before_write = continued(failed("e1", tool_name=name), write("e2"), profile=profile)
    assert_status(before_write, ReportStatus.NO_DATA)
    assert {"event_id": "e1", "tool_name": name, "reason": "undeclared effect"} in before_write.details["unresolved"]


def test_undeclared_effect_survives_a_round_trip():
    profile = profile_with_undeclared_effect()
    copied = RunProfile.model_validate(json.loads(profile.model_dump_json()))
    assert_status(continued(failed("e1", tool_name="bare"), write("e2"), profile=copied), ReportStatus.NO_DATA)


def test_a_signal_wins_over_an_unknown_and_an_unknown_over_a_recovery():
    signalled = failed("e1")
    unknown = failed("e3", tool_name="calc")
    both = continued(signalled, write("e2"), unknown)
    assert_status(both, ReportStatus.SIGNAL)
    assert both.signal_count == 1
    assert both.details["unresolved"] == [{"event_id": "e3", "tool_name": "calc", "reason": NOT_REPORTED}]

    recovered = continued(failed("e1"), tool_step("e2", result="found"), unknown)
    assert_status(recovered, ReportStatus.NO_DATA)
    assert reasons(recovered) == [NOT_REPORTED]


def read(event_id, query, result=RECORD, **overrides):
    return tool_step(event_id, **{"arguments": {"q": query}, "result": result, "parent": f"p-{event_id}", **overrides})


def redundant(*steps, profile=None):
    return report_for(REDUNDANT, make_run(steps, profile=profile))


def test_same_result_for_different_arguments_signals():
    report = redundant(read("e1", "a"), read("e2", "b"))
    assert_status(report, ReportStatus.SIGNAL)
    (signal,) = report.signals
    assert signal.source_event_ids == ("e1", "e2")
    assert signal.details["check"] == "same_result_for_different_arguments"
    assert signal.details["tool_name"] == "search"
    assert "P-1" not in str(report)


def test_the_second_check_needs_no_parent():
    assert_status(redundant(read("e1", "a", parent=None), read("e2", "b", parent=None)), ReportStatus.SIGNAL)
    assert_status(
        redundant(read("e1", "a", parent=None), read("e2", "b", {"id": "P-2"}, parent=None)),
        ReportStatus.NOT_OBSERVABLE,
    )


@pytest.mark.parametrize(
    "steps",
    [
        (read("e1", "a"), read("e2", "a")),
        (read("e1", "a"), read("e2", "b", {"id": "P-2"})),
        (read("e1", "a"), read("e2", "b", tool_name="calc")),
        (read("e1", "a"), read("e2", "b", success=False)),
        (read("e1", "a"), read("e2", "b", error_code="E1")),
        (read("e1", "a", tool_name="poll_status"), read("e2", "b", tool_name="poll_status")),
        (read("e1", "a", tool_name="write_note"), read("e2", "b", tool_name="write_note")),
        (read("e1", "a"), write("e2"), read("e3", "b")),
        (read("e1", "a"), write("e2", result=None, result_reported=False), read("e3", "b")),
    ],
    ids=[
        "same_arguments", "other_result", "other_tool", "failed", "error_code", "poll_tool", "write_tool",
        "write_between", "write_without_result_between",
    ],
)
def test_calls_that_are_not_redundant(steps):
    assert_status(redundant(*steps), ReportStatus.NO_FINDING)


@pytest.mark.parametrize(
    "steps",
    [
        (read("e1", "a"), write("e2", success=False, result=None), read("e3", "b")),
        (write("e1"), read("e2", "a"), read("e3", "b")),
        (read("e1", "a"), read("e2", "b"), write("e3")),
        (read("e1", "a"), tool_step("e2", tool_name="calc", result="2"), read("e3", "b")),
        (read("e1", "a"), write("e2"), read("e3", "a"), read("e4", "b")),
    ],
    ids=["failed_write", "write_before", "write_after", "read_between", "read_again_after_the_write"],
)
def test_only_a_successful_write_in_between_excuses_the_second_call(steps):
    assert_status(redundant(*steps), ReportStatus.SIGNAL)


@pytest.mark.parametrize(
    "steps, reason",
    [
        ((read("e1", "a"), read("e2", "b", None)), "unreported result or success"),
        ((read("e1", "a", None), read("e2", "b")), "unreported result or success"),
        ((read("e1", "a"), read("e2", "b", success=None)), "unreported result or success"),
        ((read("e1", "a"), read("e2", None, arguments_reported=False)), "arguments not reported"),
        ((read("e1", "a"), read("w1", "b", producer="worker", sequence=1)), "unordered pair"),
        ((read("e1", "a"), write("e2", success=None), read("e3", "b")), "write in between not known"),
        (
            (read("e1", "a"), write("e2", step_type="tool_called", success=None, result=None), read("e3", "b")),
            "write in between not known",
        ),
        (
            (read("e1", "a"), write("w1", producer="worker", sequence=1), read("e3", "b")),
            "write in between not known",
        ),
        ((read("e1", "a"), undeclared("e2"), read("e3", "b")), "write in between not known"),
        ((read("e1", "a", tool_name="bare"), read("e2", "b", tool_name="bare")), "undeclared effect"),
    ],
    ids=[
        "second_result", "first_result", "success", "arguments", "order", "write_outcome", "write_without_outcome",
        "write_order", "undeclared_tool_between", "undeclared_tool_repeated",
    ],
)
def test_what_is_not_known_is_unresolved(steps, reason):
    only_the_second_check = [step.model_copy(update={"parent": None}) for step in steps]
    only_the_second_check.append(tool_step("e9", tool_name="lookup", result="other", parent="p"))
    report = redundant(*only_the_second_check, profile=profile_with_undeclared_effect())
    assert_status(report, ReportStatus.NO_DATA)
    assert reasons(report) == [reason]


def test_an_unknown_that_cannot_matter_is_not_reported():
    report = redundant(
        read("e1", "a"),
        read("e2", "a", success=None, parent=None),
        read("e3", "b", {"id": "P-2"}, success=None, parent=None),
        read("e4", "c", None, tool_name="calc", parent=None),
    )
    assert_status(report, ReportStatus.NO_FINDING)


@pytest.mark.parametrize(
    "result",
    [
        "", "  ", [], {}, True, False, 0, 0.0, "ok", "OK.", " Okay! ", "true", "done", "success", "none", "null",
        "not found", "no results", {"ok": True}, {"status": "ok", "items": []}, [None, ""], '{"ok": true}', "[]",
    ],
    ids=repr,
)
def test_results_without_information_never_count(result):
    assert_status(redundant(read("e1", "a", result), read("e2", "b", result)), ReportStatus.NO_FINDING)


@pytest.mark.parametrize(
    "result",
    ["r1", "ok: 4 left", "SHIPPED", 7, {"ok": True, "id": "P-1"}, [0, 3], '{"id": "P-1"}', "{broken"],
    ids=repr,
)
def test_results_with_information_count(result):
    assert_status(redundant(read("e1", "a", result), read("e2", "b", result)), ReportStatus.SIGNAL)


def test_both_checks_report_in_one_run():
    report = redundant(
        read("e1", "a", parent="p"), read("e2", "b", parent="p"), read("e3", "a", "other", tool_name="lookup", parent="p")
    )
    assert_status(report, ReportStatus.SIGNAL)
    assert sorted(signal.source_event_ids for signal in report.signals) == [("e1", "e2"), ("e1", "e3")]


def test_each_redundant_call_is_reported_once():
    report = redundant(read("e1", "a"), read("e2", "b"), read("e3", "c"))
    assert sorted(signal.source_event_ids for signal in report.signals) == [("e1", "e2"), ("e2", "e3")]


def test_many_reads_with_writes_in_between_stay_fast():
    steps = []
    for index in range(0, 1000, 2):
        steps += [read(f"e{index}", str(index)), write(f"e{index + 1}")]
    started = time.perf_counter()
    assert_status(redundant(*steps), ReportStatus.NO_FINDING)
    assert time.perf_counter() - started < 20
