from ai_eval_platform.monitoring.behavior import (
    Acknowledgement,
    Condition,
    ConditionKind,
    HesitationKind,
    ReportStatus,
    RequiredTool,
    RULE_IDS,
    RULE_VERSION,
    RULES,
    RuleConfig,
    Visibility,
    evaluate_run,
)
from tests.monitoring.behavior.builders import (
    assert_status,
    base_profile,
    make_run,
    structured_step,
    tool_step,
)


def mixed_faults_run():
    profile = base_profile().model_copy(
        update={
            "required_tools": (
                RequiredTool(tool_name="search", condition=Condition(kind=ConditionKind.ALWAYS)),
                RequiredTool(tool_name="lookup", condition=Condition(kind=ConditionKind.ALWAYS)),
                RequiredTool(tool_name="write_note", condition=Condition(kind=ConditionKind.ALWAYS)),
            )
        }
    )
    return make_run(
        [
            tool_step("e1", tool_name="search", parent="p1", arguments={"b": 2, "a": 1}, result="r1", success=True, source_ids=("src-safe",), data_age=1.0),
            tool_step("e2", tool_name="search", parent="p1", arguments={"a": 1, "b": 2}, result="r1", success=True),
            tool_step("e3", tool_name="search", parent="p1", arguments={"a": 1, "b": 2}, result="r1", success=True),
            tool_step("e4", tool_name="calc", arguments={"expr": "bad"}, result=None, success=False, error_code="TIMEOUT"),
            tool_step("e5", tool_name="weak_search", result="r5", success=True, source_ids=("src-1",), data_age=10.0),
            tool_step("e6", tool_name="lookup", parent="p1", result="r6", success=True),
            structured_step("e7", "verification_attempted", hesitation_kind=HesitationKind.VERIFICATION, acknowledgement=Acknowledgement.DENIED),
        ],
        visibility=Visibility.V3,
        profile=profile,
        cited_source_ids=("src-1",),
        answer_event_id="e8",
    )


def permutations(steps):
    return [
        tuple(reversed(steps)),
        steps[2:] + steps[:2],
        steps[::2] + steps[1::2],
        tuple(sorted(steps, key=lambda s: s.event_id, reverse=True)),
        steps[1:] + steps[:1],
    ]


def test_report_shape_and_all_six_rules_fire():
    report = evaluate_run(mixed_faults_run())
    assert report.run_id == "run-1"
    assert len(report.reports) == 6
    assert tuple(r.rule_id for r in report.reports) == RULE_IDS
    assert set(report.rule_versions.values()) == {RULE_VERSION}
    for rule_report in report.reports:
        assert_status(rule_report, ReportStatus.SIGNAL)
        assert set(rule_report.thresholds)
        assert rule_report.signals
        for signal in rule_report.signals:
            assert signal.rule_id == rule_report.rule_id
            assert signal.rule_version == RULE_VERSION
            assert signal.visibility == Visibility.V3
            assert len(signal.source_event_ids) == len(set(signal.source_event_ids))


def test_shuffled_input_gives_identical_report():
    run = mixed_faults_run()
    baseline = evaluate_run(run)
    for shuffled_steps in permutations(run.steps):
        shuffled = run.model_copy(update={"steps": shuffled_steps})
        assert evaluate_run(shuffled) == baseline


def test_repeated_event_id_counts_once():
    run = mixed_faults_run()
    baseline = evaluate_run(run)
    duplicated = run.model_copy(update={"steps": run.steps + (run.steps[0], run.steps[4],
                                                                 run.steps[0],)})
    assert evaluate_run(duplicated) == baseline
    loop = next(r for r in evaluate_run(duplicated).reports if r.rule_id == "behavior.loop")
    assert loop.signals[0].details["call_count"] == 3
    hesitation = next(r for r in evaluate_run(duplicated).reports if r.rule_id == "behavior.hesitation")
    assert hesitation.counts["verification"] == 1


def test_two_runs_of_same_input_are_identical():
    run = mixed_faults_run()
    assert evaluate_run(run) == evaluate_run(run)
    clone = run.model_copy(deep=True)
    assert evaluate_run(run) == evaluate_run(clone)


def test_config_is_reproducible():
    run = mixed_faults_run()
    config = RuleConfig(loop_minimum_calls=4)
    assert evaluate_run(run, config=config) == evaluate_run(run, config=config)


def test_one_crashing_rule_does_not_affect_others():
    run = mixed_faults_run()
    baseline = evaluate_run(run)

    def crash(_run, _config):
        raise RuntimeError("injected rule failure")

    registry = dict(RULES)
    registry["behavior.loop"] = crash
    result = evaluate_run(run, rules=registry)

    assert len(result.reports) == 6
    for baseline_report, crashed_report in zip(baseline.reports, result.reports):
        if baseline_report.rule_id == "behavior.loop":
            assert_status(crashed_report, ReportStatus.FAILED)
            assert crashed_report.rule_id == "behavior.loop"
            assert crashed_report.rule_version == RULE_VERSION
            assert crashed_report.signal_count == 0
            assert crashed_report.signals == ()
            assert set(crashed_report.thresholds)
            assert crashed_report.details["error_type"] == "RuntimeError"
        else:
            assert crashed_report == baseline_report


def test_evaluate_rule_matches_evaluate_run():
    from ai_eval_platform.monitoring.behavior import evaluate_rule

    run = mixed_faults_run()
    all_reports = evaluate_run(run)
    for rule_id in RULE_IDS:
        assert evaluate_rule(rule_id, run) == next(
            r for r in all_reports.reports if r.rule_id == rule_id
        )
