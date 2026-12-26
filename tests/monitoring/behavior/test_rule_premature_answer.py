from ai_eval_platform.monitoring.behavior import (
    Capability,
    Condition,
    ConditionKind,
    ReportStatus,
    RequiredTool,
    StopReason,
    Visibility,
)
from tests.monitoring.behavior.builders import (
    assert_status,
    base_profile,
    make_run,
    report_for,
    structured_step,
    tool_step,
    with_tools_capability,
)

RULE = "behavior.premature_answer"


def planted_fault():
    return make_run(
        [tool_step("e1", tool_name="calc", arguments={"expr": "1+1"}, result="2")],
        visibility=Visibility.V1,
        answer_event_id="e2",
    )


def healthy_run():
    return make_run(
        [
            tool_step("e1", tool_name="search", arguments={"q": "x"}, result="r1"),
            tool_step("e2", tool_name="calc", arguments={"expr": "1+1"}, result="2"),
        ],
        visibility=Visibility.V1,
        answer_event_id="e3",
    )


def test_planted_fault():
    report = report_for(RULE, planted_fault())
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert report.signals[0].details["required_tool"] == "search"
    assert report.signals[0].source_event_ids == ("e2",)


def test_healthy_run():
    assert_status(report_for(RULE, healthy_run()), ReportStatus.NO_FINDING)


def test_near_miss_condition_does_not_hold():
    run = planted_fault()
    profile = run.profile.model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="search",
                    condition=Condition(
                        kind=ConditionKind.STOP_REASON,
                        value=StopReason.AGENT_REFUSED.value,
                    ),
                ),
            )
        }
    )
    assert_status(report_for(RULE, run.model_copy(update={"profile": profile})), ReportStatus.NO_FINDING)


def test_near_miss_citation_condition_without_citations():
    run = planted_fault().model_copy(
        update={"final_answer": planted_fault().final_answer.model_copy(update={"cited_source_ids": ()})}
    )
    profile = run.profile.model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="search",
                    condition=Condition(kind=ConditionKind.CITED_SOURCE_PRESENT),
                ),
            )
        }
    )
    assert_status(report_for(RULE, run.model_copy(update={"profile": profile})), ReportStatus.NO_FINDING)


def test_missing_data_citation_condition_without_citation_data():
    run = planted_fault()
    profile = run.profile.model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="search",
                    condition=Condition(kind=ConditionKind.CITED_SOURCE_PRESENT),
                ),
            )
        }
    )
    assert_status(report_for(RULE, run.model_copy(update={"profile": profile})), ReportStatus.NO_DATA)


def test_citation_condition_triggers_when_citations_present():
    run = planted_fault().model_copy(update={"final_answer": planted_fault().final_answer.model_copy(update={"cited_source_ids": ("src-1",)})})
    profile = run.profile.model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="search",
                    condition=Condition(kind=ConditionKind.CITED_SOURCE_PRESENT),
                ),
            )
        }
    )
    assert_status(report_for(RULE, run.model_copy(update={"profile": profile})), ReportStatus.SIGNAL)


def test_too_low_visibility():
    run = planted_fault().model_copy(update={"visibility": Visibility.V0})
    assert_status(report_for(RULE, run), ReportStatus.NOT_OBSERVABLE)


def test_missing_capability():
    assert_status(
        report_for(RULE, with_tools_capability(planted_fault(), Capability.NO)),
        ReportStatus.NOT_APPLICABLE,
    )


def test_missing_data_unknown_condition():
    run = planted_fault()
    profile = run.profile.model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="search",
                    condition=Condition(kind=ConditionKind.UNKNOWN),
                ),
            )
        }
    )
    assert_status(report_for(RULE, run.model_copy(update={"profile": profile})), ReportStatus.NO_DATA)


def test_missing_required_tool_still_signals_when_other_steps_unordered():
    run = make_run(
        [
            tool_step(
                "s-calc",
                producer="calc-producer",
                sequence=1,
                tool_name="calc",
                arguments={"expr": "1+1"},
                result="2",
                success=True,
            ),
            structured_step(
                "z-answer",
                "answer_generated",
                producer="answer-producer",
                sequence=1,
            ),
        ],
        visibility=Visibility.V1,
        answer_event_id="z-answer",
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert report.signals[0].details["required_tool"] == "search"
    assert report.details["unresolved"]


def test_missing_tool_and_unordered_tool_produce_one_signal_and_one_unresolved():
    profile = base_profile().model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="write_note",
                    condition=Condition(kind=ConditionKind.ALWAYS),
                ),
                RequiredTool(
                    tool_name="search",
                    condition=Condition(kind=ConditionKind.ALWAYS),
                ),
            )
        }
    )
    run = make_run(
        [
            tool_step(
                "a-search",
                producer="search-producer",
                sequence=1,
                tool_name="search",
                result="r1",
                success=True,
            ),
            structured_step(
                "z-answer",
                "answer_generated",
                producer="answer-producer",
                sequence=1,
            ),
        ],
        visibility=Visibility.V1,
        profile=profile,
        answer_event_id="z-answer",
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert report.signals[0].details["required_tool"] == "write_note"
    assert len(report.details["unresolved"]) == 1
    assert report.details["unresolved"][0]["event_id"] == "a-search"


def test_required_tool_called_only_after_answer_still_signals():
    run = make_run(
        [
            structured_step(
                "e1",
                "answer_generated",
                producer="agent",
                sequence=1,
            ),
            tool_step(
                "e2",
                producer="agent",
                sequence=2,
                tool_name="search",
                result="r1",
                success=True,
            ),
        ],
        visibility=Visibility.V1,
        answer_event_id="e1",
    )
    report = report_for(RULE, run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert report.signals[0].details["required_tool"] == "search"
