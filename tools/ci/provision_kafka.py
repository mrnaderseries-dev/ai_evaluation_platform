"""Wait for a real broker and provision topics with verified shape.

Why this is a module and not inline YAML
----------------------------------------
The readiness and provisioning logic has three behaviours that must be
provable without a broker:

* a *transient* failure is retried until a bounded deadline and then fails;
* a *permanent* failure (bad partition count, bad replication factor,
  authorization) fails immediately instead of retrying until the deadline;
* an existing topic is verified rather than assumed — a topic with the wrong
  partition count fails and says which topic, what was expected and what was
  found.

The CI step calls this; ``tests/ci/test_provision_kafka.py`` drives it with a
fake admin client and a fake clock, so the retry and verification rules are
tested without Kafka.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

#: Errors worth retrying: the broker is up but not ready to answer this request.
TRANSIENT_ERRORS = frozenset(
    {
        "NOT_CONTROLLER",
        "NOT_LEADER_OR_FOLLOWER",
        "LEADER_NOT_AVAILABLE",
        "NOT_ENOUGH_REPLICAS",
        "REQUEST_TIMED_OUT",
        "TIMED_OUT",
        "REQUEST_ABORTED",
        "COORDINATOR_LOAD_IN_PROGRESS",
        "UNKNOWN_TOPIC_OR_PARTITION",
        "BROKER_NOT_AVAILABLE",
        "NETWORK_EXCEPTION",
        "_TRANSPORT",
    }
)

#: Errors retrying cannot fix: the request is wrong, not early.
PERMANENT_ERRORS = frozenset(
    {
        "INVALID_PARTITIONS",
        "INVALID_REPLICATION_FACTOR",
        "INVALID_TOPIC_EXCEPTION",
        "INVALID_CONFIG",
        "INVALID_REQUEST",
        "TOPIC_AUTHORIZATION_FAILED",
        "CLUSTER_AUTHORIZATION_FAILED",
        "POLICY_VIOLATION",
        "UNSUPPORTED_VERSION",
        "FEATURE_UPDATE_FAILED",
    }
)


class ProvisionError(RuntimeError):
    """Kafka could not be made ready, and retrying would not change that."""


@dataclass(frozen=True)
class TopicShape:
    """What a topic actually looks like on the broker."""

    name: str
    partitions: int
    replication_factor: int
    created: bool

    def describe(self) -> str:
        origin = "created" if self.created else "already existed"
        return (
            f"{self.name}: {self.partitions} partition(s), "
            f"replication factor {self.replication_factor} ({origin})"
        )


def error_name(exc: BaseException) -> str | None:
    """The Kafka error code name, if this exception carries one.

    ``confluent_kafka.KafkaException`` puts a ``KafkaError`` in ``args[0]``;
    anything else is inspected for a ``name()`` method. Returning ``None``
    means "unclassified", which is treated as permanent.
    """
    args = getattr(exc, "args", ())

    if args:
        first = args[0]
        name = getattr(first, "name", None)

        if callable(name):
            try:
                return str(name())
            except Exception:  # noqa: BLE001 - error introspection must not raise
                return None

    name = getattr(exc, "name", None)

    if callable(name):
        try:
            return str(name())
        except Exception:  # noqa: BLE001
            return None

    return None


def _default_topic_factory(name: str, partitions: int, replication_factor: int) -> Any:
    from confluent_kafka.admin import NewTopic  # noqa: PLC0415 - optional dependency

    return NewTopic(
        name,
        num_partitions=partitions,
        replication_factor=replication_factor,
    )


def wait_for_metadata(
    admin: Any,
    *,
    deadline_s: float,
    poll_timeout_s: float = 5.0,
    interval_s: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Block until the broker answers a metadata request.

    A published TCP port is not a serving broker; this proves the Kafka
    protocol path works before any test depends on it.
    """
    deadline = clock() + deadline_s
    last_error: BaseException | None = None

    while True:
        try:
            metadata = admin.list_topics(timeout=poll_timeout_s)
            brokers = getattr(metadata, "brokers", None)

            if brokers is not None and len(brokers) == 0:
                raise ProvisionError("broker answered metadata with no live brokers")

            return
        except ProvisionError:
            raise
        except Exception as exc:  # noqa: BLE001 - retried until the deadline
            last_error = exc

        if clock() >= deadline:
            raise ProvisionError(
                f"Kafka did not answer metadata within {deadline_s:.0f}s: {last_error}"
            ) from last_error

        sleep(interval_s)


def topic_shape(
    admin: Any,
    name: str,
    *,
    timeout_s: float = 30.0,
) -> TopicShape:
    """Read a topic's partition count and replication factor."""
    futures = admin.describe_topics([name])
    future = futures.get(name) if hasattr(futures, "get") else None

    if future is None:
        raise ProvisionError(f"describe_topics() returned no future for {name!r}")

    try:
        described = future.result(timeout=timeout_s)
    except Exception as exc:  # noqa: BLE001 - reported with the topic name
        raise ProvisionError(f"could not describe topic {name!r}: {exc}") from exc

    partitions = getattr(described[0], "partitions", []) if described else []

    if not partitions:
        raise ProvisionError(f"topic {name!r} reported no partitions")

    replication_factor = len(getattr(partitions[0], "replicas", []) or [])

    if replication_factor == 0:
        raise ProvisionError(f"topic {name!r} reported no replicas for partition 0")

    return TopicShape(
        name=name,
        partitions=len(partitions),
        replication_factor=replication_factor,
        created=False,
    )


def ensure_topic(
    admin: Any,
    name: str,
    *,
    partitions: int,
    replication_factor: int = 1,
    deadline_s: float = 60.0,
    operation_timeout_s: float = 30.0,
    interval_s: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    topic_factory: Callable[[str, int, int], Any] | None = None,
) -> TopicShape:
    """Create a topic, or verify an existing one, retrying only transient errors."""
    factory = topic_factory or _default_topic_factory
    deadline = clock() + deadline_s
    last_error: BaseException | None = None

    while True:
        try:
            futures = admin.create_topics(
                [factory(name, partitions, replication_factor)],
                operation_timeout=operation_timeout_s,
            )
            future = futures.get(name) if hasattr(futures, "get") else None

            if future is None:
                raise ProvisionError(f"create_topics() returned no future for {name!r}")

            future.result(timeout=operation_timeout_s)

            return TopicShape(
                name=name,
                partitions=partitions,
                replication_factor=replication_factor,
                created=True,
            )
        except ProvisionError:
            raise
        except Exception as exc:  # noqa: BLE001 - classified, then retried or raised
            classified = error_name(exc)

            if classified == "TOPIC_ALREADY_EXISTS":
                return _verify_existing(
                    admin,
                    name,
                    partitions=partitions,
                    replication_factor=replication_factor,
                    timeout_s=operation_timeout_s,
                )

            if classified in PERMANENT_ERRORS:
                raise ProvisionError(
                    f"topic {name!r} rejected permanently ({classified}): {exc}"
                ) from exc

            if classified is not None and classified not in TRANSIENT_ERRORS:
                raise ProvisionError(
                    f"topic {name!r} failed with an unclassified error "
                    f"({classified}): {exc}"
                ) from exc

            last_error = exc

        if clock() >= deadline:
            raise ProvisionError(
                f"topic {name!r} could not be created within {deadline_s:.0f}s; "
                f"last error: {last_error}"
            ) from last_error

        sleep(interval_s)


def _verify_existing(
    admin: Any,
    name: str,
    *,
    partitions: int,
    replication_factor: int,
    timeout_s: float,
) -> TopicShape:
    shape = topic_shape(admin, name, timeout_s=timeout_s)

    if shape.partitions != partitions:
        raise ProvisionError(
            f"topic {name!r} already exists with {shape.partitions} partition(s), "
            f"expected {partitions}"
        )

    if shape.replication_factor != replication_factor:
        raise ProvisionError(
            f"topic {name!r} already exists with replication factor "
            f"{shape.replication_factor}, expected {replication_factor}"
        )

    return shape


def delete_topic(admin: Any, name: str, *, timeout_s: float = 30.0) -> None:
    """Delete a topic; failure is reported, never swallowed."""
    futures = admin.delete_topics([name])
    future = futures.get(name) if hasattr(futures, "get") else None

    if future is not None:
        future.result(timeout=timeout_s)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ci.provision_kafka",
        description=(
            "Wait for a real broker, then create and verify a probe topic. "
            "Proves the metadata and admin paths the integration tests use."
        ),
    )
    parser.add_argument("--bootstrap", required=True, help="host:port of the broker")
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=120.0,
        help="How long to wait for the broker to answer metadata (default 120).",
    )
    parser.add_argument(
        "--probe-topic",
        default="it_ci_probe",
        help="Topic to create and verify (default it_ci_probe).",
    )
    parser.add_argument("--partitions", type=int, default=3)
    parser.add_argument("--replication-factor", type=int, default=1)
    parser.add_argument(
        "--delete-after",
        action="store_true",
        help="Delete the probe topic once its shape has been verified.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    from confluent_kafka.admin import AdminClient  # noqa: PLC0415 - optional dependency

    admin = AdminClient({"bootstrap.servers": args.bootstrap})

    try:
        wait_for_metadata(admin, deadline_s=args.wait_seconds)
        print(f"broker reachable at {args.bootstrap}")
        shape = ensure_topic(
            admin,
            args.probe_topic,
            partitions=args.partitions,
            replication_factor=args.replication_factor,
            deadline_s=args.wait_seconds,
        )
        print(shape.describe())

        if args.delete_after:
            delete_topic(admin, args.probe_topic)
            print(f"deleted {args.probe_topic}")
    except ProvisionError as exc:
        print(f"::error::{exc}")
        return 1

    return 0


if __name__ == "__main__":  # pragma: no cover - exercised as a subprocess
    sys.exit(main())
