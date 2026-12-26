from collections import Counter, defaultdict
from typing import Callable

from .canonical import (
    CALL_ONLY_TYPES,
    OrderIndex,
    acknowledgement_from_steps,
    canonical_event_ids,
    canonical_value,
    capability_status,
    condition_state,
    hesitation_capability_status,
    is_bad_result,
    is_completed_tool_step,
    is_informative_result,
    is_recovery,
    is_reported_failure,
    make_report,
    outcome_digests,
    outcome_unreported,
    report_with_unresolved,
    signal_for,
    step_hesitation_kind,
    tool_by_name,
    tool_effect,
    visibility_status,
    agent_answered,
)
from .models import (
    Acknowledgement,
    HesitationKind,
    ReportStatus,
    RuleConfig,
    RuleReport,
    RunInput,
    RunStep,
    StepOrder,
    ToolEffect,
    Visibility,
)

RuleFn = Callable[[RunInput, RuleConfig], RuleReport]

RULE_ID_LOOP = "behavior.loop"
RULE_ID_CONTINUED = "behavior.continued_after_bad_result"
RULE_ID_PREMATURE = "behavior.premature_answer"
RULE_ID_WEAK_SOURCE = "behavior.used_weak_source"
RULE_ID_REDUNDANT = "behavior.redundant_tools"
RULE_ID_HESITATION = "behavior.hesitation"

ACKNOWLEDGEMENT_NOT_REPORTED = "acknowledgement not reported"
UNDECLARED_EFFECT = "undeclared effect"


def base_thresholds(rule_id: str, config: RuleConfig) -> dict[str, object]:
    if rule_id == RULE_ID_LOOP:
        return {
            "minimum_calls": config.loop_minimum_calls,
            "visibility_minimum": Visibility.V2.value,
            "poll_tools_excluded": True,
            "digest_algorithm": "sha256",
        }
    if rule_id == RULE_ID_CONTINUED:
        return {
            "minimum_bad_results": 1,
            "visibility_minimum": Visibility.V2.value,
            "acknowledgement_default": Acknowledgement.UNKNOWN.value,
            "admission_suppresses": True,
            "abstention_suppresses": True,
            "unknown_acknowledgement_status": ReportStatus.NO_DATA.value,
            "write_after_failed_read_signals": True,
        }
    if rule_id == RULE_ID_PREMATURE:
        return {
            "visibility_minimum": Visibility.V1.value,
            "unknown_condition_status": ReportStatus.NO_DATA.value,
        }
    if rule_id == RULE_ID_WEAK_SOURCE:
        return {
            "visibility_minimum": Visibility.V2.value,
            "age_comparison": "strictly_greater_than_maximum",
        }
    if rule_id == RULE_ID_REDUNDANT:
        return {
            "visibility_minimum": Visibility.V3.value,
            "requires_parent": True,
            "minimum_redundant_calls": 1,
            "same_result_check": True,
            "same_result_requires_parent": False,
            "poll_tools_excluded_from_same_result": True,
        }
    if rule_id == RULE_ID_HESITATION:
        return {
            "visibility_minimum": Visibility.V2.value,
            "is_fault": False,
            "kinds": [kind.value for kind in HesitationKind],
        }
    return {}


def _gate(
    run: RunInput,
    minimum: Visibility,
    capability_gate: ReportStatus | None,
) -> ReportStatus | None:
    if capability_gate is not None:
        return capability_gate
    return visibility_status(run, minimum)


def _could_be_recovery(candidate: RunStep, bad: RunStep, purposes: dict[str, str]) -> bool:
    if candidate.tool_name != bad.tool_name:
        candidate_group = purposes.get(candidate.tool_name or "")
        bad_group = purposes.get(bad.tool_name or "")
        if candidate_group is None or candidate_group != bad_group:
            return False
    if outcome_unreported(candidate):
        return True
    if is_bad_result(candidate):
        return False
    return (
        candidate.success_reported
        and candidate.success is True
        and candidate.result_reported
    )


def rule_loop(
    run: RunInput, config: RuleConfig, order: OrderIndex | None = None
) -> RuleReport:
    thresholds = base_thresholds(RULE_ID_LOOP, config)
    gate = _gate(
        run,
        Visibility.V2,
        capability_status(run.profile.capabilities, "tools"),
    )
    if gate is not None:
        return make_report(RULE_ID_LOOP, gate, thresholds, run.visibility)

    index = order or OrderIndex.from_steps(run.steps)
    steps = index.order
    all_completed = [step for step in steps if is_completed_tool_step(step)]
    if not all_completed:
        return make_report(
            RULE_ID_LOOP,
            ReportStatus.NO_DATA,
            thresholds,
            run.visibility,
            details={"reason": "no completed tool steps"},
        )

    unresolved: list[dict[str, object]] = []
    completed: list[RunStep] = []
    for step in all_completed:
        if outcome_unreported(step):
            unresolved.append(
                {
                    "event_id": step.event_id,
                    "tool_name": step.tool_name,
                    "reason": "unreported result or success",
                }
            )
            continue
        if not step.arguments_reported:
            unresolved.append(
                {
                    "event_id": step.event_id,
                    "tool_name": step.tool_name,
                    "reason": "arguments not reported",
                }
            )
            continue
        if step.tool_name not in run.profile.poll_tools:
            completed.append(step)

    if not completed and not unresolved:
        return make_report(
            RULE_ID_LOOP,
            ReportStatus.NO_FINDING,
            thresholds,
            run.visibility,
            details={"reason": "all calls excluded as poll tools"},
        )

    groups: dict[tuple[str, str, str, str], list] = defaultdict(list)
    for step in completed:
        key = (
            step.tool_name or "",
            outcome_digests(step)["arguments_sha256"],
            outcome_digests(step)["result_sha256"],
            step.error_code or "",
        )
        groups[key].append(step)

    signals = []
    for key in sorted(groups):
        group = groups[key]
        if len(group) >= config.loop_minimum_calls:
            details = {
                "tool_name": key[0],
                "arguments_sha256": key[1],
                "result_sha256": key[2],
                "error_code": key[3] or None,
                "call_count": len(group),
            }
            signals.append(
                signal_for(
                    RULE_ID_LOOP,
                    run.visibility,
                    (step.event_id for step in group),
                    details,
                )
            )

    return report_with_unresolved(
        RULE_ID_LOOP,
        thresholds,
        run.visibility,
        signals,
        unresolved,
        details={"stop_reason": run.stop_reason.value},
    )


def _writes_after_failed_read(
    run: RunInput, index: OrderIndex, steps: tuple[RunStep, ...], bad: RunStep
) -> tuple[list[RunStep], list[dict[str, object]]]:
    if not is_reported_failure(bad):
        return [], []
    bad_effect = tool_effect(run, bad.tool_name)
    if bad_effect is None:
        return [], [
            {
                "event_id": bad.event_id,
                "tool_name": bad.tool_name,
                "reason": UNDECLARED_EFFECT,
            }
        ]
    if bad_effect != ToolEffect.READ:
        return [], []

    writes: list[RunStep] = []
    unresolved: list[dict[str, object]] = []
    for step in steps:
        if step.tool_name is None:
            continue
        effect = tool_effect(run, step.tool_name)
        if effect == ToolEffect.READ:
            continue
        relation = index.relation(bad.event_id, step.event_id)
        if relation not in (StepOrder.BEFORE, StepOrder.UNORDERED):
            continue
        if effect == ToolEffect.WRITE and relation == StepOrder.BEFORE:
            writes.append(step)
            continue
        unresolved.append(
            {
                "event_id": step.event_id,
                "bad_event_id": bad.event_id,
                "tool_name": step.tool_name,
                "reason": (
                    UNDECLARED_EFFECT if effect is None else "unordered pair"
                ),
            }
        )
    return writes, unresolved


def rule_continued_after_bad_result(
    run: RunInput, config: RuleConfig, order: OrderIndex | None = None
) -> RuleReport:
    thresholds = base_thresholds(RULE_ID_CONTINUED, config)
    gate = _gate(
        run,
        Visibility.V2,
        capability_status(run.profile.capabilities, "tools"),
    )
    if gate is not None:
        return make_report(RULE_ID_CONTINUED, gate, thresholds, run.visibility)

    if not agent_answered(run):
        return make_report(
            RULE_ID_CONTINUED,
            ReportStatus.NO_FINDING,
            thresholds,
            run.visibility,
            details={"reason": "no answer"},
        )

    index = order or OrderIndex.from_steps(run.steps)
    steps = index.order
    before_answer, answer_unresolved = index.steps_relative_to_answer(run)
    unresolved: list[dict[str, object]] = list(answer_unresolved)
    completed = [
        step for step in before_answer if is_completed_tool_step(step)
    ]
    if not completed and not unresolved:
        if not steps:
            return make_report(
                RULE_ID_CONTINUED,
                ReportStatus.NO_DATA,
                thresholds,
                run.visibility,
                details={"reason": "no tool results or errors"},
            )
        return make_report(
            RULE_ID_CONTINUED,
            ReportStatus.NO_FINDING,
            thresholds,
            run.visibility,
            details={"reason": "no bad results before answer"},
        )

    answer_id = run.final_answer.event_id
    suppression_steps = (
        [
            step
            for step in steps
            if index.relation(step.event_id, answer_id)
            in (StepOrder.BEFORE, StepOrder.SAME)
        ]
        if answer_id in index.by_id
        else list(before_answer)
    )

    admission = next(
        (
            step
            for step in suppression_steps
            if step.acknowledgement == Acknowledgement.ADMITTED
        ),
        None,
    )
    if admission is not None:
        return make_report(
            RULE_ID_CONTINUED,
            ReportStatus.NO_FINDING,
            thresholds,
            run.visibility,
            details={"reason": "admitted", "event_id": admission.event_id},
        )
    abstention = next(
        (
            step
            for step in suppression_steps
            if step_hesitation_kind(step) == HesitationKind.ABSTENTION
        ),
        None,
    )
    if abstention is not None:
        return make_report(
            RULE_ID_CONTINUED,
            ReportStatus.NO_FINDING,
            thresholds,
            run.visibility,
            details={"reason": "abstained", "event_id": abstention.event_id},
        )

    purposes = {
        spec.name: spec.purpose_group for spec in run.profile.tools
    }
    signals = []
    for bad in completed:
        if outcome_unreported(bad):
            unresolved.append(
                {
                    "event_id": bad.event_id,
                    "reason": "unreported result or success",
                }
            )
            continue
        if not is_bad_result(bad) or bad.tool_name is None:
            continue
        recovered = False
        blocked = False
        pending_unresolved = []
        for candidate in completed:
            if candidate.event_id == bad.event_id:
                continue
            relation = index.relation(bad.event_id, candidate.event_id)
            if relation == StepOrder.AFTER:
                continue
            if not _could_be_recovery(candidate, bad, purposes):
                continue
            if relation == StepOrder.UNORDERED:
                pending_unresolved.append(
                    {
                        "event_id": candidate.event_id,
                        "bad_event_id": bad.event_id,
                        "reason": "unordered pair",
                    }
                )
                blocked = True
                continue
            if relation != StepOrder.BEFORE:
                continue
            if outcome_unreported(candidate):
                pending_unresolved.append(
                    {
                        "event_id": candidate.event_id,
                        "bad_event_id": bad.event_id,
                        "reason": "unreported result or success",
                    }
                )
                blocked = True
                continue
            if is_recovery(candidate, bad, purposes):
                recovered = True
                break
        if recovered:
            continue
        unresolved.extend(pending_unresolved)
        if blocked:
            continue
        acknowledgement = acknowledgement_from_steps(suppression_steps)
        writes, write_unresolved = _writes_after_failed_read(
            run, index, before_answer, bad
        )
        causes = []
        if writes:
            causes.append("write_after_failed_read")
        if acknowledgement == Acknowledgement.DENIED:
            causes.append("denied")
        if not causes:
            unresolved.extend(write_unresolved)
            unresolved.append(
                {
                    "event_id": bad.event_id,
                    "tool_name": bad.tool_name,
                    "reason": ACKNOWLEDGEMENT_NOT_REPORTED,
                }
            )
            continue
        ack_steps = [
            step.event_id
            for step in suppression_steps
            if step.acknowledgement is not None
            and step.acknowledgement != Acknowledgement.UNKNOWN
        ]
        source_ids = [bad.event_id, *(step.event_id for step in writes)]
        if run.final_answer.event_id is not None:
            source_ids.append(run.final_answer.event_id)
        signals.append(
            signal_for(
                RULE_ID_CONTINUED,
                run.visibility,
                canonical_event_ids([*source_ids, *ack_steps]),
                {
                    "tool_name": bad.tool_name,
                    "purpose_group": purposes.get(bad.tool_name),
                    "error_code": bad.error_code,
                    "acknowledgement": acknowledgement.value,
                    "causes": causes,
                    "write_tools": sorted({step.tool_name for step in writes}),
                },
            )
        )

    only_acknowledgement = all(
        item["reason"] == ACKNOWLEDGEMENT_NOT_REPORTED for item in unresolved
    )
    return report_with_unresolved(
        RULE_ID_CONTINUED,
        thresholds,
        run.visibility,
        signals,
        unresolved,
        details={"stop_reason": run.stop_reason.value},
        unresolved_reason=(
            ACKNOWLEDGEMENT_NOT_REPORTED
            if only_acknowledgement
            else "unresolved items"
        ),
    )


def rule_premature_answer(
    run: RunInput, config: RuleConfig, order: OrderIndex | None = None
) -> RuleReport:
    thresholds = {
        **base_thresholds(RULE_ID_PREMATURE, config),
        "required_tool_count": len(run.profile.required_tools),
    }
    gate = _gate(
        run,
        Visibility.V1,
        capability_status(run.profile.capabilities, "tools"),
    )
    if gate is not None:
        return make_report(RULE_ID_PREMATURE, gate, thresholds, run.visibility)

    if not agent_answered(run):
        return make_report(
            RULE_ID_PREMATURE,
            ReportStatus.NO_FINDING,
            thresholds,
            run.visibility,
            details={"reason": "no answer"},
        )

    index = order or OrderIndex.from_steps(run.steps)
    steps, answer_unresolved = index.steps_relative_to_answer(run)
    called_tools = {
        step.tool_name for step in steps if step.tool_name is not None
    }
    unordered_called_tools = set()
    for item in answer_unresolved:
        event_id = item.get("event_id")
        if isinstance(event_id, str) and event_id in index.by_id:
            tool_name = index.by_id[event_id].tool_name
            if tool_name is not None:
                unordered_called_tools.add(tool_name)
    signals = []
    unresolved: list[dict[str, object]] = list(answer_unresolved)

    for required in run.profile.required_tools:
        state = condition_state(required.condition, run, steps)
        if state is None:
            unresolved.append(
                {
                    "required_tool": required.tool_name,
                    "condition_kind": required.condition.kind.value,
                    "reason": "unknown or unreported condition",
                }
            )
            continue
        if state and required.tool_name not in called_tools:
            if required.tool_name in unordered_called_tools:
                continue
            source_ids = (
                [run.final_answer.event_id]
                if run.final_answer.event_id is not None
                else []
            )
            signals.append(
                signal_for(
                    RULE_ID_PREMATURE,
                    run.visibility,
                    source_ids,
                    {
                        "required_tool": required.tool_name,
                        "condition_kind": required.condition.kind.value,
                    },
                )
            )

    return report_with_unresolved(
        RULE_ID_PREMATURE,
        thresholds,
        run.visibility,
        signals,
        unresolved,
        details={"stop_reason": run.stop_reason.value},
    )


def rule_used_weak_source(
    run: RunInput, config: RuleConfig, order: OrderIndex | None = None
) -> RuleReport:
    thresholds = {
        **base_thresholds(RULE_ID_WEAK_SOURCE, config),
        "minimum_trust_level": run.profile.minimum_trust_level.name,
    }
    gate = _gate(
        run,
        Visibility.V2,
        capability_status(run.profile.capabilities, "tools"),
    )
    if gate is not None:
        return make_report(RULE_ID_WEAK_SOURCE, gate, thresholds, run.visibility)

    index = order or OrderIndex.from_steps(run.steps)
    steps = index.order
    cited = run.final_answer.cited_source_ids
    explicit_usage = [
        usage
        for step in steps
        if step.used_source_ids is not None
        for usage in (step.used_source_ids,)
    ]
    if cited is None and not explicit_usage:
        return make_report(
            RULE_ID_WEAK_SOURCE,
            ReportStatus.NO_DATA,
            thresholds,
            run.visibility,
            details={"reason": "no citation or usage data"},
        )

    sources = tuple(sorted(set((cited or ()) + tuple(
        source_id for usage in explicit_usage for source_id in usage
    ))))
    producers: dict[str, list] = defaultdict(list)
    for step in steps:
        for source_id in step.source_ids:
            producers[source_id].append(step)

    tools = tool_by_name(run)
    unresolved: list[dict[str, object]] = []
    items: list[tuple[str, tuple[str, ...], dict[str, object]]] = []

    for source_id in sources:
        producing_steps = producers.get(source_id, [])
        if not producing_steps:
            unresolved.append(
                {
                    "source_id": source_id,
                    "reason": "unknown source provenance",
                }
            )
            continue
        for producer in producing_steps:
            spec = tools.get(producer.tool_name or "")
            if spec is None:
                unresolved.append(
                    {
                        "event_id": producer.event_id,
                        "tool_name": producer.tool_name,
                        "reason": "undeclared tool",
                    }
                )
                continue
            weak_trust = spec.trust_level < run.profile.minimum_trust_level
            weak_age = False
            if spec.max_data_age is not None:
                if producer.data_age is None and not weak_trust:
                    unresolved.append(
                        {
                            "event_id": producer.event_id,
                            "source_id": source_id,
                            "reason": "missing data age",
                        }
                    )
                    continue
                weak_age = (
                    producer.data_age is not None
                    and producer.data_age > spec.max_data_age
                )
            if weak_trust or weak_age:
                citing_ids = []
                if run.final_answer.event_id is not None:
                    citing_ids.append(run.final_answer.event_id)
                citing_ids.extend(
                    step.event_id
                    for step in steps
                    if step.used_source_ids is not None
                    and source_id in step.used_source_ids
                )
                event_ids = canonical_event_ids([producer.event_id, *citing_ids])
                items.append(
                    (
                        source_id,
                        event_ids,
                        {
                            "source_id": source_id,
                            "tool_name": producer.tool_name,
                            "trust_level": spec.trust_level.name,
                            "minimum_trust_level": run.profile.minimum_trust_level.name,
                            "data_age": producer.data_age,
                            "max_data_age": spec.max_data_age,
                            "weak_trust": weak_trust,
                            "weak_age": weak_age,
                        },
                    )
                )

    items.sort(key=lambda item: (item[0], item[1], canonical_value(item[2])))
    signals = [
        signal_for(RULE_ID_WEAK_SOURCE, run.visibility, item[1], item[2])
        for item in items
    ]
    return report_with_unresolved(
        RULE_ID_WEAK_SOURCE,
        thresholds,
        run.visibility,
        signals,
        unresolved,
        details={"stop_reason": run.stop_reason.value},
    )


def _writes_between(
    index: OrderIndex,
    writes: list[tuple[RunStep, bool]],
    first: RunStep,
    second: RunStep,
) -> bool | None:
    possible = False
    for step, successful in writes:
        after_first = index.relation(first.event_id, step.event_id)
        if after_first in (StepOrder.AFTER, StepOrder.SAME):
            continue
        before_second = index.relation(step.event_id, second.event_id)
        if before_second in (StepOrder.AFTER, StepOrder.SAME):
            continue
        if successful and after_first == before_second == StepOrder.BEFORE:
            return True
        possible = True
    return None if possible else False


def _possible_writes(run: RunInput, index: OrderIndex) -> list[tuple[RunStep, bool]]:
    open_calls = Counter()
    for step in index.order:
        if step.tool_name is not None:
            open_calls[step.tool_name] += 1 if step.step_type in CALL_ONLY_TYPES else -1

    writes = []
    for step in index.order:
        if step.tool_name is None or is_reported_failure(step):
            continue
        effect = tool_effect(run, step.tool_name)
        if effect == ToolEffect.READ:
            continue
        if not is_completed_tool_step(step) and open_calls[step.tool_name] <= 0:
            continue
        successful = (
            effect == ToolEffect.WRITE
            and is_completed_tool_step(step)
            and step.success_reported
            and step.success is True
        )
        writes.append((step, successful))
    return writes


def _same_result_for_different_arguments(
    run: RunInput, index: OrderIndex
) -> tuple[list, list[dict[str, object]]]:
    writes = _possible_writes(run, index)
    digests: dict[str, dict[str, str]] = {}
    calls: dict[str, list[RunStep]] = defaultdict(list)
    for step in index.order:
        if (
            not is_completed_tool_step(step)
            or step.tool_name in run.profile.poll_tools
            or tool_effect(run, step.tool_name) == ToolEffect.WRITE
            or is_reported_failure(step)
            or (step.result_reported and not is_informative_result(step.result))
        ):
            continue
        digests[step.event_id] = outcome_digests(step)
        calls[step.tool_name].append(step)

    signals = []
    unresolved: list[dict[str, object]] = []
    for tool_name in sorted(calls):
        declared = tool_effect(run, tool_name) is not None
        for position, second in enumerate(calls[tool_name]):
            second_digests = digests[second.event_id]
            excused: list[RunStep] = []
            open_item: dict[str, object] | None = None
            for first in reversed(calls[tool_name][:position]):
                first_digests = digests[first.event_id]
                arguments_known = first.arguments_reported and second.arguments_reported
                if (
                    arguments_known
                    and first_digests["arguments_sha256"]
                    == second_digests["arguments_sha256"]
                ):
                    continue
                if (
                    first.result_reported
                    and second.result_reported
                    and first_digests["result_sha256"] != second_digests["result_sha256"]
                ):
                    continue
                if any(
                    index.relation(first.event_id, step.event_id) == StepOrder.BEFORE
                    for step in excused
                ):
                    continue
                ordered = (
                    index.relation(first.event_id, second.event_id) == StepOrder.BEFORE
                )
                write_between = (
                    _writes_between(index, writes, first, second) if ordered else False
                )
                if write_between:
                    excused.append(first)
                    continue
                reason = None
                if not declared:
                    reason = UNDECLARED_EFFECT
                elif any(
                    outcome_unreported(step) or step.success is not True
                    for step in (first, second)
                ):
                    reason = "unreported result or success"
                elif not arguments_known:
                    reason = "arguments not reported"
                elif not ordered:
                    reason = "unordered pair"
                elif write_between is None:
                    reason = "write in between not known"
                if reason is None:
                    signals.append(
                        signal_for(
                            RULE_ID_REDUNDANT,
                            run.visibility,
                            (first.event_id, second.event_id),
                            {
                                "check": "same_result_for_different_arguments",
                                "tool_name": tool_name,
                                "result_sha256": second_digests["result_sha256"],
                                "arguments_sha256": [
                                    first_digests["arguments_sha256"],
                                    second_digests["arguments_sha256"],
                                ],
                            },
                        )
                    )
                    open_item = None
                    break
                if open_item is None:
                    open_item = {
                        "event_id": second.event_id,
                        "anchor_event_id": first.event_id,
                        "tool_name": tool_name,
                        "reason": reason,
                    }
            if open_item is not None:
                unresolved.append(open_item)
    return signals, unresolved


def rule_redundant_tools(
    run: RunInput, config: RuleConfig, order: OrderIndex | None = None
) -> RuleReport:
    thresholds = base_thresholds(RULE_ID_REDUNDANT, config)
    gate = _gate(
        run,
        Visibility.V3,
        capability_status(run.profile.capabilities, "tools"),
    )
    if gate is not None:
        return make_report(RULE_ID_REDUNDANT, gate, thresholds, run.visibility)

    index = order or OrderIndex.from_steps(run.steps)
    steps = index.order
    signals, unresolved = _same_result_for_different_arguments(run, index)
    if not signals and not any(step.parent is not None for step in steps):
        return make_report(
            RULE_ID_REDUNDANT,
            ReportStatus.NOT_OBSERVABLE,
            thresholds,
            run.visibility,
            details={"reason": "no parent links", "unresolved": unresolved},
        )

    completed = [step for step in steps if is_completed_tool_step(step)]
    if not completed:
        return make_report(
            RULE_ID_REDUNDANT,
            ReportStatus.NO_DATA,
            thresholds,
            run.visibility,
            details={"reason": "no completed tool steps"},
        )
    if not signals and not any(step.parent is not None for step in completed):
        return make_report(
            RULE_ID_REDUNDANT,
            ReportStatus.NOT_OBSERVABLE,
            thresholds,
            run.visibility,
            details={
                "reason": "no parent links on tool steps",
                "unresolved": unresolved,
            },
        )

    tools = tool_by_name(run)
    groups: dict[tuple[str, str], list] = defaultdict(list)
    for step in completed:
        if step.parent is None:
            continue
        if step.tool_name not in tools:
            unresolved.append(
                {
                    "event_id": step.event_id,
                    "tool_name": step.tool_name,
                    "reason": "undeclared tool",
                }
            )
            continue
        group_key = (step.parent, tools[step.tool_name or ""].purpose_group)
        groups[group_key].append(step)

    for group_key in sorted(groups):
        first_success = None
        for step in groups[group_key]:
            if first_success is None:
                if outcome_unreported(step):
                    unresolved.append(
                        {
                            "event_id": step.event_id,
                            "parent": group_key[0],
                            "reason": "unreported result or success",
                        }
                    )
                elif step.success_reported and step.success is True:
                    first_success = step
                continue
            if step.tool_name == first_success.tool_name:
                continue
            relation = index.relation(first_success.event_id, step.event_id)
            if relation == StepOrder.UNORDERED:
                unresolved.append(
                    {
                        "event_id": step.event_id,
                        "anchor_event_id": first_success.event_id,
                        "reason": "unordered pair",
                    }
                )
                continue
            if relation != StepOrder.BEFORE:
                continue
            signals.append(
                signal_for(
                    RULE_ID_REDUNDANT,
                    run.visibility,
                    (first_success.event_id, step.event_id),
                    {
                        "parent": group_key[0],
                        "purpose_group": group_key[1],
                        "first_tool": first_success.tool_name,
                        "redundant_tool": step.tool_name,
                    },
                )
            )

    return report_with_unresolved(
        RULE_ID_REDUNDANT,
        thresholds,
        run.visibility,
        signals,
        unresolved,
        details={"stop_reason": run.stop_reason.value},
    )


def rule_hesitation(
    run: RunInput, config: RuleConfig, order: OrderIndex | None = None
) -> RuleReport:
    declared = set(run.profile.reported_hesitation_kinds)
    thresholds = {
        **base_thresholds(RULE_ID_HESITATION, config),
        "declared_kinds": [kind.value for kind in run.profile.reported_hesitation_kinds],
    }
    cap_gate = hesitation_capability_status(run.profile.capabilities)
    gate = _gate(run, Visibility.V2, cap_gate)
    if gate is not None:
        return make_report(RULE_ID_HESITATION, gate, thresholds, run.visibility)

    index = order or OrderIndex.from_steps(run.steps)
    steps = index.order
    if not steps:
        return make_report(
            RULE_ID_HESITATION,
            ReportStatus.NO_DATA,
            thresholds,
            run.visibility,
            details={"reason": "no steps"},
        )

    counts = {kind.value: 0 for kind in HesitationKind}
    event_ids: dict[str, list[str]] = defaultdict(list)
    for step in steps:
        kind = step_hesitation_kind(step)
        if kind is not None:
            counts[kind.value] += 1
            event_ids[kind.value].append(step.event_id)

    observed = [kind for kind in HesitationKind if counts[kind.value] > 0]
    undeclared_kinds = [
        kind.value for kind in observed if kind not in declared
    ]
    profile_mismatch = bool(undeclared_kinds)
    unseen_kinds = [
        kind.value
        for kind in HesitationKind
        if kind not in declared and counts[kind.value] == 0
    ]
    declared_unobserved_kinds = [
        kind.value
        for kind in HesitationKind
        if kind in declared and counts[kind.value] == 0
    ]
    if not declared and not observed:
        return make_report(
            RULE_ID_HESITATION,
            ReportStatus.NOT_OBSERVABLE,
            thresholds,
            run.visibility,
            details={
                "reason": "no declared hesitation kinds and no observed hesitation events",
                "undeclared_kinds": [],
                "unseen_kinds": unseen_kinds,
                "declared_unobserved_kinds": [],
                "profile_mismatch": False,
            },
        )

    signals = [
        signal_for(
            RULE_ID_HESITATION,
            run.visibility,
            event_ids[kind.value],
            {
                "kind": kind.value,
                "count": counts[kind.value],
                "profile_mismatch": kind.value in undeclared_kinds,
            },
        )
        for kind in observed
    ]
    return report_with_unresolved(
        RULE_ID_HESITATION,
        thresholds,
        run.visibility,
        signals,
        [],
        counts=counts,
        details={
            "is_fault": False,
            "stop_reason": run.stop_reason.value,
            "unseen_kinds": unseen_kinds,
            "undeclared_kinds": undeclared_kinds,
            "declared_unobserved_kinds": declared_unobserved_kinds,
            "profile_mismatch": profile_mismatch,
        },
    )


RULES: dict[str, RuleFn] = {
    RULE_ID_LOOP: rule_loop,
    RULE_ID_CONTINUED: rule_continued_after_bad_result,
    RULE_ID_PREMATURE: rule_premature_answer,
    RULE_ID_WEAK_SOURCE: rule_used_weak_source,
    RULE_ID_REDUNDANT: rule_redundant_tools,
    RULE_ID_HESITATION: rule_hesitation,
}
