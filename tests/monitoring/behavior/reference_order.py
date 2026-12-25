import heapq
from collections import defaultdict
from typing import Sequence

from ai_eval_platform.monitoring.behavior.canonical import (
    _UNBOUNDED_SEQUENCE,
    dedup_steps,
)
from ai_eval_platform.monitoring.behavior.models import RunStep, StepOrder


def _reachable(
    edges: dict[str, set[str]], start: str, target: str
) -> bool:
    stack = [start]
    visited: set[str] = set()
    while stack:
        current = stack.pop()
        if current == target:
            return True
        if current in visited:
            continue
        visited.add(current)
        stack.extend(edges.get(current, ()))
    return False


def _order_graph(
    steps: Sequence[RunStep],
) -> tuple[
    tuple[RunStep, ...], dict[str, RunStep], dict[str, set[str]]
]:
    ordered = dedup_steps(steps)
    by_id = {step.event_id: step for step in ordered}
    edges: dict[str, set[str]] = {
        step.event_id: set() for step in ordered
    }

    def add_edge(source: str, target: str) -> None:
        if source == target or target in edges[source]:
            return
        if _reachable(edges, target, source):
            return
        edges[source].add(target)

    by_producer: dict[str, list[RunStep]] = defaultdict(list)
    for step in ordered:
        by_producer[step.producer].append(step)

    for group in by_producer.values():
        sequenced = sorted(
            group,
            key=lambda step: (
                step.sequence
                if step.sequence is not None
                else _UNBOUNDED_SEQUENCE,
                step.event_id,
            ),
        )
        last: RunStep | None = None
        for step in sequenced:
            if step.sequence is None:
                continue
            if last is not None and last.sequence < step.sequence:
                add_edge(last.event_id, step.event_id)
            last = step

    for step in ordered:
        if (
            step.parent is not None
            and step.parent in by_id
            and step.parent != step.event_id
        ):
            add_edge(step.parent, step.event_id)

    return ordered, by_id, edges


def order_steps(steps: Sequence[RunStep]) -> tuple[RunStep, ...]:
    ordered, by_id, edges = _order_graph(steps)
    rank = {step.event_id: index for index, step in enumerate(ordered)}
    indegree = {step.event_id: 0 for step in ordered}
    for targets in edges.values():
        for target in targets:
            indegree[target] += 1

    ready = [
        (rank[event_id], event_id)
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
                heapq.heappush(ready, (rank[child], child))

    for step in ordered:
        if step.event_id not in emitted:
            result.append(step)

    return tuple(result)


def step_relation(
    left: RunStep, right: RunStep, steps: Sequence[RunStep]
) -> StepOrder:
    if left.event_id == right.event_id:
        return StepOrder.SAME
    _, _, edges = _order_graph(steps)
    if _reachable(edges, left.event_id, right.event_id):
        return StepOrder.BEFORE
    if _reachable(edges, right.event_id, left.event_id):
        return StepOrder.AFTER
    return StepOrder.UNORDERED


__all__ = ["_order_graph", "order_steps", "step_relation"]
