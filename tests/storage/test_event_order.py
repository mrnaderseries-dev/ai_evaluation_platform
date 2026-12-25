"""The contract order of events: section 3 of the event contract."""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass

from ai_eval_platform.storage.event_order import LEGACY_PRODUCER, order_events, producer_of


@dataclass(frozen=True)
class E:
    event_id: str
    producer_id: str | None
    sequence_number: int
    parent_event_id: str | None = None


def _ids(order) -> list[str]:
    return [event.event_id for event in order.events]


def test_inside_one_producer_the_number_decides():
    order = order_events([E("c", "p", 3), E("a", "p", 1), E("b", "p", 2)])

    assert _ids(order) == ["a", "b", "c"]
    assert order.is_total is True
    assert order.unordered_event_ids == ()


def test_across_producers_the_parent_decides():
    events = [
        E("a1", "agent", 1),
        E("w1", "worker", 1),
        E("a2", "agent", 2, "w1"),
        E("a3", "agent", 3),
        E("w2", "worker", 2, "a3"),
    ]

    order = order_events(events)

    assert _ids(order) == ["a1", "w1", "a2", "a3", "w2"]
    assert order.unordered_event_ids == ("w1",)


def test_a_worker_run_linked_by_parents_is_totally_ordered():
    events = [
        E("w1", "worker", 1),
        E("a1", "agent:x", 1, "w1"),
        E("a2", "agent:x", 2),
        E("w2", "worker", 2, "a2"),
        E("w3", "worker", 3),
    ]

    order = order_events(events)

    assert _ids(order) == ["w1", "a1", "a2", "w2", "w3"]
    assert order.is_total is True


def test_without_a_parent_two_producers_are_explicitly_unordered():
    order = order_events([E("a1", "agent", 1), E("w1", "worker", 1)])

    assert set(_ids(order)) == {"a1", "w1"}
    assert order.is_total is False
    assert len(order.unordered_event_ids) == 1


def test_time_is_never_used_to_order():
    order = order_events([E("w1", "worker", 1), E("a1", "agent", 1)])
    reversed_input = order_events([E("a1", "agent", 1), E("w1", "worker", 1)])

    assert _ids(order) == _ids(reversed_input)


def test_arrival_order_does_not_change_the_result():
    events = [
        E("a1", "agent", 1),
        E("w1", "worker", 1),
        E("a2", "agent", 2, "w1"),
        E("a3", "agent", 3),
        E("w2", "worker", 2, "a3"),
        E("x1", "other", 1),
        E("l1", None, 1),
    ]
    expected = order_events(events)

    for permutation in itertools.islice(itertools.permutations(events), 0, 5040, 37):
        shuffled = order_events(list(permutation))
        assert _ids(shuffled) == _ids(expected)
        assert shuffled.unordered_event_ids == expected.unordered_event_ids


def test_a_repeated_number_inside_one_producer_is_ordered_by_event_id():
    events = [E("b", "p", 1), E("a", "p", 1), E("c", "p", 2)]

    for _ in range(10):
        random.shuffle(events)
        assert _ids(order_events(events)) == ["a", "b", "c"]


def test_a_parent_against_the_numbers_does_not_lose_an_event():
    events = [E("a1", "agent", 1, "a2"), E("a2", "agent", 2)]

    order = order_events(events)

    assert sorted(_ids(order)) == ["a1", "a2"]
    assert order.is_total is False


def test_a_parent_outside_the_set_is_ignored():
    order = order_events([E("a1", "agent", 1, "elsewhere"), E("a2", "agent", 2)])

    assert _ids(order) == ["a1", "a2"]
    assert order.is_total is True


def test_a_missing_producer_is_the_legacy_producer():
    assert producer_of(E("l1", None, 1)) == LEGACY_PRODUCER
    assert producer_of(E("a1", "agent", 1)) == "agent"
