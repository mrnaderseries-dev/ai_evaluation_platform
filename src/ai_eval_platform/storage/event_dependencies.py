from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, order=True)
class DependencyLink:
    event_id: str
    source_event_id: str


@dataclass(frozen=True)
class EventDependencies:
    links: tuple[DependencyLink, ...] = ()
    not_found: tuple[DependencyLink, ...] = ()
    cycles: tuple[tuple[str, ...], ...] = ()
    not_reported: tuple[str, ...] = ()
    used_nothing: tuple[str, ...] = ()


def event_dependencies(events: Iterable[Any]) -> EventDependencies:
    sources: dict[str, set[str] | None] = {}
    runs: set[str] = set()

    for event in events:
        event_id = str(event.event_id)
        reported = getattr(event, "derived_from", None)
        run_id = getattr(event, "run_id", None)

        if run_id is not None:
            runs.add(str(run_id))
        if reported is None:
            sources.setdefault(event_id, None)
        else:
            sources[event_id] = (sources.get(event_id) or set()) | {
                str(source) for source in reported
            }

    if len(runs) > 1:
        raise ValueError("event dependencies are read for the events of one run")

    links: list[DependencyLink] = []
    not_found: list[DependencyLink] = []

    for event_id in sorted(sources):
        for source in sorted(sources[event_id] or ()):
            link = DependencyLink(event_id, source)
            (links if source in sources else not_found).append(link)

    return EventDependencies(
        links=tuple(links),
        not_found=tuple(not_found),
        cycles=_cycles(sources, links),
        not_reported=tuple(sorted(key for key, value in sources.items() if value is None)),
        used_nothing=tuple(
            sorted(key for key, value in sources.items() if value is not None and not value)
        ),
    )


def _cycles(
    nodes: Iterable[str], links: Iterable[DependencyLink]
) -> tuple[tuple[str, ...], ...]:
    forward: dict[str, list[str]] = {node: [] for node in nodes}
    backward: dict[str, list[str]] = {node: [] for node in forward}
    loops: set[str] = set()

    for link in links:
        forward[link.event_id].append(link.source_event_id)
        backward[link.source_event_id].append(link.event_id)

        if link.event_id == link.source_event_id:
            loops.add(link.event_id)

    finished = _finish_order(forward)
    assigned: set[str] = set()
    cycles: list[tuple[str, ...]] = []

    for start in reversed(finished):
        if start in assigned:
            continue

        assigned.add(start)
        group = [start]
        pending = [start]

        while pending:
            for neighbour in backward[pending.pop()]:
                if neighbour not in assigned:
                    assigned.add(neighbour)
                    group.append(neighbour)
                    pending.append(neighbour)

        if len(group) > 1 or start in loops:
            cycles.append(tuple(sorted(group)))

    return tuple(sorted(cycles))


def _finish_order(forward: dict[str, list[str]]) -> list[str]:
    seen: set[str] = set()
    finished: list[str] = []

    for root in sorted(forward):
        if root in seen:
            continue

        seen.add(root)
        stack = [(root, iter(forward[root]))]

        while stack:
            node, neighbours = stack[-1]
            following = next((item for item in neighbours if item not in seen), None)

            if following is None:
                finished.append(node)
                stack.pop()
            else:
                seen.add(following)
                stack.append((following, iter(forward[following])))

    return finished


__all__ = ["DependencyLink", "EventDependencies", "event_dependencies"]
