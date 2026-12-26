import hashlib
import heapq
import json
from collections import defaultdict
from typing import Any, Iterable, Sequence

from .models import (
    Acknowledgement,
    BehaviorSignal,
    Capabilities,
    Capability,
    Condition,
    ConditionKind,
    HesitationKind,
    ReportStatus,
    RULE_VERSION,
    RuleReport,
    RunInput,
    RunStep,
    StepOrder,
    StopReason,
    ToolEffect,
    Visibility,
)

CALL_ONLY_TYPES = frozenset({"tool_called", "tool_started", "tool_requested"})

HESITATION_STEP_TYPES = {
    "verification_attempted": HesitationKind.VERIFICATION,
    "verification": HesitationKind.VERIFICATION,
    "counter_evidence_requested": HesitationKind.COUNTER_EVIDENCE,
    "counter_evidence": HesitationKind.COUNTER_EVIDENCE,
    "answer_revised": HesitationKind.ANSWER_REVISION,
    "answer_revision": HesitationKind.ANSWER_REVISION,
    "abstention": HesitationKind.ABSTENTION,
}

CAPABILITY_FIELDS = (
    "tools",
    "retrieval",
    "planning",
    "memory",
    "multi_turn",
    "multi_agent",
)

VISIBILITY_ORDER = {
    Visibility.V0: 0,
    Visibility.V1: 1,
    Visibility.V2: 2,
    Visibility.V3: 3,
}

_UNBOUNDED_SEQUENCE = 10**12

TEXTS_WITHOUT_INFORMATION = frozenset(
    {
        "0",
        "complete",
        "completed",
        "done",
        "empty",
        "false",
        "n/a",
        "nil",
        "no",
        "no result",
        "no results",
        "none",
        "not found",
        "null",
        "ok",
        "okay",
        "succeeded",
        "success",
        "successful",
        "true",
        "yes",
    }
)


def _normalize(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _normalize(value[key]) for key in sorted(value, key=str)}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    return value


def canonical_value(value: Any) -> str:
    try:
        return json.dumps(
            _normalize(value),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            default=str,
        )
    except (TypeError, ValueError):
        return repr(value)


def canonical_digest(value: Any) -> str:
    return hashlib.sha256(canonical_value(value).encode("utf-8")).hexdigest()


def step_key(step: RunStep) -> tuple[Any, ...]:
    return (
        step.event_id,
        step.producer,
        step.sequence if step.sequence is not None else _UNBOUNDED_SEQUENCE,
        step.parent or "",
        step.step_type,
        step.tool_name or "",
        canonical_value(step.arguments),
        step.arguments_reported,
        step.result_reported,
        canonical_value(step.result),
        step.success_reported,
        step.success,
        step.error_code or "",
        tuple(step.source_ids),
        None if step.used_source_ids is None else tuple(step.used_source_ids),
        step.data_age,
        step.hesitation_kind.value if step.hesitation_kind is not None else None,
        step.acknowledgement.value if step.acknowledgement is not None else None,
    )


def dedup_steps(steps: Sequence[RunStep]) -> tuple[RunStep, ...]:
    unique: dict[str, RunStep] = {}
    for step in steps:
        previous = unique.get(step.event_id)
        if previous is None or step_key(step) < step_key(previous):
            unique[step.event_id] = step
    return tuple(sorted(unique.values(), key=step_key))


class OrderIndex:
    def __init__(
        self,
        steps: tuple[RunStep, ...],
        by_id: dict[str, RunStep],
        edges: dict[str, set[str]],
        order: tuple[RunStep, ...],
        rank: dict[str, int],
        min_pos: dict[str, list[int]],
        chain_of: dict[str, int],
        pos: dict[str, int],
        reverse_edges: dict[str, list[str]],
    ) -> None:
        self.steps = steps
        self.by_id = by_id
        self.edges = edges
        self.order = order
        self.rank = rank
        self.min_pos = min_pos
        self.chain_of = chain_of
        self.pos = pos
        self.reverse_edges = reverse_edges

    @classmethod
    def from_steps(cls, steps: Sequence[RunStep]) -> "OrderIndex":
        ordered = dedup_steps(steps)
        by_id = {step.event_id: step for step in ordered}
        canonical_rank = {
            step.event_id: index for index, step in enumerate(ordered)
        }
        by_producer: dict[str, list[RunStep]] = defaultdict(list)
        unsequenced: list[RunStep] = []
        for step in ordered:
            if step.sequence is None:
                unsequenced.append(step)
            else:
                by_producer[step.producer].append(step)
        chains: dict[int, list[RunStep]] = {}
        segment_number = 0
        for group in by_producer.values():
            sequenced = sorted(group, key=lambda step: (step.sequence, step.event_id))
            segment: list[RunStep] = []
            last: RunStep | None = None
            for step in sequenced:
                if last is not None and not (last.sequence < step.sequence):
                    chains[segment_number] = segment
                    segment_number += 1
                    segment = []
                segment.append(step)
                last = step
            if segment:
                chains[segment_number] = segment
                segment_number += 1
        for step in unsequenced:
            chains[segment_number] = [step]
            segment_number += 1

        chain_of: dict[str, int] = {}
        pos: dict[str, int] = {}
        chain_prev: dict[str, str] = {}
        has_chain_next: set[str] = set()
        edges: dict[str, set[str]] = {
            step.event_id: set() for step in ordered
        }

        for number, group in chains.items():
            for position, step in enumerate(group):
                chain_of[step.event_id] = number
                pos[step.event_id] = position
                if position > 0:
                    previous = group[position - 1].event_id
                    edges[previous].add(step.event_id)
                    chain_prev[step.event_id] = previous
                    has_chain_next.add(previous)

        chain_count = len(chains)
        min_pos: dict[str, list[int]] = {
            step.event_id: [_UNBOUNDED_SEQUENCE] * chain_count
            for step in ordered
        }
        for event_id in has_chain_next:
            min_pos[event_id][chain_of[event_id]] = pos[event_id] + 1

        parent_of: dict[str, str] = {}
        for step in ordered:
            parent = step.parent
            if (
                parent is None
                or parent not in by_id
                or parent == step.event_id
            ):
                continue
            source, target = parent, step.event_id
            if target in edges[source]:
                continue
            if pos[source] < min_pos[target][chain_of[source]]:
                edges[source].add(target)
                parent_of[target] = source
                delta = {chain_of[target]: pos[target]}
                for number, position in enumerate(min_pos[target]):
                    if (
                        position < _UNBOUNDED_SEQUENCE
                        and position < delta.get(number, _UNBOUNDED_SEQUENCE)
                    ):
                        delta[number] = position
                stack = [source]
                while stack:
                    current = stack.pop()
                    vector = min_pos[current]
                    changed = False
                    for number, position in delta.items():
                        if position < vector[number]:
                            vector[number] = position
                            changed = True
                    if not changed:
                        continue
                    previous = chain_prev.get(current)
                    if previous is not None:
                        stack.append(previous)
                    ancestor = parent_of.get(current)
                    if ancestor is not None:
                        stack.append(ancestor)

        order, rank = cls._topological_order(
            ordered, by_id, edges, canonical_rank
        )
        reverse_edges: dict[str, list[str]] = {
            step.event_id: [] for step in ordered
        }
        for source, targets in edges.items():
            for target in targets:
                reverse_edges[target].append(source)
        return cls(
            ordered,
            by_id,
            edges,
            order,
            rank,
            min_pos,
            chain_of,
            pos,
            reverse_edges,
        )

    @staticmethod
    def _topological_order(
        ordered: tuple[RunStep, ...],
        by_id: dict[str, RunStep],
        edges: dict[str, set[str]],
        canonical_rank: dict[str, int],
    ) -> tuple[tuple[RunStep, ...], dict[str, int]]:
        indegree = {step.event_id: 0 for step in ordered}
        for targets in edges.values():
            for target in targets:
                indegree[target] += 1
        ready = [
            (canonical_rank[event_id], event_id)
            for event_id, degree in indegree.items()
            if degree == 0
        ]
        heapq.heapify(ready)
        result: list[RunStep] = []
        emitted: set[str] = set()
        while ready:
            _, event_id = heapq.heappop(ready)
            emitted.add(event_id)
            result.append(by_id[event_id])
            for child in sorted(edges.get(event_id, ())):
                indegree[child] -= 1
                if indegree[child] == 0:
                    heapq.heappush(ready, (canonical_rank[child], child))
        for step in ordered:
            if step.event_id not in emitted:
                result.append(step)
        rank = {step.event_id: index for index, step in enumerate(result)}
        return tuple(result), rank

    def relation(self, left_id: str, right_id: str) -> StepOrder:
        if left_id == right_id:
            return StepOrder.SAME
        if self.pos[right_id] >= self.min_pos[left_id][self.chain_of[right_id]]:
            return StepOrder.BEFORE
        if self.pos[left_id] >= self.min_pos[right_id][self.chain_of[left_id]]:
            return StepOrder.AFTER
        return StepOrder.UNORDERED

    def ancestors_of(self, target_id: str) -> set[str]:
        seen: set[str] = set()
        stack = list(self.reverse_edges.get(target_id, ()))
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(self.reverse_edges.get(current, ()))
        return seen

    def steps_relative_to_answer(
        self, run: RunInput
    ) -> tuple[tuple[RunStep, ...], list[dict[str, Any]]]:
        answer_event_id = run.final_answer.event_id
        if answer_event_id is None or answer_event_id not in self.by_id:
            return self.order, []
        ancestors = self.ancestors_of(answer_event_id)
        before: list[RunStep] = []
        unresolved: list[dict[str, Any]] = []
        for step in self.order:
            if step.event_id == answer_event_id:
                continue
            if step.event_id in ancestors:
                before.append(step)
            elif (
                self.relation(answer_event_id, step.event_id)
                != StepOrder.BEFORE
            ):
                unresolved.append(
                    {
                        "event_id": step.event_id,
                        "answer_event_id": answer_event_id,
                        "reason": "unordered relative to answer",
                    }
                )
        return tuple(before), sorted(unresolved, key=canonical_value)


def order_steps(steps: Sequence[RunStep]) -> tuple[RunStep, ...]:
    return OrderIndex.from_steps(steps).order


def step_relation(
    left: RunStep, right: RunStep, steps: Sequence[RunStep]
) -> StepOrder:
    return OrderIndex.from_steps(steps).relation(left.event_id, right.event_id)


def canonical_event_ids(ids: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(ids)))


def is_empty_result(value: Any) -> bool:
    return canonical_value(value) in {"null", '""', "[]", "{}"}


def is_informative_result(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, dict):
        return any(is_informative_result(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(is_informative_result(item) for item in value)
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("{", "["):
            try:
                return is_informative_result(json.loads(text))
            except ValueError:
                return True
        plain = text.rstrip(".!").rstrip().casefold()
        return bool(plain) and plain not in TEXTS_WITHOUT_INFORMATION
    return True


def is_completed_tool_step(step: RunStep) -> bool:
    return step.tool_name is not None and step.step_type not in CALL_ONLY_TYPES


def is_reported_failure(step: RunStep) -> bool:
    return (
        step.success_reported and step.success is False
    ) or step.error_code is not None


def outcome_unreported(step: RunStep) -> bool:
    return not is_reported_failure(step) and (
        not step.result_reported or not step.success_reported
    )


def is_bad_result(step: RunStep) -> bool:
    return is_reported_failure(step) or (
        step.result_reported and is_empty_result(step.result)
    )


def is_recovery(
    candidate: RunStep, bad: RunStep, purposes: dict[str, str]
) -> bool:
    if outcome_unreported(candidate) or is_bad_result(candidate):
        return False
    if not (
        candidate.success_reported
        and candidate.success is True
        and candidate.result_reported
    ):
        return False
    return _purpose_matches(candidate.tool_name, bad.tool_name, purposes)


def _purpose_matches(
    left: str | None, right: str | None, purposes: dict[str, str]
) -> bool:
    if left == right:
        return True
    left_group = purposes.get(left or "")
    right_group = purposes.get(right or "")
    return left_group is not None and left_group == right_group


def step_hesitation_kind(step: RunStep) -> HesitationKind | None:
    if step.hesitation_kind is not None:
        return step.hesitation_kind
    return HESITATION_STEP_TYPES.get(step.step_type)


def tool_by_name(run: RunInput) -> dict[str, Any]:
    return {spec.name: spec for spec in run.profile.tools}


def tool_effect(run: RunInput, tool_name: str | None) -> ToolEffect | None:
    return next(
        (spec.effect for spec in reversed(run.profile.tools) if spec.name == tool_name),
        None,
    )


def visibility_status(run: RunInput, minimum: Visibility) -> ReportStatus | None:
    if VISIBILITY_ORDER[run.visibility] < VISIBILITY_ORDER[minimum]:
        return ReportStatus.NOT_OBSERVABLE
    return None


def capability_status(
    capabilities: Capabilities, required: str
) -> ReportStatus | None:
    value = getattr(capabilities, required)
    if value == Capability.NO:
        return ReportStatus.NOT_APPLICABLE
    if value == Capability.UNKNOWN:
        return ReportStatus.NO_DATA
    return None


def hesitation_capability_status(capabilities: Capabilities) -> ReportStatus | None:
    values = tuple(getattr(capabilities, field) for field in CAPABILITY_FIELDS)
    if all(value == Capability.NO for value in values):
        return ReportStatus.NOT_APPLICABLE
    if not any(value == Capability.YES for value in values) and any(
        value == Capability.UNKNOWN for value in values
    ):
        return ReportStatus.NO_DATA
    return None


def agent_answered(run: RunInput) -> bool:
    return run.stop_reason != StopReason.AGENT_REFUSED and (
        run.final_answer.event_id is not None
        or run.stop_reason == StopReason.COMPLETED
    )


def condition_state(
    condition: Condition,
    run: RunInput,
    steps: Sequence[RunStep],
) -> bool | None:
    kind = condition.kind
    value = condition.value

    if kind == ConditionKind.UNKNOWN:
        return None
    if kind == ConditionKind.ALWAYS:
        return True
    if kind == ConditionKind.CITED_SOURCE_PRESENT:
        cited = run.final_answer.cited_source_ids
        return None if cited is None else bool(cited)
    if kind == ConditionKind.STOP_REASON:
        if value is None or value not in StopReason.__members__:
            return None
        return run.stop_reason.value == value
    if kind == ConditionKind.TOOL_CALLED:
        if value is None:
            return None
        return any(step.tool_name == value for step in steps)
    if kind == ConditionKind.TOOL_FAILED:
        relevant = [
            step
            for step in steps
            if value is None or step.tool_name == value
        ]
        if any(is_reported_failure(step) for step in relevant):
            return True
        if any(outcome_unreported(step) for step in relevant):
            return None
        return False
    if kind == ConditionKind.HESITATION_PRESENT:
        return any(step_hesitation_kind(step) is not None for step in steps)
    return None


def steps_before_answer(
    run: RunInput, steps: Sequence[RunStep]
) -> tuple[RunStep, ...]:
    return steps_relative_to_answer(run, steps)[0]


def steps_relative_to_answer(
    run: RunInput, steps: Sequence[RunStep]
) -> tuple[tuple[RunStep, ...], list[dict[str, Any]]]:
    return OrderIndex.from_steps(steps).steps_relative_to_answer(run)


def outcome_digests(step: RunStep) -> dict[str, str]:
    return {
        "arguments_sha256": canonical_digest(step.arguments),
        "result_sha256": canonical_digest(step.result),
    }


def make_report(
    rule_id: str,
    status: ReportStatus,
    thresholds: dict[str, Any],
    visibility: Visibility,
    *,
    signals: Sequence[BehaviorSignal] = (),
    counts: dict[str, int] | None = None,
    details: dict[str, Any] | None = None,
    rule_version: str = RULE_VERSION,
) -> RuleReport:
    normalized = tuple(
        signal.model_copy(
            update={
                "rule_id": rule_id,
                "rule_version": rule_version,
                "visibility": visibility,
            }
        )
        for signal in signals
    )
    return RuleReport(
        rule_id=rule_id,
        rule_version=rule_version,
        status=status,
        thresholds=dict(thresholds),
        signal_count=len(normalized),
        visibility=visibility,
        signals=normalized,
        counts=dict(counts or {}),
        details=dict(details or {}),
    )


def report_with_unresolved(
    rule_id: str,
    thresholds: dict[str, Any],
    visibility: Visibility,
    signals: Sequence[BehaviorSignal],
    unresolved: Sequence[dict[str, Any]],
    *,
    counts: dict[str, int] | None = None,
    details: dict[str, Any] | None = None,
    unresolved_reason: str = "unresolved items",
) -> RuleReport:
    ordered_unresolved = sorted(unresolved, key=canonical_value)
    merged = dict(details or {})
    merged["unresolved"] = ordered_unresolved
    if signals:
        status = ReportStatus.SIGNAL
    elif ordered_unresolved:
        status = ReportStatus.NO_DATA
        merged["reason"] = unresolved_reason
    else:
        status = ReportStatus.NO_FINDING
    return make_report(
        rule_id,
        status,
        thresholds,
        visibility,
        signals=signals,
        counts=counts,
        details=merged,
    )


def signal_for(
    rule_id: str,
    visibility: Visibility,
    source_event_ids: Iterable[str],
    details: dict[str, Any] | None = None,
) -> BehaviorSignal:
    return BehaviorSignal(
        rule_id=rule_id,
        rule_version=RULE_VERSION,
        visibility=visibility,
        source_event_ids=canonical_event_ids(source_event_ids),
        details=dict(details or {}),
    )


def status_for_signals(
    signals: Sequence[BehaviorSignal],
) -> ReportStatus:
    return ReportStatus.SIGNAL if signals else ReportStatus.NO_FINDING


def acknowledgement_from_steps(steps: Sequence[RunStep]) -> Acknowledgement:
    values = {
        step.acknowledgement
        for step in steps
        if step.acknowledgement is not None
        and step.acknowledgement != Acknowledgement.UNKNOWN
    }
    if Acknowledgement.ADMITTED in values:
        return Acknowledgement.ADMITTED
    if Acknowledgement.DENIED in values:
        return Acknowledgement.DENIED
    return Acknowledgement.UNKNOWN
