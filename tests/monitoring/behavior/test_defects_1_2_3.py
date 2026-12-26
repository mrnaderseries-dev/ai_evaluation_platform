import random
import sys

from ai_eval_platform.monitoring.behavior import (
    Condition,
    ConditionKind,
    HesitationKind,
    ReportStatus,
    RequiredTool,
    RULE_IDS,
    RULE_VERSION,
    Visibility,
    evaluate_rule,
    evaluate_run,
)
from ai_eval_platform.monitoring.behavior.models import RunStep
from tests.monitoring.behavior import reference_order
from tests.monitoring.behavior.builders import (
    assert_status,
    base_profile,
    make_run,
    report_for,
    structured_step,
    tool_step,
)


def generated_run(seed: int):
    rng = random.Random(seed)
    count = rng.randint(6, 22)
    producers = [f"p{i}" for i in range(rng.randint(2, 5))]
    ids = [f"e{i}" for i in range(count)]
    steps = []
    for index, event_id in enumerate(ids):
        sequence = rng.choice([None, index, rng.randint(0, 3), rng.randint(0, 3)])
        parent = rng.choice([None, None, None, rng.choice(ids)])
        step_type = rng.choice(
            [
                "tool_completed",
                "tool_called",
                "verification_attempted",
                "abstention",
                "answer_generated",
            ]
        )
        tool_name = rng.choice(["search", "lookup", "weak_search", "poll_status", None])
        result = rng.choice(["ok", "", None, {"a": index}])
        success = rng.choice([True, False, None])
        steps.append(
            RunStep(
                event_id=event_id,
                producer=rng.choice(producers),
                sequence=sequence,
                parent=parent,
                step_type=step_type,
                tool_name=tool_name,
                arguments={"q": index},
                result=result,
                result_reported=rng.choice([True, False]),
                success=success,
                success_reported=rng.choice([True, False]),
                error_code=rng.choice([None, None, "E1"]),
                source_ids=("src-1",) if rng.random() < 0.3 else (),
                hesitation_kind=(
                    HesitationKind.ABSTENTION
                    if step_type == "abstention"
                    else None
                ),
            )
        )
    answer_id = rng.choice([None, *ids])
    cited = rng.choice([None, (), ("src-1",), ("src-missing",)])
    return make_run(steps, visibility=Visibility.V3, answer_event_id=answer_id, cited_source_ids=cited)


def test_version_is_1_5_0():
    assert RULE_VERSION == "1.5.0"


def test_ordering_matches_1_1_0_reference_on_250_generated_runs():
    from ai_eval_platform.monitoring.behavior.canonical import OrderIndex

    for seed in range(250):
        run = generated_run(seed)
        steps = run.steps
        index = OrderIndex.from_steps(steps)
        reference = reference_order.order_steps(steps)
        assert tuple(step.event_id for step in index.steps) == tuple(
            step.event_id for step in reference_order.dedup_steps(steps)
        )
        assert tuple(step.event_id for step in index.order) == tuple(
            step.event_id for step in reference
        )
        for left in steps:
            for right in steps:
                assert index.relation(left.event_id, right.event_id) == (
                    reference_order.step_relation(left, right, steps)
                )


def test_relative_to_answer_matches_1_1_0_reference():
    from ai_eval_platform.monitoring.behavior.canonical import OrderIndex

    for seed in range(250):
        run = generated_run(seed)
        steps = run.steps
        index = OrderIndex.from_steps(steps)
        reference_before, reference_unresolved = (
            reference_steps_relative_to_answer(run, reference_order.order_steps(steps))
        )
        actual_before, actual_unresolved = index.steps_relative_to_answer(run)
        assert tuple(step.event_id for step in actual_before) == tuple(
            step.event_id for step in reference_before
        )
        assert actual_unresolved == reference_unresolved


def reference_steps_relative_to_answer(run, steps):
    from ai_eval_platform.monitoring.behavior.canonical import canonical_value
    from ai_eval_platform.monitoring.behavior.models import StepOrder

    answer_event_id = run.final_answer.event_id
    if answer_event_id is None:
        return tuple(steps), []
    by_id = {step.event_id: step for step in steps}
    if answer_event_id not in by_id:
        return tuple(steps), []
    before = []
    unresolved = []
    for step in steps:
        if step.event_id == answer_event_id:
            continue
        relation = reference_order.step_relation(step, by_id[answer_event_id], steps)
        if relation == StepOrder.BEFORE:
            before.append(step)
        elif relation == StepOrder.UNORDERED:
            unresolved.append(
                {
                    "event_id": step.event_id,
                    "answer_event_id": answer_event_id,
                    "reason": "unordered relative to answer",
                }
            )
    return tuple(before), sorted(unresolved, key=canonical_value)


def performance_run(count: int):
    steps = []
    for index in range(count):
        sequence = (
            None
            if index % 97 == 0
            else (index // 4) + (1 if index % 31 == 0 else 0)
        )
        parent = f"e{index - 4}" if index >= 4 and index % 20 == 0 else None
        bad = index % 20 == 10
        steps.append(
            RunStep(
                event_id=f"e{index}",
                producer=f"p{index % 4}",
                sequence=sequence,
                parent=parent,
                step_type="tool_completed",
                tool_name="search" if index % 2 else "lookup",
                arguments={"q": index % 7},
                result="ok" if not bad else None,
                success=False if bad else True,
                error_code="E1" if bad else None,
            )
        )
    return make_run(steps, visibility=Visibility.V3, answer_event_id=f"e{count - 1}")


def line_events(fn) -> int:
    count = 0
    previous = sys.gettrace()

    def trace(frame, event, arg):
        nonlocal count
        if event == "line":
            count += 1
        return trace

    sys.settrace(trace)
    try:
        fn()
    finally:
        sys.settrace(previous)
    return count


def test_line_event_growth_250_to_1000_within_5x_for_every_rule():
    small = performance_run(250)
    large = performance_run(1000)
    for rule_id in RULE_IDS:
        small_events = line_events(lambda: evaluate_rule(rule_id, small))
        large_events = line_events(lambda: evaluate_rule(rule_id, large))
        assert large_events <= 5 * small_events, (
            f"{rule_id}: {small_events} -> {large_events}"
        )


def test_premature_counts_tool_called_step():
    run = make_run(
        [structured_step("e1", "tool_called", tool_name="search", arguments={"q": "x"})],
        visibility=Visibility.V1,
        answer_event_id="e2",
    )
    assert_status(report_for("behavior.premature_answer", run), ReportStatus.NO_FINDING)


def test_premature_counts_unreported_completed_step():
    run = make_run(
        [
            tool_step(
                "e1",
                tool_name="search",
                result=None,
                success=None,
                result_reported=False,
                success_reported=False,
            )
        ],
        visibility=Visibility.V1,
        answer_event_id="e2",
    )
    assert_status(report_for("behavior.premature_answer", run), ReportStatus.NO_FINDING)


def test_premature_counts_failed_call_and_continued_owns_the_failure():
    steps = [
        tool_step("e1", tool_name="search", result=None, success=False, error_code="E1")
    ]
    run = make_run(steps, visibility=Visibility.V1, answer_event_id="e2")
    assert_status(report_for("behavior.premature_answer", run), ReportStatus.NO_FINDING)
    continued = make_run(steps, visibility=Visibility.V2, answer_event_id="e2")
    report = report_for("behavior.continued_after_bad_result", continued)
    assert_status(report, ReportStatus.NO_DATA)
    assert report.details["reason"] == "acknowledgement not reported"


def test_premature_tool_failed_condition_still_checks_other_required_tool():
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
        [tool_step("e1", tool_name="search", result=None, success=False, error_code="E1")],
        visibility=Visibility.V1,
        profile=profile,
        answer_event_id="e2",
    )
    assert_status(report_for("behavior.premature_answer", run), ReportStatus.SIGNAL)


def test_hesitation_observed_without_declaration_signals_profile_mismatch():
    profile = base_profile().model_copy(
        update={"reported_hesitation_kinds": ()}
    )
    run = make_run(
        [
            structured_step(
                "e1",
                "verification_attempted",
                hesitation_kind=HesitationKind.VERIFICATION,
            )
        ],
        visibility=Visibility.V2,
        profile=profile,
    )
    report = report_for("behavior.hesitation", run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.details["profile_mismatch"] is True
    assert report.details["undeclared_kinds"] == ["verification"]
    assert report.signals[0].details["profile_mismatch"] is True


def test_hesitation_not_observable_only_when_nothing_declared_and_nothing_seen():
    profile = base_profile().model_copy(
        update={"reported_hesitation_kinds": ()}
    )
    run = make_run([tool_step("e1")], visibility=Visibility.V2, profile=profile)
    assert_status(report_for("behavior.hesitation", run), ReportStatus.NOT_OBSERVABLE)


def test_hesitation_undeclared_kind_alongside_declared_records_mismatch():
    profile = base_profile().model_copy(
        update={"reported_hesitation_kinds": (HesitationKind.VERIFICATION,)}
    )
    run = make_run(
        [structured_step("e2", "abstention", hesitation_kind=HesitationKind.ABSTENTION)],
        visibility=Visibility.V2,
        profile=profile,
    )
    report = report_for("behavior.hesitation", run)
    assert_status(report, ReportStatus.SIGNAL)
    assert report.counts["abstention"] == 1
    assert report.details["undeclared_kinds"] == ["abstention"]
    assert report.details["profile_mismatch"] is True


def test_evaluate_run_uses_all_six_rules():
    run = generated_run(3)
    result = evaluate_run(run)
    assert len(result.reports) == 6
