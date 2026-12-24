"""Real Kafka broker integration tests.

These are the only tests in this repository that can prove broker behaviour:
delivery confirmation, committed offsets, redelivery of uncommitted records,
DLQ publishing with provenance, and partition-assignment rebalancing.

REQUIREMENTS
------------
Two independent gates, both required, neither silently satisfied:

* the ``confluent_kafka`` client must be installed
  (``pip install -e ".[dev,kafka]"``);
* ``KAFKA_BOOTSTRAP_SERVERS`` must point at a reachable broker.

In CI the ``postgres-full`` job supplies both, and
``python -m tools.ci.junit_gate --require kafka`` fails that job unless every
test below was collected, executed and passed. Locally, with no broker, the
module skips and proves nothing: a skip here is never evidence.

ISOLATION
---------
Each test owns its topics. The ``topics`` fixture builds names of the form
``it-<run>-<test label>-<token>-{main,retry,dlq}`` (see
``tests/integration/kafka_support.py``) and creates them with the partition
count the test needs. ``<run>`` is ``AI_EVAL_KAFKA_RUN_ID`` (the GitHub run id
in CI), so one run's leftovers are identifiable and
``python -m tools.ci.cleanup_topics --prefix it-<run>-`` can remove exactly
them after a killed runner skipped fixture teardown.

A unique token per invocation is not decoration. The consumer settings use
``auto.offset.reset="earliest"``, so a fresh consumer group starts at offset 0;
sharing one topic would let a later test read records produced by an earlier
one. That is exactly how the previous single-topic version became
order-dependent, and why one of its assertions only held on a virgin topic.
Per-invocation names also mean a topic left behind by an interrupted run can
never be read by a later run.

Topics are deleted after each test on a best-effort basis: a deletion failure
is logged and never raised, so teardown cannot turn a pass into an error or
mask a failure. Because names are per-invocation, a failed deletion leaves
garbage but never a false result.

WHAT IS AND IS NOT CLAIMED
--------------------------
* ``TestH_GroupAssignment`` proves assignment rebalancing by observing the
  group's ``assignment()`` before and after a second member joins. It asserts
  on assignments, not on record delivery and not on elapsed time.
* Record *distribution* across partitions is not tested. Records are keyed by
  one run id, so they intentionally land on one partition.
* Parallel execution is not enabled in this repository (no pytest-xdist, no
  ``-n`` in CI). Topic names are collision-free across processes by
  construction, but that is argued from the naming scheme, not executed.
* Nothing here proves broker-backed success until CI has run it. Locally the
  module reports skips, never passes.

Local prerequisites::

    docker run -d --name kafka -p 9092:9092 \
        -e CLUSTER_ID=x5IXFryt6WFCoJgd54ShZw \
        -e KAFKA_NODE_ID=0 \
        -e KAFKA_PROCESS_ROLES=broker,controller \
        -e KAFKA_LISTENERS=PLAINTEXT://0.0.0.0:9092,CONTROLLER://0.0.0.0:9093 \
        -e KAFKA_ADVERTISED_LISTENERS=PLAINTEXT://127.0.0.1:9092 \
        -e KAFKA_CONTROLLER_QUORUM_VOTERS=0@localhost:9093 \
        -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER \
        -e KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT \
        -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 \
        -e KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS=0 \
        -e KAFKA_AUTO_CREATE_TOPICS_ENABLE=false \
        apache/kafka:3.7.0

    pip install -e ".[dev,kafka]"
    $env:KAFKA_BOOTSTRAP_SERVERS = "127.0.0.1:9092"
    python -m pytest tests/integration/test_real_kafka_integration.py -q

Scenarios covered once a broker exists: A (normal path), C (DLQ), E (producer
failure), H (group assignment). B, D, F and G need fault injection that cannot
be produced without a controllable broker and remain unverified.
"""

from __future__ import annotations

import json
import logging
import os

import pytest

from tests.integration.kafka_support import (
    TopicSet,
    assigned_partitions,
    build_topic_set,
    create_topics,
    delete_topics_quietly,
    unique_token,
    wait_until,
)

BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS")

logger = logging.getLogger(__name__)

pytestmark = pytest.mark.skipif(
    not BOOTSTRAP_SERVERS,
    reason=(
        "No Kafka broker: KAFKA_BOOTSTRAP_SERVERS is unset, so broker "
        "semantics cannot be validated here. Point it at a reachable "
        "broker (see REQUIREMENTS above)."
    ),
)

confluent_kafka = pytest.importorskip(
    "confluent_kafka",
    reason="confluent-kafka is not installed",
)

from ai_eval_platform.infrastructure.kafka.config import (  # noqa: E402
    KafkaSettings,
)
from ai_eval_platform.infrastructure.kafka.consumer import (  # noqa: E402
    KafkaConsumerClient,
)
from ai_eval_platform.infrastructure.kafka.producer import (  # noqa: E402
    ConfluentProducer,
)
from ai_eval_platform.ingestion.dlq import (  # noqa: E402
    DeadLetterQueue,
    FailureStage,
)
from ai_eval_platform.ingestion.kafka_record import KafkaRecord  # noqa: E402
from ai_eval_platform.ingestion.producer import (  # noqa: E402
    PublishError,
    TopicPosition,
)

#: How long a consumer may take to read one record from a topic it just wrote to.
DRAIN_TIMEOUT_S = 20.0

#: How long a group may take to settle on an assignment.
ASSIGNMENT_TIMEOUT_S = 60.0


def _test_label(node) -> str:
    """A readable, test-identifying label used in the topic name."""
    owner = getattr(node, "cls", None)
    return f"{owner.__name__}.{node.name}" if owner is not None else node.name


@pytest.fixture()
def kafka_admin():
    """An admin client for topic lifecycle only (never for producing)."""
    admin_module = pytest.importorskip("confluent_kafka.admin")
    return admin_module.AdminClient({"bootstrap.servers": BOOTSTRAP_SERVERS})


@pytest.fixture()
def topics(kafka_admin, request):
    """Factory for this test's private topic set.

    ``partitions`` is per test: the offset tests want one partition so an
    assertion about offsets cannot be confused by several, and the assignment
    test needs at least two in order to have anything to distribute.
    """
    created: list[str] = []

    def _create(*, partitions: int = 1) -> TopicSet:
        topic_set = build_topic_set(_test_label(request.node), unique_token())

        # Registered *before* creation: if the broker accepts some names and
        # rejects others, create_topics raises and teardown would otherwise
        # leave the created topics behind. Deleting a name that was never
        # created is tolerated as "already gone", so registering early is safe.
        created.extend(topic_set.all())
        create_topics(kafka_admin, topic_set, partitions=partitions)
        return topic_set

    yield _create

    failures = delete_topics_quietly(kafka_admin, created)

    if failures:
        logger.warning(
            "test topics could not be deleted: %s (names are per-invocation, "
            "so later runs are unaffected)",
            ", ".join(failures),
        )


@pytest.fixture()
def producer():
    """A producer factory whose clients are closed at teardown.

    Publishing is delivery-confirmed, so nothing depends on ``close()`` for
    correctness; closing keeps a test from leaving sockets to the interpreter's
    exit and surfaces a flush failure as a teardown error instead of losing it.
    """
    created: list[ConfluentProducer] = []

    def _make(settings: KafkaSettings) -> ConfluentProducer:
        instance = ConfluentProducer(settings)
        created.append(instance)
        return instance

    yield _make

    for instance in created:
        try:
            instance.close()
        except Exception:  # noqa: BLE001 - teardown must not mask a failure
            logger.warning("producer close failed", exc_info=True)


def make_settings(topic_set: TopicSet, *, group_id: str | None = None) -> KafkaSettings:
    return KafkaSettings(
        bootstrap_servers=BOOTSTRAP_SERVERS,
        group_id=group_id or f"it-{unique_token()}",
        input_topic=topic_set.main,
        retry_topic=topic_set.retry,
        dlq_topic=topic_set.dlq,
        auto_offset_reset="earliest",
        max_poll_interval_ms=60_000,
        session_timeout_ms=10_000,
        heartbeat_interval_ms=3_000,
    )


def make_consumer(settings: KafkaSettings, topics, group_id: str):
    scoped = KafkaSettings(
        bootstrap_servers=settings.bootstrap_servers,
        group_id=group_id,
        input_topic=settings.input_topic,
        retry_topic=settings.retry_topic,
        dlq_topic=settings.dlq_topic,
        auto_offset_reset=settings.auto_offset_reset,
        max_poll_interval_ms=settings.max_poll_interval_ms,
        session_timeout_ms=settings.session_timeout_ms,
        heartbeat_interval_ms=settings.heartbeat_interval_ms,
    )

    return KafkaConsumerClient(scoped, topics=topics)


def drain(consumer, expected: int, timeout: float = DRAIN_TIMEOUT_S):
    """Poll until ``expected`` records arrive or the timeout expires."""
    import time

    deadline = time.monotonic() + timeout
    records = []

    while len(records) < expected and time.monotonic() < deadline:
        records.extend(consumer.poll(1.0))

    return records


def _await_assignments(consumers, satisfied, *, deadline_s: float = ASSIGNMENT_TIMEOUT_S):
    """Poll the group until ``satisfied`` holds twice in a row for its assignments.

    Polling drives group coordination; the assertions are about assignments, so
    nothing here depends on a record being produced or consumed. Requiring the
    condition twice keeps a group caught mid-rebalance from being mistaken for
    the settled state.
    """

    def observe():
        for consumer in consumers:
            consumer.poll(0.25)

        snapshot = tuple(assigned_partitions(consumer) for consumer in consumers)

        return snapshot if satisfied(*snapshot) else None

    return wait_until(
        observe,
        deadline_s=deadline_s,
        interval_s=0.0,
        consecutive=2,
        description="partition assignment",
    )


class TestA_NormalPath:
    """A: produce -> consume -> explicit offset commit."""

    def test_publish_and_consume_round_trip(self, topics, producer):
        topic_set = topics()
        settings = make_settings(topic_set)

        producer(settings).publish(
            topic=topic_set.main,
            value=b'{"event_id":"e1"}',
            key=b"run-1",
        )

        consumer = make_consumer(settings, [topic_set.main], f"it-a-{unique_token()}")

        try:
            records = drain(consumer, 1)
        finally:
            consumer.close()

        assert len(records) == 1
        assert records[0].value == b'{"event_id":"e1"}'
        assert records[0].key == "run-1"
        assert records[0].offset == 0, (
            "the topic a test owns must be empty before that test publishes; "
            f"first record was at offset {records[0].offset}"
        )

    def test_committed_offset_is_record_offset_plus_one(self, topics, producer):
        topic_set = topics()
        settings = make_settings(topic_set)

        producer(settings).publish(
            topic=topic_set.main, value=b"first", key=b"run-1"
        )

        consumer = make_consumer(settings, [topic_set.main], f"it-a2-{unique_token()}")

        try:
            record = drain(consumer, 1)[0]
            assert record.value == b"first"

            position = TopicPosition(
                topic=record.topic,
                partition=record.partition,
                next_offset=record.offset + 1,
            )
            consumer.commit([position])

            # Read the committed offset before closing: a closed consumer
            # cannot be queried for group offsets.
            committed = consumer._consumer.committed(
                [confluent_kafka.TopicPartition(position.topic, position.partition)],
                timeout=10.0,
            )
        finally:
            consumer.close()

        assert committed[0].offset == position.next_offset

    def test_uncommitted_record_is_redelivered_to_a_new_group(self, topics, producer):
        topic_set = topics()
        settings = make_settings(topic_set)

        producer(settings).publish(
            topic=topic_set.main, value=b"uncommitted", key=b"run-1"
        )

        first = make_consumer(settings, [topic_set.main], f"it-f1-{unique_token()}")

        try:
            records = drain(first, 1)
        finally:
            first.close()

        assert len(records) == 1
        assert records[0].value == b"uncommitted"

        second = make_consumer(settings, [topic_set.main], f"it-f2-{unique_token()}")

        try:
            redelivered = drain(second, 1)
        finally:
            second.close()

        assert len(redelivered) == 1, (
            "a record whose offset was never committed must be redelivered"
        )
        assert redelivered[0].value == b"uncommitted"
        assert redelivered[0].offset == records[0].offset, (
            "the redelivered record must be the same record, not a later one"
        )


class TestC_DLQ:
    """C: the DLQ record exists on a real broker with full provenance."""

    def test_dlq_record_persists_with_provenance(self, topics, producer):
        topic_set = topics()
        settings = make_settings(topic_set)

        # Partition 3 / offset 17 are synthetic coordinates recorded in the
        # envelope; the record itself is published to this test's DLQ topic.
        DeadLetterQueue(producer(settings), topic_set.dlq).publish_failure(
            record=KafkaRecord(
                topic=topic_set.main,
                partition=3,
                offset=17,
                value=b"\xff\xfe",
                key="run-1",
            ),
            error=ValueError("bad utf8"),
            stage=FailureStage.VALIDATION,
            code="INVALID_UTF8",
            attempt=0,
        )

        consumer = make_consumer(settings, [topic_set.dlq], f"it-c-{unique_token()}")

        try:
            records = drain(consumer, 1)
        finally:
            consumer.close()

        assert len(records) == 1, (
            "the DLQ topic is owned by this test, so it must hold exactly the "
            f"record just published; found {len(records)}"
        )

        payload = json.loads(records[0].value)

        assert payload["source"]["topic"] == topic_set.main
        assert payload["source"]["partition"] == 3
        assert payload["source"]["offset"] == 17
        assert payload["failure"]["code"] == "INVALID_UTF8"
        assert payload["failure"]["stage"] == "validation"
        assert payload["dlq_schema_version"] == "1.0"
        assert payload["raw"]["byte_length"] == 2


class TestE_ProducerFailure:
    """E: an unconfirmed publish raises rather than reporting success."""

    def test_publish_to_unknown_topic_raises_publish_error(self, topics, producer):
        topic_set = topics()
        settings = make_settings(topic_set)

        # Tokenised so a topic accidentally auto-created by an earlier,
        # misconfigured broker cannot make this pass for the wrong reason.
        unknown_topic = f"topic-that-does-not-exist-{unique_token()}"

        with pytest.raises(PublishError):
            producer(settings).publish(
                topic=unknown_topic,
                value=b"x",
                timeout_s=15.0,
            )


class TestH_GroupAssignment:
    """H: two consumers in one group rebalance partitions between themselves.

    This asserts on assignments only: no record is produced, and the timing of
    any individual poll carries no meaning.
    """

    PARTITIONS = 3

    def test_partition_assignment_rebalances_across_two_consumers(self, topics):
        topic_set = topics(partitions=self.PARTITIONS)
        settings = make_settings(topic_set)
        group = f"it-h-{unique_token()}"
        expected = {(topic_set.main, index) for index in range(self.PARTITIONS)}

        first = make_consumer(settings, [topic_set.main], group)
        second = None

        try:
            (before,) = _await_assignments(
                [first], lambda assigned: assigned == expected
            )
            assert before == expected, (
                "a single group member must own every partition of the topic; "
                f"observed {before}"
            )

            second = make_consumer(settings, [topic_set.main], group)

            after_first, after_second = _await_assignments(
                [first, second],
                lambda left, right: bool(left)
                and bool(right)
                and not (left & right)
                and (left | right) == expected,
            )

            assert after_first & after_second == set(), (
                "no partition may be assigned to both members at once: "
                f"{after_first & after_second}"
            )
            assert after_first | after_second == expected, (
                "every partition must be assigned after the rebalance settles: "
                f"{after_first | after_second} != {expected}"
            )
            assert len(after_first) < len(before), (
                "the first member kept every partition, so no rebalance was "
                f"observed (before={before}, after={after_first})"
            )
        finally:
            first.close()

            if second is not None:
                second.close()
