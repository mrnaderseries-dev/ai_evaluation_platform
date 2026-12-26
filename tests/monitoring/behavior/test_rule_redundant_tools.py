from ai_eval_platform.monitoring.behavior import Capability, ReportStatus, Visibility
from tests.monitoring.behavior.builders import (
    assert_status,
    make_run,
    report_for,
    structured_step,
    tool_step,
    with_tools_capability,
)

RULE = "behavior.redundant_tools"


def planted_fault():
    return make_run(
        [
            tool_step("e1", tool_name="search", parent="p1", result="r1", success=True),
            tool_step("e2", tool_name="lookup", parent="p1", result="r2", success=True),
        ],
        visibility=Visibility.V3,
    )


def healthy_run():
    return make_run(
        [
            tool_step("e1", tool_name="search", parent="p1", result="r1", success=True),
            tool_step("e2", tool_name="calc", parent="p1", result="2", success=True),
        ],
        visibility=Visibility.V3,
    )


def test_planted_fault():
    report = report_for(RULE, planted_fault())
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert report.signals[0].source_event_ids == ("e1", "e2")
    assert report.signals[0].details["purpose_group"] == "retrieval"


def test_healthy_run():
    assert_status(report_for(RULE, healthy_run()), ReportStatus.NO_FINDING)


def test_near_miss_same_tool_under_one_parent():
    run = make_run(
        [
            tool_step("e1", tool_name="search", parent="p1", result="r1", success=True),
            tool_step("e2", tool_name="search", parent="p1", arguments={"q": "y"}, result="r2", success=True),
        ],
        visibility=Visibility.V3,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_FINDING)


def test_near_miss_different_parents():
    run = make_run(
        [
            tool_step("e1", tool_name="search", parent="p1", result="r1", success=True),
            tool_step("e2", tool_name="lookup", parent="p2", result="r2", success=True),
        ],
        visibility=Visibility.V3,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_FINDING)


def test_near_miss_second_tool_before_first_success():
    run = make_run(
        [
            tool_step("e1", tool_name="search", parent="p1", result=None, success=False),
            tool_step("e2", tool_name="lookup", parent="p1", result="r2", success=True),
        ],
        visibility=Visibility.V3,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_FINDING)


def test_too_low_visibility():
    run = planted_fault().model_copy(update={"visibility": Visibility.V2})
    assert_status(report_for(RULE, run), ReportStatus.NOT_OBSERVABLE)


def test_missing_parents_are_not_observable():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result="r1", success=True),
            tool_step("e2", tool_name="lookup", result="r2", success=True),
        ],
        visibility=Visibility.V3,
    )
    assert_status(report_for(RULE, run), ReportStatus.NOT_OBSERVABLE)


def test_missing_capability():
    assert_status(
        report_for(RULE, with_tools_capability(planted_fault(), Capability.NO)),
        ReportStatus.NOT_APPLICABLE,
    )


def test_missing_data():
    run = make_run(
        [structured_step("e1", "answer_generated", parent="p1")],
        visibility=Visibility.V3,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_DATA)


def test_missing_data_undeclared_tool():
    run = make_run(
        [
            tool_step("e1", tool_name="mystery", parent="p1", result="r1", success=True),
            tool_step("e2", tool_name="lookup", parent="p1", result="r2", success=True),
        ],
        visibility=Visibility.V3,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_DATA)
