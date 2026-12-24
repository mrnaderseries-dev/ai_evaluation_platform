"""Delete the Kafka topics one CI run created, and nothing else.

Why a separate step
-------------------
The per-test fixture deletes its own topics, but a killed runner, a job-level
timeout or a cancelled job skips fixture teardown. Topics are named
``it-<run>-<test>-<token>-{main,retry,dlq}`` (see
``tests/integration/kafka_support.py``), so one run's leftovers are identifiable
by prefix and removable without any chance of matching a shared infrastructure
topic or another run's topics.

The CI step uses ``if: always()`` so a red suite still cleans up. Every deletion
and every failure is printed with the exact topic name, and any failure exits
non-zero: a leaked resource is a real failure and must be visible. It cannot
hide a test failure, because the suite's own result was recorded by the previous
step.

A resolved ``DeleteTopics`` future only means the controller *accepted* the
request; the topic leaves broker metadata asynchronously. Reporting success on
that alone would claim a cleanup that may not have happened, so the deleted
names are confirmed absent in metadata before the step exits 0.

No age-based sweep of *other* runs' topics: a live concurrent run and an
abandoned one look identical without extra state, so deleting by age would risk
deleting a running job's topics. Namespaced leftovers never collide with
anything, so they cost storage, not correctness.
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import Any, Callable, Iterable, Sequence

from tools.ci.provision_kafka import error_name

#: A shorter prefix could match shared topics by accident.
MIN_PREFIX_LENGTH = 8

#: Deleting a topic that is already gone is a successful cleanup.
#:
#: These are librdkafka's names, not the Kafka protocol enum names: ``error_name``
#: reads ``KafkaError.name()``, and ``KafkaError(3).name()`` is
#: ``"UNKNOWN_TOPIC_OR_PART"`` (``"UNKNOWN_TOPIC_ID"``, 100, is what newer
#: brokers answer for a delete by id). The protocol constants
#: ``UNKNOWN_TOPIC_OR_PARTITION`` / ``TOPIC_NOT_FOUND`` never appear here, so an
#: earlier version of this set never matched and a retried cleanup exited 1.
_ALREADY_GONE = frozenset({"UNKNOWN_TOPIC_OR_PART", "UNKNOWN_TOPIC_ID"})


class PrefixError(ValueError):
    """The prefix is too broad to be safe."""


def validate_prefix(prefix: str) -> str:
    """Reject a prefix that could match topics this run did not create."""
    candidate = prefix.strip()

    if not candidate:
        raise PrefixError("a prefix is required; refusing to delete unnamed topics")

    if len(candidate) < MIN_PREFIX_LENGTH:
        raise PrefixError(
            f"prefix {candidate!r} is shorter than {MIN_PREFIX_LENGTH} characters; "
            "that is too broad to target one run's topics"
        )

    return candidate


def select_topics(names: Iterable[str], prefix: str) -> list[str]:
    """The topics belonging to ``prefix``, in a deterministic order."""
    return sorted(name for name in names if name.startswith(prefix))


def delete_topics(
    admin: Any,
    names: Sequence[str],
    *,
    timeout_s: float = 30.0,
) -> tuple[list[str], list[str]]:
    """Delete ``names``; return ``(deleted, failures)``.

    One topic is attempted at a time, so a single failure neither stops the
    others nor hides them. An already-deleted topic counts as success: cleanup
    must be safe to retry. Each wait is bounded by ``timeout_s``.
    """
    deleted: list[str] = []
    failures: list[str] = []

    for name in names:
        try:
            futures = admin.delete_topics([name])
            future = futures.get(name) if hasattr(futures, "get") else None

            if future is None:
                raise RuntimeError("delete_topics() returned no future for the topic")

            future.result(timeout=timeout_s)
            deleted.append(name)
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            if error_name(exc) in _ALREADY_GONE:
                deleted.append(name)
                continue

            failures.append(f"{name}: {exc}")

    return deleted, failures


def await_absent(
    admin: Any,
    names: Iterable[str],
    *,
    deadline_s: float,
    interval_s: float = 2.0,
    timeout_s: float = 30.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[set[str], str | None]:
    """The topics still present, polled until they vanish or time runs out.

    Returns ``(lingering, error)``. ``error`` is the last listing failure: a
    broker that cannot be listed at this point is reported separately from a
    topic that is demonstrably still there, because the two need different
    investigations.
    """
    wanted = tuple(names)
    deadline = clock() + deadline_s
    last_error: str | None = None

    while True:
        try:
            metadata = admin.list_topics(timeout=timeout_s)
            present = set(getattr(metadata, "topics", {}) or {})
            lingering = {name for name in wanted if name in present}
            last_error = None
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            lingering = set(wanted)
            last_error = str(exc)

        if not lingering:
            return set(), None

        if clock() >= deadline:
            return lingering, last_error

        sleep(interval_s)


def run(
    admin: Any,
    prefix: str,
    *,
    timeout_s: float = 30.0,
    verify_timeout_s: float = 60.0,
    interval_s: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Delete this run's topics, confirm they are gone, return the exit code."""
    try:
        prefix = validate_prefix(prefix)
    except PrefixError as exc:
        print(f"::error::{exc}")
        return 1

    try:
        metadata = admin.list_topics(timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001 - an unreadable broker is a failure
        # Not treated as "nothing to clean": a broker that cannot be listed may
        # still hold this run's topics, and a silent success here is exactly the
        # false confidence this step exists to prevent.
        print(f"::error::could not list topics for cleanup: {exc}")
        return 1

    candidates = select_topics(getattr(metadata, "topics", {}) or {}, prefix)

    if not candidates:
        print(f"no topics to delete for prefix {prefix!r}")
        return 0

    print(f"deleting {len(candidates)} topic(s) for prefix {prefix!r}")
    deleted, failures = delete_topics(admin, candidates, timeout_s=timeout_s)

    for name in deleted:
        print(f"deleted {name}")

    if failures:
        for failure in failures:
            print(f"::error::cleanup failed for {failure}")

        return 1

    if not deleted:
        print("cleanup complete: nothing was deleted")
        return 0

    lingering, error = await_absent(
        admin,
        deleted,
        deadline_s=verify_timeout_s,
        interval_s=interval_s,
        timeout_s=timeout_s,
        clock=clock,
        sleep=sleep,
    )

    if lingering:
        for name in sorted(lingering):
            if error is None:
                print(
                    f"::error::topic {name!r} is still present after deletion was "
                    f"accepted (waited {verify_timeout_s:.0f}s)"
                )
            else:
                print(
                    f"::error::could not confirm deletion of {name!r}: "
                    f"listing failed ({error})"
                )

        return 1

    print(f"cleanup complete: {len(deleted)} topic(s) deleted and confirmed absent")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ci.cleanup_topics",
        description=(
            "Delete the Kafka topics created by one CI run, identified by the "
            "prefix the test fixtures give them."
        ),
    )
    parser.add_argument("--bootstrap", required=True, help="host:port of the broker")
    parser.add_argument(
        "--prefix",
        required=True,
        help=(
            "Exact topic prefix owned by this run, e.g. 'it-<run id>-'. "
            f"Must be at least {MIN_PREFIX_LENGTH} characters."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Per-operation timeout in seconds (default 30).",
    )
    parser.add_argument(
        "--verify-seconds",
        type=float,
        default=60.0,
        dest="verify_seconds",
        help=(
            "How long to wait for deleted topics to leave broker metadata before "
            "failing (default 60)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    # Validated before the client is imported so an unsafe prefix fails without
    # needing a broker or the optional dependency.
    try:
        validate_prefix(args.prefix)
    except PrefixError as exc:
        print(f"::error::{exc}")
        return 2

    from confluent_kafka.admin import AdminClient  # noqa: PLC0415 - optional dependency

    admin = AdminClient({"bootstrap.servers": args.bootstrap})
    return run(
        admin,
        args.prefix,
        timeout_s=args.timeout,
        verify_timeout_s=args.verify_seconds,
    )


if __name__ == "__main__":  # pragma: no cover - exercised as a subprocess
    sys.exit(main())
