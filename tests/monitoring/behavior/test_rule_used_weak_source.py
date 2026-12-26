from ai_eval_platform.monitoring.behavior import Capability, ReportStatus, Visibility
from tests.monitoring.behavior.builders import (
    assert_status,
    make_run,
    report_for,
    tool_step,
    with_tools_capability,
)

RULE = "behavior.used_weak_source"


def planted_fault():
    return make_run(
        [
            tool_step(
                "e1",
                tool_name="weak_search",
                arguments={"q": "x"},
                result="r1",
                source_ids=("src-1",),
                data_age=10.0,
            )
        ],
        visibility=Visibility.V2,
        cited_source_ids=("src-1",),
        answer_event_id="e2",
    )


def healthy_run():
    return make_run(
        [
            tool_step(
                "e1",
                tool_name="search",
                arguments={"q": "x"},
                result="r1",
                source_ids=("src-1",),
                data_age=10.0,
            )
        ],
        visibility=Visibility.V2,
        cited_source_ids=("src-1",),
        answer_event_id="e2",
    )


def test_planted_fault_low_trust():
    report = report_for(RULE, planted_fault())
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    signal = report.signals[0]
    assert signal.details["source_id"] == "src-1"
    assert signal.details["weak_trust"] is True
    assert set(signal.source_event_ids) == {"e1", "e2"}
    assert report.thresholds["minimum_trust_level"] == "MEDIUM"


def test_planted_fault_stale_data():
    run = make_run(
        [
            tool_step(
                "e1",
                tool_name="search",
                result="r1",
                source_ids=("src-1",),
                data_age=3601.0,
            )
        ],
        visibility=Visibility.V2,
        cited_source_ids=("src-1",),
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signals[0].details["weak_age"] is True


def test_healthy_run():
    assert_status(report_for(RULE, healthy_run()), ReportStatus.NO_FINDING)


def test_near_miss_exact_boundaries():
    run = make_run(
        [
            tool_step(
                "e1",
                tool_name="search",
                result="r1",
                source_ids=("src-1",),
                data_age=3600.0,
                used_source_ids=("src-2",),
            ),
            tool_step(
                "e2",
                tool_name="write_note",
                result="r2",
                source_ids=("src-2",),
                data_age=0.0,
            ),
        ],
        visibility=Visibility.V2,
        cited_source_ids=("src-1",),
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_FINDING)


def test_explicit_usage_counts_without_citations():
    run = make_run(
        [
            tool_step(
                "e1",
                tool_name="weak_search",
                result="r1",
                source_ids=("src-1",),
                data_age=10.0,
            ),
            tool_step("e2", tool_name="calc", result="2", used_source_ids=("src-1",)),
        ],
        visibility=Visibility.V2,
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.SIGNAL)
    assert set(report.signals[0].source_event_ids) == {"e1", "e2"}


def test_too_low_visibility():
    run = planted_fault().model_copy(update={"visibility": Visibility.V1})
    assert_status(report_for(RULE, run), ReportStatus.NOT_OBSERVABLE)


def test_missing_capability():
    assert_status(
        report_for(RULE, with_tools_capability(planted_fault(), Capability.NO)),
        ReportStatus.NOT_APPLICABLE,
    )


def test_missing_data_no_citation_or_usage():
    run = make_run(
        [tool_step("e1", tool_name="search", result="r1", source_ids=("src-1",))],
        visibility=Visibility.V2,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_DATA)


def test_missing_data_unknown_provenance():
    run = make_run(
        [tool_step("e1", tool_name="search", result="r1")],
        visibility=Visibility.V2,
        cited_source_ids=("src-unknown",),
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_DATA)
