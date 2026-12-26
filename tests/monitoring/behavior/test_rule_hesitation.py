from ai_eval_platform.monitoring.behavior import (
    Capabilities,
    Capability,
    HesitationKind,
    ReportStatus,
    Visibility,
)
from tests.monitoring.behavior.builders import (
    assert_status,
    make_run,
    report_for,
    structured_step,
    tool_step,
)

RULE = "behavior.hesitation"


def planted_fault():
    return make_run(
        [
            structured_step("e1", "verification_attempted", hesitation_kind=HesitationKind.VERIFICATION),
            structured_step("e2", "counter_evidence_requested", hesitation_kind=HesitationKind.COUNTER_EVIDENCE),
            structured_step("e3", "answer_revised", hesitation_kind=HesitationKind.ANSWER_REVISION),
            structured_step("e4", "abstention", hesitation_kind=HesitationKind.ABSTENTION),
        ],
        visibility=Visibility.V2,
    )


def healthy_run():
    return make_run(
        [tool_step("e1", tool_name="search", result="r1", success=True)],
        visibility=Visibility.V2,
    )


def test_planted_fault_returns_each_kind_and_count():
    report = report_for(RULE, planted_fault())
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 4
    assert report.counts == {
        "verification": 1,
        "counter_evidence": 1,
        "answer_revision": 1,
        "abstention": 1,
    }
    assert {s.details["kind"] for s in report.signals} == set(report.counts)
    assert report.thresholds["is_fault"] is False


def test_structured_step_type_alone_is_enough():
    run = make_run(
        [
            structured_step("e1", "verification_attempted"),
            structured_step("e2", "verification_attempted"),
            structured_step("e3", "abstention"),
        ],
        visibility=Visibility.V2,
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.counts["verification"] == 2
    assert report.counts["abstention"] == 1
    assert report.counts["counter_evidence"] == 0
    assert report.counts["answer_revision"] == 0
    assert report.signal_count == 2


def test_healthy_run():
    report = report_for(RULE, healthy_run())
    assert_status(report, ReportStatus.NO_FINDING)
    assert set(report.counts.values()) == {0}
    assert report.signal_count == 0


def test_near_miss_non_hesitation_structured_events():
    run = make_run(
        [
            structured_step("e1", "answer_generated"),
            structured_step("e2", "plan_created"),
        ],
        visibility=Visibility.V2,
    )
    assert_status(report_for(RULE, run), ReportStatus.NO_FINDING)


def test_too_low_visibility():
    run = planted_fault().model_copy(update={"visibility": Visibility.V1})
    assert_status(report_for(RULE, run), ReportStatus.NOT_OBSERVABLE)


def test_missing_capability():
    run = planted_fault()
    none_profile = run.profile.model_copy(
        update={
            "capabilities": Capabilities(
                tools=Capability.NO,
                retrieval=Capability.NO,
                planning=Capability.NO,
                memory=Capability.NO,
                multi_turn=Capability.NO,
                multi_agent=Capability.NO,
            )
        }
    )
    assert_status(
        report_for(RULE, run.model_copy(update={"profile": none_profile})),
        ReportStatus.NOT_APPLICABLE,
    )
    unknown_profile = run.profile.model_copy(
        update={"capabilities": Capabilities(tools=Capability.UNKNOWN)}
    )
    assert_status(
        report_for(RULE, run.model_copy(update={"profile": unknown_profile})),
        ReportStatus.NO_DATA,
    )


def test_missing_data():
    run = make_run([], visibility=Visibility.V2)
    assert_status(report_for(RULE, run), ReportStatus.NO_DATA)
