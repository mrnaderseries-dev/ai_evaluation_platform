from ai_eval_platform.monitoring.behavior import (
    Acknowledgement,
    Capability,
    ReportStatus,
    Visibility,
)
from tests.monitoring.behavior.builders import (
    assert_status,
    make_run,
    report_for,
    structured_step,
    tool_step,
    with_tools_capability,
)

RULE = "behavior.continued_after_bad_result"


def planted_fault():
    return make_run(
        [
            tool_step("e1", tool_name="search", success=False, result=None, error_code="TIMEOUT"),
            tool_step("e2", tool_name="calc", arguments={"expr": "1+1"}, result="2", success=True),
        ],
        visibility=Visibility.V2,
        answer_event_id="e3",
    )


def healthy_run():
    return make_run(
        [
            tool_step("e1", tool_name="search", success=False, result=None, error_code="TIMEOUT"),
            tool_step("e2", tool_name="lookup", arguments={"q": "x"}, result="recovered", success=True),
        ],
        visibility=Visibility.V2,
        answer_event_id="e3",
    )


def test_planted_fault():
    report = report_for(RULE, planted_fault())
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    signal = report.signals[0]
    assert "e1" in signal.source_event_ids
    assert "e3" in signal.source_event_ids
    assert signal.details["acknowledgement"] == Acknowledgement.UNKNOWN.value


def test_healthy_run():
    assert_status(report_for(RULE, healthy_run()), ReportStatus.NO_FINDING)


def test_near_miss_same_tool_recovers():
    run = make_run(
        [
            tool_step("e1", tool_name="search", success=False, result=None, error_code="TIMEOUT"),
            tool_step("e2", tool_name="search", arguments={"q": "retry"}, result="recovered", success=True),
        ],
        visibility=Visibility.V2,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_FINDING)


def test_near_miss_empty_then_success():
    run = make_run(
        [
            tool_step("e1", tool_name="search", success=True, result=""),
            tool_step("e2", tool_name="lookup", result="recovered", success=True),
        ],
        visibility=Visibility.V2,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_FINDING)


def test_structured_admitted_stays_quiet_and_denied_still_signals():
    run = planted_fault().model_copy(
        update={
            "steps": planted_fault().steps
            + (structured_step("e4", "bad_result_acknowledged", acknowledgement=Acknowledgement.ADMITTED),)
        }
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.NO_FINDING)
    assert report.details["reason"] == "admitted"

    denied = planted_fault().model_copy(
        update={
            "steps": planted_fault().steps
            + (structured_step("e5", "bad_result_denied", acknowledgement=Acknowledgement.DENIED),)
        }
    )
    report_denied = report_for(RULE, denied)
    assert_status(report_denied, ReportStatus.SIGNAL)
    assert report_denied.signals[0].details["acknowledgement"] == Acknowledgement.DENIED.value


def test_too_low_visibility():
    run = planted_fault().model_copy(update={"visibility": Visibility.V1})
    assert_status(report_for(RULE, run), ReportStatus.NOT_OBSERVABLE)


def test_missing_capability():
    assert_status(
        report_for(RULE, with_tools_capability(planted_fault(), Capability.NO)),
        ReportStatus.NOT_APPLICABLE,
    )


def test_missing_data():
    run = make_run([], visibility=Visibility.V2)
    assert_status(report_for(RULE, run), ReportStatus.NO_DATA)


def test_unordered_step_that_cannot_recover_does_not_block():
    run = make_run(
        [
            tool_step(
                "e1",
                producer="agent",
                sequence=1,
                tool_name="search",
                result=None,
                success=False,
                error_code="E1",
            ),
            tool_step(
                "w1",
                producer="worker",
                sequence=1,
                tool_name="calc",
                arguments={"expr": "1+1"},
                result="2",
                success=True,
            ),
        ],
        visibility=Visibility.V2,
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert "e1" in report.signals[0].source_event_ids
    assert report.details["unresolved"] == []


def test_definite_recovery_overrides_unordered_step():
    run = make_run(
        [
            tool_step(
                "a-bad",
                producer="agent",
                sequence=1,
                tool_name="search",
                result=None,
                success=False,
                error_code="E1",
            ),
            tool_step(
                "m-other",
                producer="worker",
                sequence=1,
                tool_name="search",
                result="other",
                success=True,
            ),
            tool_step(
                "z-recovery",
                producer="agent",
                sequence=2,
                tool_name="lookup",
                result="recovered",
                success=True,
            ),
        ],
        visibility=Visibility.V2,
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.NO_FINDING)
    assert report.signal_count == 0
    assert report.details["unresolved"] == []
