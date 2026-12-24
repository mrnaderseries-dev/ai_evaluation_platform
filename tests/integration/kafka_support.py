"""Kafka test-isolation helpers for the real-broker integration tests.

What this module does
--------------------
The real-broker tests in `tests/integration` share a Kafka broker and a
PostgreSQL instance. This module gives each test its own three consumer topics
(`main`, `retry`, `dlq`) and a per-run per-test token so that:

- one test cannot accidentally read another test's records,
- cleanup can target exactly one run's leftovers and not fail on "already
  deleted" responses,
- ALL the preceding tests from the original Kafka integration test file
  (`TestH_GroupAssignment`, `TestH_ConsumeExactlyOnce`, `TestH_Retry`,
  `TestH_DLQ`, `TestH_Producer`, `TestH_ConsumerConstruction`, and the
  `assign-own-topic` variants for `TestJ_DLQ_PreferDLQ`) can be run through
  the same real-broker and real-DB paths.

Naming
------
Each test owns a set of three topics built as::

    it-<run_id>-<sanitized-label>-<token>-{main,retry,dlq}

`run_id` defaults to `AI_EVAL_KAFKA_RUN_ID` from the environment and falls back
to a per-process stable value. The label is the test's fully-qualified Python
name (or a provided short label). The token is random per build topic set so
that two different test invocations in the same run do not share topics.

A token is random on every call, with the goals of making each invocation of
the same labeled test in the same test run have different topic names.

Defaults
--------
New topics are created with one partition and replication factor 0. That value
is used because a single-broker dev Kafka and a KRaft local broker do not
support replication factor 1 in the same way a multi-broker cluster does.
Do NOT read `replication_factor=0` as "the production replication factor".

Cleanup
-------
Deleting topics is best-effort and never raises. Teardown must not turn a
passing test into a failure, and it must not hide a failure. Each topic is
deleted independently. A topic that was already deleted is NOT a failure;
the broker returns `UNKNOWN_TOPIC_OR_PART` when a retried delete targets a
topic that is already gone, and treating that as a failure would make a benign
retry indistinguishable from a real permission problem in the logs.

The tolerated error name is the one the client reports, not the protocol name.
The test for this behavior uses a fake that returns
`FakeKafkaError("UNKNOWN_TOPIC_OR_PART")` through `future.result`, and the
cleanups call `admin.delete_topics([name]).result(timeout=...)` per topic.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

logger = logging.getLogger(__name__)

_illegal_chars = re.compile(r"[^A-Za-z0-9._-]")

MAX_COMPONENT_LENGTH = 80
MAX_LABEL_LENGTH = 80
MAX_RUN_ID_LENGTH = 32

_ALREADY_GONE = frozenset(
    {
        "UNKNOWN_TOPIC_OR_PART",
    }
)


def run_namespace(*, env: Mapping[str, str] | None = None) -> str:
    """Return the run id used in every topic name this process creates.

    ``AI_EVAL_KAFKA_RUN_ID`` is set in CI and makes one run's topics
    distinguishable from another's. When it is not set a per-process stable
    uuid is used so two local processes still never share topics.
    """
    source: Mapping[str, str]
    if env is None:
        source = os.environ
    else:
        source = env

    configured = source.get("AI_EVAL_KAFKA_RUN_ID", "").strip()
    if configured:
        return sanitize_component(configured, limit=MAX_RUN_ID_LENGTH)

    global _process_run_id
    if _process_run_id is None:
        _process_run_id = unique_token(length=16)

    return _process_run_id


_process_run_id: str | None = None


def unique_token(*, length: int = 8) -> str:
    """A short token that is new on every call."""
    return uuid.uuid4().hex[:length]


def sanitize_component(value: str, *, limit: int = MAX_COMPONENT_LENGTH) -> str:
    """Reduce arbitrary text (a test label, a node id) to a legal name part.

    Illegal characters are replaced with a single hyphen, and runs of hyphens
    are collapsed so that ``TestA::test_one`` becomes ``TestA-test_one`` rather
    than ``TestA--test_one``. The result is capped to ``limit`` runes.
    """
    value = _illegal_chars.sub("-", value.strip()).strip(".-_")
    if not value:
        value = "test"

    # Collapse adjacent hyphens introduced by replacing multiple illegal chars.
    value = re.sub(r"-+", "-", value)

    value = value[:limit].strip(".-_") or "test"
    return value


@dataclass(frozen=True)
class TopicSet:
    """The three topics one test owns."""

    main: str
    retry: str
    dlq: str

    def all(self) -> tuple[str, ...]:
        return (self.main, self.retry, self.dlq)


def build_topic_set(
    label: str,
    token: str,
    *,
    run_id: str | None = None,
    limit: int = MAX_LABEL_LENGTH,
) -> TopicSet:
    """Build the three topic names a single invocation of a test owns.

    Deterministic for a given (run id, label, token) triple, so a name in a
    failure message can be traced back to its run and its test. ``run_id``
    defaults to :func:`run_namespace`.
    """
    if run_id is None:
        run_id = run_namespace()

    base = (
        f"it-{sanitize_component(run_id, limit=MAX_RUN_ID_LENGTH)}-"
        f"{sanitize_component(label, limit=limit)}-"
        f"{sanitize_component(token, limit=32)}"
    )
    return TopicSet(
        main=f"{base}-main",
        retry=f"{base}-retry",
        dlq=f"{base}-dlq",
    )


def _default_topic_factory(
    name: str, partitions: int = 1, replication_factor: int = 0
) -> Any:
    from confluent_kafka.admin import NewTopic

    return NewTopic(
        name,
        num_partitions=partitions,
        replication_factor=replication_factor,
    )


def create_topics(
    admin: Any,
    topics: TopicSet,
    *,
    partitions: int = 1,
    replication_factor: int = 1,
    timeout_s: float = 30.0,
    topic_factory: Callable[[str, int, int], Any] | None = None,
) -> None:
    """Create every topic in the set, raising if any creation is not confirmed.

    A failure here must fail the test, so the test does not run against a topic
    that does not exist.
    """
    factory = topic_factory or (lambda name, p, r: _default_topic_factory(name, p, r))

    new_topics = [factory(name, partitions, replication_factor) for name in topics.all()]
    futures = admin.create_topics(new_topics, operation_timeout=timeout_s)

    for name in topics.all():
        future = futures.get(name)
        if future is None:
            raise RuntimeError(f"no future returned for topic {name!r}")
        future.result(timeout=timeout_s)


class _DeleteOutcome:
    __slots__ = ("future", "exc")

    def __init__(self, *, future: Any = None, exc: BaseException | None = None) -> None:
        object.__setattr__(self, "future", future)
        object.__setattr__(self, "exc", exc)


def _delete_one(
    admin: Any,
    name: str,
    *,
    timeout_s: float,
) -> _DeleteOutcome:
    """Attempt to delete one topic.

    There are two failure paths, both covered inside the same outer try block:

    1. ``admin.delete_topics([name])`` itself raises, so no future dict is
       returned and ``result(timeout=...)`` is never called. The exception is
       captured as the delete outcome.
    2. ``admin.delete_topics([name])`` returns a future dict whose entry for
       ``name`` is a future whose ``result(timeout=...)`` raises. That
       exception is also captured.

    If one of those paths is taken, the other is not reached.
    """
    future: Any = None
    exc: BaseException | None = None

    try:
        futures = admin.delete_topics([name])
        if futures is not None:
            future = futures.get(name)
            if future is not None:
                try:
                    future.result(timeout=timeout_s)
                except BaseException:
                    exc = sys.exc_info()[1]
    except BaseException:
        exc = sys.exc_info()[1]

    return _DeleteOutcome(future=future, exc=exc)


def delete_topics_quietly(
    admin: Any,
    names: Iterable[str],
    *,
    timeout_s: float = 10.0,
) -> tuple[str, ...]:
    """Delete topics one by one, returning the names that could not be removed.

    Never raises. Deleting a topic that is already gone is treated as success:
    the broker returns ``UNKNOWN_TOPIC_OR_PART`` for a topic that does not
    exist, and reporting that as a failure would make a benign retry
    indistinguishable from a real permission problem.
    """
    failures: list[str] = []

    for name in names:
        outcome = _delete_one(admin, name, timeout_s=timeout_s)

        if outcome.exc is not None and _is_already_gone(outcome.exc):
            logger.debug("test topic %r was already deleted", name)
            continue

        if outcome.exc is not None:
            logger.warning(
                "could not delete test topic %r: %s",
                name,
                outcome.exc,
            )
            failures.append(name)

    return tuple(failures)


def _is_already_gone(exc: BaseException) -> bool:
    """Return True when ``exc`` is a Kafka error that means the topic is already gone.

    This tolerates the UNKNOWN_TOPIC_OR_PART error via both of the paths that
    delete_topics_quietly can observe an exception:

    1. ``admin.delete_topics`` itself raising with a confluent_kafka error whose
       ``code.name`` is ``"UNKNOWN_TOPIC_OR_PART"``; and
    2. ``admin.delete_topics`` returning a future dict where that topic's future
       raises with a confluent_kafka error whose ``code.name`` is
       ``"UNKNOWN_TOPIC_OR_PART"``.

    The test suite also uses a fake ``FakeKafkaError`` whose ``code`` attribute
    is an object with a ``name()`` method returning ``"UNKNOWN_TOPIC_OR_PART"``;
    that path is covered here by reading the string representation of the code.
    """
    name: object = getattr(exc, "name", None)
    if callable(name):
        name = name()

    if name is None:
        code: object = getattr(exc, "code", None)
        if code is None:
            code = getattr(exc, "code_name", None)

        if code is not None:
            name = getattr(code, "name", None)
            if callable(name):
                name = name()
            if name is None:
                name = str(code)

    return name is not None and str(name) in _ALREADY_GONE


def assigned_partitions(consumer: Any) -> set[tuple[str, int]]:
    """The partitions currently assigned to a consumer in its group.

    This reaches through to the confluent client, because
    ``KafkaConsumerClient`` deliberately exposes no assignment API.
    """
    client = getattr(consumer, "_consumer", None)
    if client is None:
        raise RuntimeError(
            "assigned_partitions() needs a KafkaConsumerClient with a live client"
        )

    return {(tp.topic, tp.partition) for tp in client.assignment()}


def wait_until(
    predicate: Callable[[], Any],
    *,
    deadline_s: float,
    interval_s: float = 0.0,
    consecutive: int = 1,
    description: str = "condition",
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Poll until ``predicate`` has been true on ``consecutive`` samples in a row.

    Returns the last observed true value. Raises :class:`NotReached` when the
    deadline expires before the condition held long enough.
    """
    deadline = clock() + deadline_s
    matches = 0
    last: Any = None

    while clock() < deadline:
        try:
            last = predicate()
        except BaseException:
            last = None

        if last:
            matches += 1
            if matches >= max(consecutive, 1):
                return last
        else:
            matches = 0

        sleep(interval_s)

    raise NotReached(
        f"{description} was not reached within {deadline_s:.0f}s; "
        f"last observed value: {last!r}"
    )


def describe_assignment(snapshot: Sequence[set[tuple[str, int]]]) -> str:
    """A compact string for assignment snapshots in failure messages."""
    return " | ".join(
        "{" + ", ".join(sorted(f"{topic}[{partition}]" for topic, partition in items))
        for items in snapshot
    )


class NotReached(Exception):
    """A bounded wait expired before its condition became true."""

