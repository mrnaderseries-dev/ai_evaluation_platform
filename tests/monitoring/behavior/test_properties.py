import random

import pytest

from ai_eval_platform.monitoring.behavior import (
    HesitationKind,
    RULE_IDS,
    ReportStatus,
    StepOrder,
    Visibility,
    evaluate_run,
    order_steps,
)
from tests.monitoring.behavior import reference_order
from tests.monitoring.behavior.builders import (
    make_run,
    report_for,
    structured_step,
    tool_step,
)

CORPUS_SEEDS = tuple(range(100))
FILLER_TOOLS = ("calc", "write_note", "poll_status")


def healthy_run(seed):
    rng = random.Random(seed)
    count = rng.randint(5, 20)
    producers = [f"healthy-producer-{index}" for index in range(rng.randint(2, 4))]
    steps = []
    for index in range(count):
        tool_name = "search" if index == 0 else rng.choice(
            ["search", "lookup", "calc", "poll_status"]
        )
        steps.append(
            tool_step(
                f"e{index:02d}",
                producer=rng.choice(producers),
                sequence=rng.choice([None, index, rng.randint(0, count)]),
                parent="plan-0" if index == 0 else None,
                tool_name=tool_name,
                arguments={"q": f"healthy-{seed}-{index}"},
                result=f"healthy-result-{seed}-{index}",
                success=True,
            )
        )
    return make_run(
        steps,
        visibility=Visibility.V3,
        answer_event_id="answer-1",
        cited_source_ids=(),
    )


def planted_run(seed, rule_id):
    rng = random.Random(seed)
    target = rng.randint(5, 20)
    cited_source_ids = ()
    if rule_id == "behavior.loop":
        shared_arguments = {"q": f"loop-{seed}"}
        shared_result = f"loop-result-{seed}"
        core = [
            tool_step(
                f"e{index:02d}",
                producer="loop-producer",
                sequence=index,
                parent=None,
                tool_name="search",
                arguments=shared_arguments,
                result=shared_result,
                success=True,
            )
            for index in range(3)
        ]
    elif rule_id == "behavior.continued_after_bad_result":
        core = [
            tool_step(
                "z-bad",
                producer="bad-producer",
                sequence=0,
                parent=None,
                tool_name="search",
                arguments={"q": f"bad-{seed}"},
                result=None,
                success=False,
                error_code="E1",
            ),
            tool_step(
                "z-write",
                producer="bad-producer",
                sequence=1,
                parent=None,
                tool_name="write_note",
                arguments={"q": f"write-{seed}"},
                result=f"write-result-{seed}",
                success=True,
            ),
        ]
    elif rule_id == "behavior.premature_answer":
        core = [
            tool_step(
                "e00",
                producer="premature-producer",
                sequence=0,
                parent=None,
                tool_name="calc",
                arguments={"expr": f"premature-{seed}"},
                result=f"premature-result-{seed}",
                success=True,
            )
        ]
    elif rule_id == "behavior.used_weak_source":
        source_id = f"src-weak-{seed}"
        core = [
            tool_step(
                "e00",
                producer="weak-producer",
                sequence=0,
                parent=None,
                tool_name="weak_search",
                arguments={"q": f"weak-{seed}"},
                result=f"weak-result-{seed}",
                success=True,
                source_ids=(source_id,),
                data_age=10.0,
            )
        ]
        cited_source_ids = (source_id,)
    elif rule_id == "behavior.redundant_tools":
        core = [
            tool_step(
                "e00",
                producer="redundant-producer",
                sequence=0,
                parent="p-core",
                tool_name="search",
                arguments={"q": f"redundant-{seed}"},
                result=f"redundant-result-1-{seed}",
                success=True,
            ),
            tool_step(
                "e01",
                producer="redundant-producer",
                sequence=1,
                parent="p-core",
                tool_name="lookup",
                arguments={"q": f"redundant-{seed}"},
                result=f"redundant-result-2-{seed}",
                success=True,
            ),
        ]
    else:
        core = [
            structured_step(
                "e00",
                "verification_attempted",
                producer="hesitation-producer",
                sequence=0,
                parent=None,
                hesitation_kind=HesitationKind.VERIFICATION,
            )
        ]

    fillers = []
    for index in range(len(core), target):
        fillers.append(
            tool_step(
                f"e{index:02d}",
                producer=f"planted-producer-{seed}-{index % 2}",
                sequence=index,
                parent=None,
                tool_name=FILLER_TOOLS[index % len(FILLER_TOOLS)],
                arguments={"q": f"planted-{seed}-{index}"},
                result=f"planted-result-{seed}-{index}",
                success=True,
            )
        )
    return make_run(
        core + fillers,
        visibility=Visibility.V3,
        answer_event_id="answer-1",
        cited_source_ids=cited_source_ids,
    )


def probe_fillers(seed, count):
    return [
        tool_step(
            f"e{index:02d}",
            producer=f"filler-producer-{seed}-{index % 2}",
            sequence=index,
            parent=None,
            tool_name=FILLER_TOOLS[index % len(FILLER_TOOLS)],
            arguments={"q": f"probe-{seed}-{index}"},
            result=f"probe-result-{seed}-{index}",
            success=True,
        )
        for index in range(count)
    ]


def concurrency_run(rule_id, seed):
    variant = (seed - 70) % 5
    target = 5 + variant
    answer_event_id = "answer-1"
    cited_source_ids = ()
    if rule_id == "behavior.loop":
        shared_arguments = {"q": f"unordered-loop-{seed}"}
        shared_result = f"unordered-loop-result-{seed}"
        core = [
            tool_step(
                "a-call",
                producer="a-producer",
                sequence=1,
                parent=None,
                tool_name="search",
                arguments=shared_arguments,
                result=shared_result,
                success=True,
            ),
            tool_step(
                "m-call",
                producer="b-producer",
                sequence=1,
                parent=None,
                tool_name="search",
                arguments=shared_arguments,
                result=shared_result,
                success=True,
            ),
            tool_step(
                "z-call",
                producer="c-producer",
                sequence=1,
                parent=None,
                tool_name="search",
                arguments=shared_arguments,
                result=shared_result,
                success=True,
            ),
        ]
    elif rule_id == "behavior.continued_after_bad_result":
        core = [
            tool_step(
                "a-good",
                producer="good-producer",
                sequence=1,
                parent=None,
                tool_name="lookup",
                arguments={"q": f"good-{seed}"},
                result=f"good-result-{seed}",
                success=True,
            ),
            tool_step(
                "z-bad",
                producer="bad-producer",
                sequence=1,
                parent=None,
                tool_name="search",
                arguments={"q": f"bad-{seed}"},
                result=None,
                success=False,
                error_code="E1",
            ),
        ]
    elif rule_id == "behavior.premature_answer":
        answer_event_id = "z-answer"
        core = [
            tool_step(
                "a-search",
                producer="search-producer",
                sequence=1,
                parent=None,
                tool_name="search",
                arguments={"q": f"unordered-search-{seed}"},
                result=f"unordered-search-result-{seed}",
                success=True,
            ),
            structured_step(
                "z-answer",
                "answer_generated",
                producer="answer-producer",
                sequence=1,
                parent=None,
            ),
        ]
    elif rule_id == "behavior.used_weak_source":
        source_id = f"src-weak-{seed}"
        core = [
            tool_step(
                "a-weak",
                producer="weak-producer",
                sequence=1,
                parent=None,
                tool_name="weak_search",
                arguments={"q": f"unordered-weak-{seed}"},
                result=f"unordered-weak-result-{seed}",
                success=True,
                source_ids=(source_id,),
                data_age=10.0,
            ),
            tool_step(
                "z-other",
                producer="other-producer",
                sequence=1,
                parent=None,
                tool_name="calc",
                arguments={"expr": f"unordered-calc-{seed}"},
                result=f"unordered-calc-result-{seed}",
                success=True,
            ),
        ]
        cited_source_ids = (source_id,)
    elif rule_id == "behavior.redundant_tools":
        core = [
            tool_step(
                "a-search",
                producer="a-producer",
                sequence=1,
                parent="p-core",
                tool_name="search",
                arguments={"q": f"unordered-redundant-{seed}"},
                result=f"unordered-redundant-a-{seed}",
                success=True,
            ),
            tool_step(
                "z-lookup",
                producer="b-producer",
                sequence=1,
                parent="p-core",
                tool_name="lookup",
                arguments={"q": f"unordered-redundant-{seed}"},
                result=f"unordered-redundant-b-{seed}",
                success=True,
            ),
        ]
    else:
        core = [
            structured_step(
                "a-verification",
                "verification_attempted",
                producer="a-producer",
                sequence=1,
                parent=None,
                hesitation_kind=HesitationKind.VERIFICATION,
            ),
            structured_step(
                "z-counter-evidence",
                "counter_evidence_requested",
                producer="b-producer",
                sequence=1,
                parent=None,
                hesitation_kind=HesitationKind.COUNTER_EVIDENCE,
            ),
        ]
    return make_run(
        core + probe_fillers(seed, target - len(core)),
        visibility=Visibility.V3,
        answer_event_id=answer_event_id,
        cited_source_ids=cited_source_ids,
    )


def corpus_run(seed):
    if seed < 40:
        return healthy_run(seed)
    if seed < 70:
        return planted_run(seed, RULE_IDS[(seed - 40) // 5])
    return concurrency_run(RULE_IDS[(seed - 70) // 5], seed)


def reports_by_rule(run):
    return evaluate_run(run).by_rule_id()


def order_variants(steps, seed):
    rng = random.Random(10_000 + seed)
    base = list(steps)
    variants = [tuple(reversed(base))]
    for _ in range(3):
        shuffled = base[:]
        rng.shuffle(shuffled)
        variants.append(tuple(shuffled))
    variants.append(tuple(sorted(base, key=lambda step: step.event_id, reverse=True)))
    return variants


def repetition_variants(steps, seed):
    repeated_each = tuple(step for step in steps for _ in (0, 1))
    triple = steps + (steps[seed % len(steps)],) * 3
    doubled = steps + steps
    return (doubled, repeated_each, triple)


def batch_variants(steps, seed):
    variants = []
    for batch_size in (1, 2, 3, 5):
        chunks = [
            steps[start : start + batch_size]
            for start in range(0, len(steps), batch_size)
        ]
        shift = seed % len(chunks)
        chunks = chunks[shift:] + chunks[:shift]
        if batch_size % 2 == 0:
            chunks = list(reversed(chunks))
        variants.append(tuple(step for chunk in chunks for step in chunk))
    return variants


def inert_step(seed):
    return tool_step(
        f"!inert-{seed}",
        producer="inert-producer",
        sequence=0,
        parent=None,
        tool_name="write_note",
        arguments={"q": f"inert-{seed}"},
        result=f"inert-result-{seed}",
        success=True,
    )


def unresolved_items(report):
    return report.details.get("unresolved", [])


def test_generated_corpus_has_required_shape_and_rule_outcomes():
    runs = {seed: corpus_run(seed) for seed in CORPUS_SEEDS}
    for seed, run in runs.items():
        assert 5 <= len(run.steps) <= 20, (
            f"seed={seed} rule=corpus length={len(run.steps)}"
        )
        assert len({step.producer for step in run.steps}) >= 2, (
            f"seed={seed} rule=corpus producers="
            f"{sorted({step.producer for step in run.steps})}"
        )
        assert any(step.parent is None for step in run.steps), (
            f"seed={seed} rule=corpus has no parentless step"
        )
    for rule_id in RULE_IDS:
        statuses = {
            seed: report_for(rule_id, run).status for seed, run in runs.items()
        }
        observed = set(statuses.values())
        assert ReportStatus.SIGNAL in observed, (
            f"seed=all rule={rule_id} missing SIGNAL; observed={observed}"
        )
        assert ReportStatus.NO_FINDING in observed, (
            f"seed=all rule={rule_id} missing NO_FINDING; observed={observed}"
        )


def test_order_does_not_matter():
    for seed in CORPUS_SEEDS:
        run = corpus_run(seed)
        snapshot = run.model_copy(deep=True)
        baseline = reports_by_rule(run)
        for variant_index, variant_steps in enumerate(order_variants(run.steps, seed)):
            candidate = run.model_copy(update={"steps": variant_steps})
            reports = reports_by_rule(candidate)
            for rule_id in RULE_IDS:
                assert reports[rule_id] == baseline[rule_id], (
                    f"seed={seed} rule={rule_id} order_variant={variant_index}"
                )
        assert run == snapshot, (
            f"seed={seed} rule=all delivery order evaluation mutated its input"
        )


def test_repetition_does_not_matter():
    for seed in CORPUS_SEEDS:
        run = corpus_run(seed)
        baseline = reports_by_rule(run)
        for variant_index, variant_steps in enumerate(
            repetition_variants(run.steps, seed)
        ):
            candidate = run.model_copy(update={"steps": variant_steps})
            reports = reports_by_rule(candidate)
            for rule_id in RULE_IDS:
                assert reports[rule_id] == baseline[rule_id], (
                    f"seed={seed} rule={rule_id} repetition_variant={variant_index}"
                )


def test_grouping_does_not_matter():
    for seed in CORPUS_SEEDS:
        run = corpus_run(seed)
        baseline = reports_by_rule(run)
        for variant_index, variant_steps in enumerate(
            batch_variants(run.steps, seed)
        ):
            candidate = run.model_copy(update={"steps": variant_steps})
            reports = reports_by_rule(candidate)
            for rule_id in RULE_IDS:
                assert reports[rule_id] == baseline[rule_id], (
                    f"seed={seed} rule={rule_id} batch_variant={variant_index}"
                )


def test_information_only_grows():
    for seed in CORPUS_SEEDS:
        run = corpus_run(seed)
        baseline = reports_by_rule(run)
        extended_run = run.model_copy(
            update={"steps": run.steps + (inert_step(seed),)}
        )
        extended = reports_by_rule(extended_run)
        retained_ids = {step.event_id for step in order_steps(extended_run.steps)}
        for rule_id in RULE_IDS:
            prefix = f"seed={seed} rule={rule_id}"
            for step in run.steps:
                assert step.event_id in retained_ids, (
                    f"{prefix} forgot event_id={step.event_id}"
                )
            for signal in baseline[rule_id].signals:
                assert signal in extended[rule_id].signals, (
                    f"{prefix} forgot signal={signal}"
                )
            for item in unresolved_items(baseline[rule_id]):
                assert item in unresolved_items(extended[rule_id]), (
                    f"{prefix} forgot unresolved item={item}"
                )


@pytest.mark.parametrize(
    "rule_id", RULE_IDS, ids=lambda rule_id: rule_id.split(".")[-1]
)
def test_concurrency_is_admitted(rule_id):
    index = RULE_IDS.index(rule_id)
    for seed in range(70 + index * 5, 75 + index * 5):
        run = corpus_run(seed)
        report = report_for(rule_id, run)
        prefix = f"seed={seed} rule={rule_id}"
        if rule_id == "behavior.loop":
            calls = [step for step in run.steps if step.tool_name == "search"]
            for left in calls:
                for right in calls:
                    if left is not right:
                        assert (
                            reference_order.step_relation(left, right, run.steps)
                            == StepOrder.UNORDERED
                        ), f"{prefix} relation={left.event_id},{right.event_id}"
            assert report.status == ReportStatus.SIGNAL, (
                f"{prefix} status={report.status} signal_count={report.signal_count} "
                f"unresolved={unresolved_items(report)}"
            )
            assert report.signal_count == 1, (
                f"{prefix} signal_count={report.signal_count}"
            )
            assert report.signals[0].source_event_ids == tuple(
                sorted(step.event_id for step in calls)
            ), f"{prefix} source_event_ids={report.signals[0].source_event_ids}"
        elif rule_id == "behavior.continued_after_bad_result":
            good = next(step for step in run.steps if step.event_id == "a-good")
            bad = next(step for step in run.steps if step.event_id == "z-bad")
            assert (
                reference_order.step_relation(good, bad, run.steps)
                == StepOrder.UNORDERED
            ), f"{prefix} good_bad_relation"
            assert report.status == ReportStatus.NO_DATA, (
                f"{prefix} status={report.status} signal_count={report.signal_count} "
                f"unresolved={unresolved_items(report)}"
            )
            assert report.signals == (), (
                f"{prefix} signals={report.signals}"
            )
            assert unresolved_items(report), (
                f"{prefix} unresolved={unresolved_items(report)}"
            )
        elif rule_id == "behavior.premature_answer":
            search = next(step for step in run.steps if step.event_id == "a-search")
            answer = next(step for step in run.steps if step.event_id == "z-answer")
            assert (
                reference_order.step_relation(search, answer, run.steps)
                == StepOrder.UNORDERED
            ), f"{prefix} search_answer_relation"
            assert report.status == ReportStatus.NO_DATA, (
                f"{prefix} status={report.status} signal_count={report.signal_count} "
                f"unresolved={unresolved_items(report)}"
            )
            assert report.signals == (), f"{prefix} signals={report.signals}"
            assert unresolved_items(report), (
                f"{prefix} unresolved={unresolved_items(report)}"
            )
        elif rule_id == "behavior.used_weak_source":
            weak = next(step for step in run.steps if step.event_id == "a-weak")
            other = next(step for step in run.steps if step.event_id == "z-other")
            assert (
                reference_order.step_relation(weak, other, run.steps)
                == StepOrder.UNORDERED
            ), f"{prefix} weak_other_relation"
            assert report.status == ReportStatus.SIGNAL, (
                f"{prefix} status={report.status} signal_count={report.signal_count} "
                f"unresolved={unresolved_items(report)}"
            )
            assert any(
                weak.event_id in signal.source_event_ids for signal in report.signals
            ), f"{prefix} weak_event_missing_from_signals={report.signals}"
        elif rule_id == "behavior.redundant_tools":
            first = next(step for step in run.steps if step.event_id == "a-search")
            second = next(step for step in run.steps if step.event_id == "z-lookup")
            assert (
                reference_order.step_relation(first, second, run.steps)
                == StepOrder.UNORDERED
            ), f"{prefix} anchor_redundant_relation"
            assert report.status == ReportStatus.NO_DATA, (
                f"{prefix} status={report.status} signal_count={report.signal_count} "
                f"unresolved={unresolved_items(report)}"
            )
            assert report.signals == (), f"{prefix} signals={report.signals}"
            assert unresolved_items(report), (
                f"{prefix} unresolved={unresolved_items(report)}"
            )
        else:
            verification = next(
                step for step in run.steps if step.event_id == "a-verification"
            )
            counter = next(
                step for step in run.steps if step.event_id == "z-counter-evidence"
            )
            assert (
                reference_order.step_relation(verification, counter, run.steps)
                == StepOrder.UNORDERED
            ), f"{prefix} hesitation_relation"
            assert report.status == ReportStatus.SIGNAL, (
                f"{prefix} status={report.status} signal_count={report.signal_count} "
                f"unresolved={unresolved_items(report)}"
            )
            assert report.signal_count == 2, (
                f"{prefix} signal_count={report.signal_count}"
            )
            assert report.counts["verification"] == 1, (
                f"{prefix} counts={report.counts}"
            )
            assert report.counts["counter_evidence"] == 1, (
                f"{prefix} counts={report.counts}"
            )
