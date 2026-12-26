"""derived_from as links between the events of one run."""

from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from ai_eval_platform.storage.event_dependencies import DependencyLink, event_dependencies


def ev(event_id, *sources, reported=True, parent=None):
    return SimpleNamespace(
        event_id=event_id, derived_from=list(sources) if reported else None, parent_event_id=parent
    )


def test_links_missing_ids_and_both_kinds_of_silence_are_separate():
    result = event_dependencies([
        ev("answer", "tool", "elsewhere"), ev("tool"), ev("model", reported=False),
    ])
    assert result.links == (DependencyLink("answer", "tool"),)
    assert result.not_found == (DependencyLink("answer", "elsewhere"),)
    assert result.cycles == ()
    assert result.not_reported == ("model",)
    assert result.used_nothing == ("tool",)


def test_the_parent_is_not_a_dependency():
    result = event_dependencies([ev("a"), ev("b", parent="a")])
    assert result.links == ()


def test_cycles_are_found_and_only_their_members_are_named():
    result = event_dependencies([
        ev("a", "b"), ev("b", "c"), ev("c", "a"), ev("d", "a"), ev("e", "d"),
        ev("x", "y"), ev("y", "x"), ev("self", "self"),
    ])
    assert result.cycles == (("a", "b", "c"), ("self",), ("x", "y"))
    assert DependencyLink("d", "a") in result.links


def test_a_diamond_is_not_a_cycle():
    result = event_dependencies([ev("d", "b", "c"), ev("b", "a"), ev("c", "a"), ev("a")])
    assert result.cycles == ()
    assert len(result.links) == 4


def test_nothing_changes_with_delivery_order_or_repetition():
    source = random.Random(7)
    for _ in range(60):
        names = [f"e{n}" for n in range(12)]
        events = [
            ev(name, *source.sample(names + ["gone-1", "gone-2"], source.randint(0, 4)),
               reported=source.random() > 0.2)
            for name in names
        ]
        expected = event_dependencies(events)
        shuffled = events + source.sample(events, 4)
        source.shuffle(shuffled)
        for event in shuffled:
            if event.derived_from:
                event.derived_from = source.sample(event.derived_from, len(event.derived_from))
        assert event_dependencies(shuffled) == expected
        assert event_dependencies(iter(shuffled)) == expected


def test_a_long_chain_and_a_long_cycle_need_no_recursion():
    chain = [ev(f"e{n:05d}", f"e{n - 1:05d}") if n else ev("e00000") for n in range(5000)]
    assert event_dependencies(chain).cycles == ()
    chain[0].derived_from = ["e04999"]
    (cycle,) = event_dependencies(chain).cycles
    assert len(cycle) == 5000


def test_events_of_two_runs_are_refused():
    first, second = ev("a"), ev("b")
    first.run_id, second.run_id = "r1", "r2"
    with pytest.raises(ValueError):
        event_dependencies([first, second])


def test_no_events_have_no_dependencies():
    result = event_dependencies([])
    assert (result.links, result.not_found, result.cycles) == ((), (), ())
