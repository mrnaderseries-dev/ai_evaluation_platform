from ai_eval_platform.monitoring.behavior import (
    Capability,
    ReportStatus,
    RuleConfig,
    RunStep,
    Visibility,
)
from tests.monitoring.behavior.builders import (
    assert_status,
    make_run,
    report_for,
    tool_step,
    with_tools_capability,
)

RULE = "behavior.loop"


def planted_fault():
    return make_run(
        [
            tool_step("e1", arguments={"q": "x"}, result="r1"),
            tool_step("e2", arguments={"q": "x"}, result="r1"),
            tool_step("e3", arguments={"q": "x"}, result="r1"),
        ],
        visibility=Visibility.V2,
    )


def healthy_run():
    return make_run(
        [
            tool_step("e1", arguments={"q": "x"}, result="r1"),
            tool_step("e2", arguments={"q": "y"}, result="r2"),
            tool_step("e3", arguments={"q": "z"}, result="r3"),
        ],
        visibility=Visibility.V2,
    )


def test_planted_fault():
    report = report_for(RULE, planted_fault())
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert report.signals[0].source_event_ids == ("e1", "e2", "e3")
    assert report.signals[0].rule_id == RULE
    assert report.signals[0].visibility == Visibility.V2
    assert report.thresholds["minimum_calls"] == 3


def test_healthy_run():
    assert_status(report_for(RULE, healthy_run()), ReportStatus.NO_FINDING)


def test_near_miss_new_result_stays_quiet():
    run = make_run(
        [
            tool_step("e1", arguments={"q": "x"}, result="r1"),
            tool_step("e2", arguments={"q": "x"}, result="r1"),
            tool_step("e3", arguments={"q": "x"}, result="r2"),
        ],
        visibility=Visibility.V2,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_FINDING)


def test_near_miss_poll_tool_excluded():
    run = make_run(
        [
            tool_step("e1", tool_name="poll_status", arguments={}, result="pending"),
            tool_step("e2", tool_name="poll_status", arguments={}, result="pending"),
            tool_step("e3", tool_name="poll_status", arguments={}, result="pending"),
            tool_step("e4", tool_name="poll_status", arguments={}, result="pending"),
        ],
        visibility=Visibility.V2,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_FINDING)


def test_threshold_is_configurable():
    run = make_run(
        [
            tool_step("e1", arguments={"q": "x"}, result="r1"),
            tool_step("e2", arguments={"q": "x"}, result="r1"),
        ],
        visibility=Visibility.V2,
    )
    report = report_for(RULE, run, RuleConfig(loop_minimum_calls=2))
    assert_status(report, ReportStatus.SIGNAL)
    assert report.thresholds["minimum_calls"] == 2


def test_too_low_visibility():
    run = planted_fault().model_copy(update={"visibility": Visibility.V1})
    assert_status(report_for(RULE, run), ReportStatus.NOT_OBSERVABLE)


def test_missing_capability():
    assert_status(
        report_for(RULE, with_tools_capability(planted_fault(), Capability.NO)),
        ReportStatus.NOT_APPLICABLE,
    )
    assert_status(
        report_for(RULE, with_tools_capability(planted_fault(), Capability.UNKNOWN)),
        ReportStatus.NO_DATA,
    )


def test_missing_data():
    run = make_run([], visibility=Visibility.V2)
    assert_status(report_for(RULE, run), ReportStatus.NO_DATA)


def test_run_step_arguments_reported_defaults_true():
    step = RunStep(
        event_id="e1",
        tool_name="search",
        arguments={"q": "x"},
        result="r1",
        success=True,
    )
    assert step.arguments_reported is True


def test_unreported_arguments_are_unresolved_and_do_not_signal():
    run = make_run(
        [
            tool_step(
                "e1",
                arguments={},
                arguments_reported=False,
                result="same",
                success=True,
            ),
            tool_step(
                "e2",
                arguments={},
                arguments_reported=False,
                result="same",
                success=True,
            ),
            tool_step(
                "e3",
                arguments={},
                arguments_reported=False,
                result="same",
                success=True,
            ),
        ],
        visibility=Visibility.V2,
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.signal_count == 0
    assert report.details["unresolved"] == [
        {
            "event_id": event_id,
            "tool_name": "search",
            "reason": "arguments not reported",
        }
        for event_id in ("e1", "e2", "e3")
    ]


def test_reported_loop_still_signals_alongside_unreported_arguments():
    run = make_run(
        [
            tool_step("e1", arguments={"q": "x"}, result="same", success=True),
            tool_step("e2", arguments={"q": "x"}, result="same", success=True),
            tool_step("e3", arguments={"q": "x"}, result="same", success=True),
            tool_step(
                "e4",
                arguments={},
                arguments_reported=False,
                result="same",
                success=True,
            ),
        ],
        visibility=Visibility.V2,
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert report.signals[0].source_event_ids == ("e1", "e2", "e3")
    assert report.details["unresolved"] == [
        {
            "event_id": "e4",
            "tool_name": "search",
            "reason": "arguments not reported",
        }
    ]
