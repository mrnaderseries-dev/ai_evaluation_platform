from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Generic, TypeVar

from ai_eval_platform.schemas.events.common import LEGACY_PRODUCER

T = TypeVar("T")


@dataclass(frozen=True)
class EventOrder(Generic[T]):
    events: tuple[T, ...]
    unordered_event_ids: tuple[str, ...]

    @property
    def is_total(self) -> bool:
        return not self.unordered_event_ids


def producer_of(event: Any) -> str:
    producer = getattr(event, "producer_id", None)
    return producer if producer else LEGACY_PRODUCER


def _event_id(event: Any) -> str | None:
    value = getattr(event, "event_id", None)
    return None if value is None else str(value)


def _sequence(event: Any) -> int | None:
    value = getattr(event, "sequence_number", None)
    return None if value is None else int(value)


def _parent(event: Any) -> str | None:
    return getattr(event, "parent_event_id", None)


def _time(event: Any) -> datetime | None:
    return getattr(event, "occurred_at", None)


def _time_key(value: datetime | None) -> tuple[bool, float]:
    if not isinstance(value, datetime):
        return True, 0.0
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=timezone.utc)
    return False, value.timestamp()


def order_events(
    events: Iterable[T],
    *,
    event_id: Callable[[T], str | None] = _event_id,
    producer: Callable[[T], str] = producer_of,
    sequence: Callable[[T], int | None] = _sequence,
    parent: Callable[[T], str | None] = _parent,
    time: Callable[[T], datetime | None] = _time,
) -> EventOrder[T]:
    items = list(events)
    ids = [event_id(item) for item in items]
    producers = [producer(item) for item in items]
    raw_numbers = [sequence(item) for item in items]
    numbers = [0 if value is None else value for value in raw_numbers]
    unnumbered = [value is None for value in raw_numbers]
    times = [_time_key(time(item)) for item in items]
    labels = [
        identifier if identifier is not None else f"#{index}"
        for index, identifier in enumerate(ids)
    ]

    def key(index: int) -> tuple[str, bool, int, tuple[bool, float], str, int]:
        return (
            producers[index],
            unnumbered[index],
            numbers[index],
            times[index],
            ids[index] or "",
            index,
        )

    index_of: dict[str, int] = {}
    for index, identifier in enumerate(ids):
        if identifier is not None:
            index_of.setdefault(identifier, index)

    successors: dict[int, set[int]] = defaultdict(set)
    chains: dict[str, list[int]] = defaultdict(list)
    for index, name in enumerate(producers):
        chains[name].append(index)

    for chain in chains.values():
        chain.sort(key=key)
        for before, after in zip(chain, chain[1:]):
            successors[before].add(after)

    for index, item in enumerate(items):
        parent_id = parent(item)
        if parent_id is None or parent_id == ids[index]:
            continue
        parent_index = index_of.get(parent_id)
        if parent_index is not None and parent_index != index:
            successors[parent_index].add(index)

    indegree = [0] * len(items)
    for targets in successors.values():
        for target in targets:
            indegree[target] += 1

    ready = [key(index) for index, degree in enumerate(indegree) if degree == 0]
    heapq.heapify(ready)
    placed: list[int] = []

    while ready:
        index = heapq.heappop(ready)[-1]
        placed.append(index)
        for target in successors.get(index, ()):
            indegree[target] -= 1
            if indegree[target] == 0:
                heapq.heappush(ready, key(target))

    in_cycle = sorted(
        (index for index, degree in enumerate(indegree) if degree > 0), key=key
    )
    unordered = {labels[index] for index in in_cycle}

    for before, after in zip(placed, placed[1:]):
        same_number = (
            producers[before] == producers[after]
            and raw_numbers[before] == raw_numbers[after]
        )
        if after not in successors.get(before, ()) or same_number:
            unordered.add(labels[after])

    return EventOrder(
        events=tuple(items[index] for index in placed + in_cycle),
        unordered_event_ids=tuple(sorted(unordered)),
    )


__all__ = ["EventOrder", "LEGACY_PRODUCER", "order_events", "producer_of"]
