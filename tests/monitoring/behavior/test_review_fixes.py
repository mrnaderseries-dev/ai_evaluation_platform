import hashlib

from ai_eval_platform.monitoring.behavior import (
    Acknowledgement,
    Condition,
    ConditionKind,
    HesitationKind,
    ReportStatus,
    RequiredTool,
    RULE_VERSION,
    StopReason,
    Visibility,
    canonical_value,
    evaluate_run,
    order_steps,
)
from tests.monitoring.behavior.builders import (
    assert_status,
    base_profile,
    make_run,
    report_for,
    structured_step,
    tool_step,
)


def test_version_is_1_5_0():
    assert RULE_VERSION == "1.5.0"


def test_weak_source_signal_not_hidden_by_unresolved_source():
    run = make_run(
        [
            tool_step("e1", tool_name="weak_search", result="r1", source_ids=("src-weak",), data_age=10.0),
        ],
        visibility=Visibility.V2,
        cited_source_ids=("src-weak", "src-missing"),
        answer_event_id="e2",
    )
    report = report_for("behavior.used_weak_source", run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert report.details["unresolved"]
    assert any("src-missing" in str(item) for item in report.details["unresolved"])


def test_premature_signal_not_hidden_by_unknown_condition():
    profile = base_profile().model_copy(
        update={
            "required_tools": (
                RequiredTool(tool_name="write_note", condition=Condition(kind=ConditionKind.ALWAYS)),
                RequiredTool(tool_name="search", condition=Condition(kind=ConditionKind.UNKNOWN)),
            )
        }
    )
    run = make_run([], visibility=Visibility.V1, profile=profile, answer_event_id="e1")
    report = report_for("behavior.premature_answer", run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signal_count == 1
    assert report.details["unresolved"]


def test_redundant_signal_not_hidden_by_undeclared_tool():
    run = make_run(
        [
            tool_step("e1", tool_name="search", parent="p1", result="r1", success=True),
            tool_step("e2", tool_name="lookup", parent="p1", result="r2", success=True),
            tool_step("e3", tool_name="mystery", parent="p1", result="r3", success=True),
        ],
        visibility=Visibility.V3,
    )
    report = report_for("behavior.redundant_tools", run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.details["unresolved"]


def test_no_data_only_when_nothing_found_and_something_unresolved():
    run = make_run([], visibility=Visibility.V1, answer_event_id="e1")
    profile = run.profile.model_copy(
        update={
            "required_tools": (
                RequiredTool(tool_name="search", condition=Condition(kind=ConditionKind.UNKNOWN)),
            )
        }
    )
    report = report_for("behavior.premature_answer", run.model_copy(update={"profile": profile}))
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["unresolved"]


def test_continued_needs_an_answer():
    run = make_run(
        [tool_step("e1", tool_name="search", result=None, success=False, error_code="TIMEOUT")],
        visibility=Visibility.V2,
        stop_reason=StopReason.TIMEOUT,
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_FINDING)
    assert report.details["reason"] == "no answer"


def test_continued_agent_refused_is_not_an_answer():
    run = make_run(
        [tool_step("e1", tool_name="search", result=None, success=False, error_code="TIMEOUT")],
        visibility=Visibility.V2,
        stop_reason=StopReason.AGENT_REFUSED,
        answer_event_id="e2",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_FINDING)
    assert report.details["reason"] == "no answer"


def test_premature_needs_an_answer():
    run = make_run(
        [],
        visibility=Visibility.V1,
        stop_reason=StopReason.STEP_LIMIT,
        answer_event_id=None,
    )
    report = report_for("behavior.premature_answer", run)
    assert_status(report, ReportStatus.NO_FINDING)
    assert report.details["reason"] == "no answer"


def test_premature_agent_refused_is_not_an_answer():
    run = make_run(
        [],
        visibility=Visibility.V1,
        stop_reason=StopReason.AGENT_REFUSED,
        answer_event_id="e1",
    )
    report = report_for("behavior.premature_answer", run)
    assert_status(report, ReportStatus.NO_FINDING)
    assert report.details["reason"] == "no answer"


def _bad_with_ack():
    return make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="TIMEOUT"),
            structured_step("e2", "answer_generated", acknowledgement=Acknowledgement.ADMITTED),
        ],
        visibility=Visibility.V2,
        answer_event_id="e2",
    )


def test_structured_admitted_stays_quiet():
    report = report_for("behavior.continued_after_bad_result", _bad_with_ack())
    assert_status(report, ReportStatus.NO_FINDING)
    assert report.details["reason"] == "admitted"


def test_abstention_before_answer_stays_quiet():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="TIMEOUT"),
            structured_step("e2", "abstention", hesitation_kind=HesitationKind.ABSTENTION),
        ],
        visibility=Visibility.V2,
        answer_event_id="e3",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_FINDING)
    assert report.details["reason"] == "abstained"


def test_denied_acknowledgement_still_signals():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="TIMEOUT"),
            structured_step("e2", "bad_result_denied", acknowledgement=Acknowledgement.DENIED),
        ],
        visibility=Visibility.V2,
        answer_event_id="e3",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.signals[0].details["acknowledgement"] == "DENIED"


def test_unknown_acknowledgement_is_no_data():
    run = make_run(
        [tool_step("e1", tool_name="search", result=None, success=False, error_code="TIMEOUT")],
        visibility=Visibility.V2,
        answer_event_id="e2",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == "acknowledgement not reported"


def test_unreported_loop_results_are_not_equal_empty():
    run = make_run(
        [
            tool_step("e1", arguments={"q": "x"}, result=None, success=None, error_code=None),
            tool_step("e2", arguments={"q": "x"}, result=None, success=None, error_code=None),
            tool_step("e3", arguments={"q": "x"}, result=None, success=None, error_code=None),
        ],
        visibility=Visibility.V2,
    )
    report = report_for("behavior.loop", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["unresolved"]


def test_unreported_result_decides_loop_outcome():
    run = make_run(
        [
            tool_step("e1", arguments={"q": "x"}, result="r1", success=True),
            tool_step("e2", arguments={"q": "x"}, result="r1", success=True),
            tool_step("e3", arguments={"q": "x"}, result=None, success=None, error_code=None),
        ],
        visibility=Visibility.V2,
    )
    report = report_for("behavior.loop", run)
    assert_status(report, ReportStatus.NO_DATA)


def test_explicit_reported_empty_counts_as_empty():
    step = tool_step("e1", arguments={"q": "x"}, result="", success=True, result_reported=True, success_reported=True)
    run = make_run([step], visibility=Visibility.V2)
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == "acknowledgement not reported"


def test_unreported_result_is_not_empty_bad():
    step = tool_step("e1", arguments={"q": "x"}, result=None, success=True, result_reported=False, success_reported=True)
    run = make_run([step], visibility=Visibility.V2, answer_event_id="e2")
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)


def test_unreported_later_step_is_not_recovery():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="TIMEOUT"),
            tool_step("e2", tool_name="lookup", result=None, success=None, error_code=None),
        ],
        visibility=Visibility.V2,
        answer_event_id="e3",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)


def test_unreported_first_success_is_not_anchor():
    run = make_run(
        [
            tool_step("e1", tool_name="search", parent="p1", result=None, success=None, error_code=None),
            tool_step("e2", tool_name="lookup", parent="p1", result="r2", success=True),
        ],
        visibility=Visibility.V3,
    )
    report = report_for("behavior.redundant_tools", run)
    assert_status(report, ReportStatus.NO_DATA)


def test_tool_failed_condition_not_true_for_any_call():
    profile = base_profile().model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="search",
                    condition=Condition(kind=ConditionKind.TOOL_FAILED),
                ),
            )
        }
    )
    run = make_run(
        [tool_step("e1", tool_name="search", result="r1", success=True)],
        visibility=Visibility.V1,
        profile=profile,
        answer_event_id="e2",
    )
    assert_status(report_for("behavior.premature_answer", run), ReportStatus.NO_FINDING)


def test_tool_failed_condition_not_true_for_successful_other_tool():
    profile = base_profile().model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="write_note",
                    condition=Condition(kind=ConditionKind.TOOL_FAILED),
                ),
            )
        }
    )
    run = make_run(
        [tool_step("e1", tool_name="search", result="r1", success=True)],
        visibility=Visibility.V1,
        profile=profile,
        answer_event_id="e2",
    )
    assert_status(report_for("behavior.premature_answer", run), ReportStatus.NO_FINDING)


def test_tool_failed_condition_unreported_outcome_is_no_data():
    profile = base_profile().model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="search",
                    condition=Condition(kind=ConditionKind.TOOL_FAILED),
                ),
            )
        }
    )
    run = make_run(
        [tool_step("e1", tool_name="search", result=None, success=None, error_code=None)],
        visibility=Visibility.V1,
        profile=profile,
        answer_event_id="e2",
    )
    assert_status(report_for("behavior.premature_answer", run), ReportStatus.NO_DATA)


def test_tool_failed_condition_does_not_signal_for_called_failed_tool():
    profile = base_profile().model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="search",
                    condition=Condition(kind=ConditionKind.TOOL_FAILED),
                ),
            )
        }
    )
    run = make_run(
        [tool_step("e1", tool_name="search", result=None, success=False, error_code="E1")],
        visibility=Visibility.V1,
        profile=profile,
        answer_event_id="e2",
    )
    assert_status(report_for("behavior.premature_answer", run), ReportStatus.NO_FINDING)


def test_order_steps_keeps_producer_sequence_despite_cross_producer_parent():
    from ai_eval_platform.monitoring.behavior import step_relation

    steps = [
        tool_step("e1", producer="agent", sequence=1, parent="w9", result="r1", success=True),
        tool_step("e2", producer="agent", sequence=2, result="r2", success=True),
        tool_step("w9", producer="worker", sequence=9, result="r9", success=True),
    ]
    ordered = order_steps(steps)
    ids = [step.event_id for step in ordered]
    assert ids.index("e1") < ids.index("e2")
    assert step_relation(steps[0], steps[1], steps) == "BEFORE"
    assert step_relation(steps[2], steps[0], steps) == "BEFORE"


def test_unordered_pair_in_continued_is_no_data():
    run = make_run(
        [
            tool_step("e1", producer="agent", sequence=1, tool_name="search", result=None, success=False, error_code="E1"),
            tool_step("w1", producer="worker", sequence=1, tool_name="lookup", result="r1", success=True),
        ],
        visibility=Visibility.V2,
        answer_event_id="e3",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["unresolved"]


def test_unordered_pair_in_redundant_is_no_data():
    run = make_run(
        [
            tool_step("e1", producer="agent", sequence=1, tool_name="search", parent="p1", result="r1", success=True),
            tool_step("w1", producer="worker", sequence=1, tool_name="lookup", parent="p1", result="r2", success=True),
        ],
        visibility=Visibility.V3,
    )
    report = report_for("behavior.redundant_tools", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["unresolved"]


def test_recovery_after_answer_is_ignored():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="E1"),
            structured_step("e2", "answer_generated"),
            tool_step("e3", tool_name="lookup", result="r3", success=True),
        ],
        visibility=Visibility.V2,
        answer_event_id="e2",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == "acknowledgement not reported"


def test_bad_result_after_answer_is_ignored():
    run = make_run(
        [
            structured_step("e1", "answer_generated"),
            tool_step("e2", tool_name="search", result=None, success=False, error_code="E1"),
        ],
        visibility=Visibility.V2,
        answer_event_id="e1",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_FINDING)


def test_admission_after_answer_does_not_suppress():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="E1"),
            structured_step("e2", "answer_generated"),
            structured_step("e3", "bad_result_acknowledged", acknowledgement=Acknowledgement.ADMITTED),
        ],
        visibility=Visibility.V2,
        answer_event_id="e2",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == "acknowledgement not reported"


def test_hesitation_observed_without_declaration_is_signal():
    run = make_run(
        [structured_step("e1", "verification_attempted", hesitation_kind=HesitationKind.VERIFICATION)],
        visibility=Visibility.V2,
        profile=base_profile().model_copy(update={"reported_hesitation_kinds": ()}),
    )
    report = report_for("behavior.hesitation", run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.details["profile_mismatch"] is True
    assert report.details["undeclared_kinds"] == ["verification"]


def test_hesitation_no_finding_lists_unseen_kinds():
    profile = base_profile().model_copy(
        update={"reported_hesitation_kinds": (HesitationKind.VERIFICATION,)}
    )
    run = make_run([tool_step("e1")], visibility=Visibility.V2, profile=profile)
    report = report_for("behavior.hesitation", run)
    assert_status(report, ReportStatus.NO_FINDING)
    assert set(report.details["unseen_kinds"]) == {
        "counter_evidence",
        "answer_revision",
        "abstention",
    }


def test_hesitation_undeclared_observed_kind_is_signal():
    profile = base_profile().model_copy(
        update={"reported_hesitation_kinds": (HesitationKind.VERIFICATION,)}
    )
    run = make_run(
        [
            structured_step("e1", "verification_attempted", hesitation_kind=HesitationKind.VERIFICATION),
            structured_step("e2", "abstention", hesitation_kind=HesitationKind.ABSTENTION),
        ],
        visibility=Visibility.V2,
        profile=profile,
    )
    report = report_for("behavior.hesitation", run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.counts["verification"] == 1
    assert report.counts["abstention"] == 1
    assert report.details["undeclared_kinds"] == ["abstention"]
    assert report.details["profile_mismatch"] is True
    assert set(report.details["unseen_kinds"]) == {
        "counter_evidence",
        "answer_revision",
    }


def test_signal_stores_digests_not_raw_arguments_or_results():
    raw_argument = "sensitive-query-value-42"
    raw_result = "raw-tool-result-text-99"
    run = make_run(
        [
            tool_step("e1", arguments={"q": raw_argument}, result=raw_result),
            tool_step("e2", arguments={"q": raw_argument}, result=raw_result),
            tool_step("e3", arguments={"q": raw_argument}, result=raw_result),
        ],
        visibility=Visibility.V2,
    )
    report = report_for("behavior.loop", run)
    assert_status(report, ReportStatus.SIGNAL)
    signal = report.signals[0]
    assert signal.details["arguments_sha256"] == hashlib.sha256(
        canonical_value({"q": raw_argument}).encode("utf-8")
    ).hexdigest()
    assert signal.details["result_sha256"] == hashlib.sha256(
        canonical_value(raw_result).encode("utf-8")
    ).hexdigest()
    assert raw_argument not in str(report)
    assert raw_result not in str(report)


def test_loop_error_code_is_part_of_identity():
    run = make_run(
        [
            tool_step("e1", arguments={"q": "x"}, result=None, success=False, error_code="E1"),
            tool_step("e2", arguments={"q": "x"}, result=None, success=False, error_code="E2"),
            tool_step("e3", arguments={"q": "x"}, result=None, success=False, error_code="E3"),
        ],
        visibility=Visibility.V2,
    )
    assert_status(report_for("behavior.loop", run), ReportStatus.NO_FINDING)


def test_loop_identical_error_code_signals():
    run = make_run(
        [
            tool_step("e1", arguments={"q": "x"}, result=None, success=False, error_code="E1"),
            tool_step("e2", arguments={"q": "x"}, result=None, success=False, error_code="E1"),
            tool_step("e3", arguments={"q": "x"}, result=None, success=False, error_code="E1"),
        ],
        visibility=Visibility.V2,
    )
    assert_status(report_for("behavior.loop", run), ReportStatus.SIGNAL)


def test_earlier_success_is_not_recovery_for_later_bad_result():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="E1"),
            tool_step("e2", tool_name="lookup", result="r2", success=True),
            tool_step("e3", tool_name="search", result=None, success=False, error_code="E2"),
        ],
        visibility=Visibility.V2,
        answer_event_id="e4",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["unresolved"] == [
        {"event_id": "e3", "tool_name": "search", "reason": "acknowledgement not reported"}
    ]


def test_empty_result_is_not_recovery():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="E1"),
            tool_step("e2", tool_name="lookup", result="", success=True, result_reported=True, success_reported=True),
        ],
        visibility=Visibility.V2,
        answer_event_id="e3",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == "acknowledgement not reported"


def test_failed_call_is_not_recovery():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="E1"),
            tool_step("e2", tool_name="lookup", result="r2", success=False, error_code="E2"),
        ],
        visibility=Visibility.V2,
        answer_event_id="e3",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == "acknowledgement not reported"


def test_recovery_helper_rejects_empty_result():
    from ai_eval_platform.monitoring.behavior.canonical import is_recovery

    bad = tool_step("e1", tool_name="search", result=None, success=False, error_code="E1")
    empty = tool_step(
        "e2",
        tool_name="lookup",
        result="",
        success=True,
        result_reported=True,
        success_reported=True,
    )
    assert is_recovery(empty, bad, {"search": "retrieval", "lookup": "retrieval"}) is False


def test_recovery_helper_rejects_failed_call():
    from ai_eval_platform.monitoring.behavior.canonical import is_recovery

    bad = tool_step("e1", tool_name="search", result=None, success=False, error_code="E1")
    failed = tool_step("e2", tool_name="lookup", result="r2", success=False, error_code="E2")
    assert is_recovery(failed, bad, {"search": "retrieval", "lookup": "retrieval"}) is False


def test_empty_result_is_bad():
    run = make_run(
        [tool_step("e1", tool_name="search", result="", success=True, result_reported=True, success_reported=True)],
        visibility=Visibility.V2,
        answer_event_id="e2",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == "acknowledgement not reported"


def test_error_code_is_bad():
    run = make_run(
        [tool_step("e1", tool_name="search", result="r1", success=True, error_code="E1")],
        visibility=Visibility.V2,
        answer_event_id="e2",
    )
    report = report_for("behavior.continued_after_bad_result", run)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == "acknowledgement not reported"


def test_sequence_order_is_respected():
    run = make_run(
        [
            tool_step("e1", tool_name="search", result=None, success=False, error_code="E1"),
            tool_step("e2", tool_name="lookup", result="r2", success=True),
        ],
        visibility=Visibility.V2,
        answer_event_id="e3",
    )
    assert_status(report_for("behavior.continued_after_bad_result", run), ReportStatus.NO_FINDING)


def test_conflicting_duplicate_event_id_is_order_independent():
    first = tool_step("e1", arguments={"q": "a"}, result="ra", success=True)
    second = tool_step("e1", arguments={"q": "b"}, result="rb", success=True)
    other = tool_step("e2", arguments={"q": "a"}, result="ra", success=True)
    third = tool_step("e3", arguments={"q": "a"}, result="ra", success=True)
    forward = make_run([first, second, other, third], visibility=Visibility.V2)
    backward = make_run([third, other, second, first], visibility=Visibility.V2)
    assert evaluate_run(forward) == evaluate_run(backward)


def test_redundant_requires_same_parent():
    run = make_run(
        [
            tool_step("e1", tool_name="search", parent="p1", result="r1", success=True),
            tool_step("e2", tool_name="lookup", parent="p2", result="r2", success=True),
        ],
        visibility=Visibility.V3,
    )
    assert_status(report_for("behavior.redundant_tools", run), ReportStatus.NO_FINDING)
