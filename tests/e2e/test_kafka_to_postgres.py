"""End-to-end Kafka -> PostgreSQL scenarios driven through the real runtimes.

Authority
---------
Every scenario here starts a real console-script runtime as a child process
against a live broker and a live, migrated PostgreSQL database. Nothing is
stubbed: the child is the same composition root a deployment runs, and the
assertions are made against the broker's committed offsets and the rows in
PostgreSQL, not against in-memory fakes.

The node ids match ``tools/ci/required_tests.py`` exactly, so
``python -m tools.ci.junit_gate --require e2e`` fails the job when a scenario
is missing, skipped, renamed or failing.

Requirements
------------
* ``KAFKA_BOOTSTRAP_SERVERS`` points at a reachable broker;
* ``DATABASE_URL`` points at a PostgreSQL server the tests may create
  databases on.

Without either one the module skips and proves nothing.

Isolation
---------
Each test owns a topic set named ``it-<run>-<test>-<token>-{main,retry,dlq}``
and, when it needs storage, a database created and dropped by
``fresh_database``. Topics are deleted on a best-effort basis: a failed
deletion never turns a pass into an error.

What is and is not claimed
--------------------------
* ``test_sigterm_...`` proves the documented shutdown contract: SIGTERM (or
  ``CTRL_BREAK_EVENT`` on Windows) stops the loop after the record in flight,
  the process exits 0, and nothing surfaced is lost.
  Records that were polled but not started are deliberately left uncommitted,
  so they are redelivered; the test therefore asserts *no loss*, never
  "exactly one delivery".
* Delivery is at-least-once with idempotent consumers. The duplicate scenario
  proves the idempotency, not exactly-once.
* The outbox scenario proves "published only after the broker confirmed it"
  and that a restart does not republish an already-published row.
* Nothing here covers the worker runtime, job boundary, fencing or scheduled
  reconcile; those are out of scope for Phase A4.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator

import pytest

from tests.integration.kafka_support import (
    TopicSet,
    build_topic_set,
    create_topics,
    delete_topics_quietly,
    run_namespace,
    unique_token,
    wait_until,
)
from tests.integration.postgres_support import apply_migrations, fresh_database

REPO_ROOT = Path(__file__).resolve().parents[2]

BOOTSTRAP_SERVERS = os.getenv("KAFKA_BOOTSTRAP_SERVERS")
DATABASE_URL = os.getenv("DATABASE_URL")

CONSUMER_MODULE = "ai_eval_platform.entrypoints.kafka_consumer"
RETRY_MODULE = "ai_eval_platform.entrypoints.kafka_retry_consumer"
RELAY_MODULE = "ai_eval_platform.entrypoints.outbox_relay"

STARTUP_DEADLINE_S = 90.0
ROW_DEADLINE_S = 90.0
STOP_DEADLINE_S = 30.0
READ_DEADLINE_S = 60.0

pytestmark = pytest.mark.skipif(
    not BOOTSTRAP_SERVERS or not DATABASE_URL,
    reason=(
        "No broker and/or no PostgreSQL: KAFKA_BOOTSTRAP_SERVERS="
        + repr(BOOTSTRAP_SERVERS)
        + ", DATABASE_URL="
        + ("set" if DATABASE_URL else "unset")
        + ". The end-to-end delivery contract cannot be validated without both."
    ),
)

pytest.importorskip(
    "confluent_kafka",
    reason="confluent-kafka is not installed",
)


def _valid_event_bytes(
    *,
    event_id: str = "evt-1",
    run_id: str = "run-1",
    sequence_number: int | None = None,
) -> bytes:
    """A schema-valid ``model_called`` envelope for the seeded run."""
    envelope: dict[str, Any] = {
        "event_id": event_id,
        "schema_version": "1.0",
        "system_id": "gaia-agent",
        "system_version": "1.0.0",
        "run_id": run_id,
        "event_type": "model_called",
        "timestamp": "2026-10-04T00:00:00+00:00",
        "payload": {
            "model_id": "qwen2.5:3b",
            "output_id": "out-1",
            "output_text": "hello",
        },
    }

    if sequence_number is not None:
        envelope["sequence_number"] = sequence_number

    return json.dumps(envelope).encode("utf-8")


@contextmanager
def _engine(url: str) -> Iterator[Any]:
    from sqlalchemy import create_engine

    engine = create_engine(url, future=True)

    try:
        yield engine
    finally:
        engine.dispose()


def _execute(url: str, statement: str) -> None:
    from sqlalchemy import text

    with _engine(url) as engine, engine.begin() as connection:
        connection.execute(text(statement))


def _scalar(url: str, statement: str) -> Any:
    from sqlalchemy import text

    with _engine(url) as engine, engine.connect() as connection:
        return connection.execute(text(statement)).scalar_one()


def _event_rows(url: str) -> int:
    return int(_scalar(url, "SELECT count(*) FROM events"))


def _event_ids(url: str) -> set[str]:
    from sqlalchemy import text

    with _engine(url) as engine, engine.connect() as connection:
        return {
            str(row[0])
            for row in connection.execute(text("SELECT event_id FROM events"))
        }


def _outbox_status(url: str, event_id: str) -> str:
    from sqlalchemy import text

    with _engine(url) as engine, engine.connect() as connection:
        return str(
            connection.execute(
                text(
                    "SELECT status FROM outbox_events WHERE event_id = :event_id"
                ),
                {"event_id": event_id},
            ).scalar_one()
        )


def _seed_run(url: str, *, run_id: str = "run-1") -> None:
    """Create the agent, its version and the run an event must reference.

    The event repository projects an observation from the run's agent, so an
    event whose run is absent is a routing failure rather than a persistence
    failure. Seeding the parent rows is what makes the scenario about the
    delivery contract instead of about foreign keys.
    """
    from sqlalchemy.orm import Session

    from ai_eval_platform.storage.models import Agent, AgentVersion, Run

    with _engine(url) as engine, Session(engine) as session:
        session.add(Agent(agent_id="agent-1", name="agent-1"))
        session.add(
            AgentVersion(
                agent_version_id="av-1",
                agent_id="agent-1",
                version="1.0.0",
            )
        )
        session.add(
            Run(
                run_id=run_id,
                agent_id="agent-1",
                agent_version_id="av-1",
                status="running",
            )
        )
        session.commit()


def _child_environment(
    database_url: str,
    topic_set: TopicSet,
    *,
    group_id: str,
    overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    environment = os.environ.copy()
    environment.update(
        {
            "DATABASE_URL": database_url,
            "KAFKA_BOOTSTRAP_SERVERS": BOOTSTRAP_SERVERS or "",
            "KAFKA_GROUP_ID": group_id,
            "KAFKA_INPUT_TOPIC": topic_set.main,
            "KAFKA_RETRY_TOPIC": topic_set.retry,
            "KAFKA_DLQ_TOPIC": topic_set.dlq,
            "KAFKA_AUTO_OFFSET_RESET": "earliest",
            "KAFKA_TOPIC_CHECK_TIMEOUT_SECONDS": "10",
            "AI_EVAL_KAFKA_RUN_ID": run_namespace(),
        }
    )

    source = str(REPO_ROOT / "src")
    existing = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        source if not existing else source + os.pathsep + existing
    )

    if overrides:
        environment.update(overrides)

    return environment


def _spawn(module: str, environment: dict[str, str], log_path: str) -> Any:
    """Start one console-script runtime as a child process, logging to a file."""
    options: dict[str, Any] = {}

    if sys.platform == "win32":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    handle = open(log_path, "wb")
    process = subprocess.Popen(
        [sys.executable, "-m", module],
        cwd=str(REPO_ROOT),
        env=environment,
        stdout=handle,
        stderr=subprocess.STDOUT,
        **options,
    )

    return process, handle


def _log_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def _stop(process: Any, handle: Any, *, log_path: str) -> int:
    """Ask a child to stop gracefully and return its exit code.

    POSIX uses SIGTERM; Windows uses ``CTRL_BREAK_EVENT``, which is what the
    runtime installs a handler for. The child is created in its own process
    group so the event reaches exactly it.
    """
    if process.poll() is None:
        if sys.platform == "win32":
            os.kill(process.pid, signal.CTRL_BREAK_EVENT)
        else:
            os.kill(process.pid, signal.SIGTERM)

    try:
        code = process.wait(timeout=STOP_DEADLINE_S)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10.0)
        code = -9

    handle.close()

    return int(code)


def _publish(topic: str, values: list[bytes], *, key: bytes = b"run-1") -> None:
    from confluent_kafka import Producer

    producer = Producer(
        {"bootstrap.servers": BOOTSTRAP_SERVERS, "acks": "all"}
    )

    for value in values:
        producer.produce(topic, value=value, key=key)

    producer.flush(30.0)


def _drain(topic: str, expected: int, *, window_s: float = READ_DEADLINE_S) -> list[Any]:
    """Read up to ``expected`` records, or whatever arrives within the window.

    A fresh group with ``earliest`` is used every time, so the read depends on
    what the topic holds rather than on an earlier test's committed offsets.
    """
    from confluent_kafka import Consumer

    consumer = Consumer(
        {
            "bootstrap.servers": BOOTSTRAP_SERVERS,
            "group.id": f"e2e-read-{unique_token()}",
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    consumer.subscribe([topic])

    records: list[Any] = []
    deadline = time.monotonic() + window_s

    try:
        while len(records) < expected and time.monotonic() < deadline:
            message = consumer.poll(0.5)

            if message is not None and not message.error():
                records.append(message)
    finally:
        consumer.close()

    return records


def _committed_offset(group_id: str, topic: str, partition: int = 0) -> int:
    """The group's committed offset for one partition, or -1001 when unset."""
    from confluent_kafka import Consumer, TopicPartition

    consumer = Consumer(
        {"bootstrap.servers": BOOTSTRAP_SERVERS, "group.id": group_id}
    )

    try:
        [observed] = consumer.committed(
            [TopicPartition(topic, partition)], timeout=20.0
        )
        return int(observed.offset)
    finally:
        consumer.close()


def _require_rejected_inserts(url: str) -> None:
    """Make every insert into ``events`` fail, as an unreachable sink would."""
    _execute(
        url,
        """
        CREATE OR REPLACE FUNCTION e2e_reject_event_insert()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'e2e: events insert blocked for fault injection';
        END;
        $$ LANGUAGE plpgsql
        """,
    )
    _execute(
        url,
        """
        CREATE TRIGGER e2e_reject_events
        BEFORE INSERT ON events
        FOR EACH ROW EXECUTE FUNCTION e2e_reject_event_insert()
        """,
    )


def _allow_inserts_again(url: str) -> None:
    _execute(url, "DROP TRIGGER IF EXISTS e2e_reject_events ON events")


def _wait_for_rows(url: str, expected: int, *, description: str) -> None:
    wait_until(
        lambda: _event_rows(url) >= expected,
        deadline_s=ROW_DEADLINE_S,
        interval_s=0.25,
        description=description,
    )


@pytest.fixture()
def kafka_admin() -> Any:
    import confluent_kafka.admin

    return confluent_kafka.admin.AdminClient(
        {"bootstrap.servers": BOOTSTRAP_SERVERS}
    )


@pytest.fixture()
def postgres_url() -> Iterator[str]:
    with fresh_database("ai_eval_e2e") as url:
        apply_migrations(url)
        _seed_run(url)
        yield url


@pytest.fixture()
def topics(kafka_admin: Any, request: Any) -> Iterator[Any]:
    created: list[str] = []

    def _create(*, partitions: int = 1) -> TopicSet:
        topic_set = build_topic_set(request.node.name, unique_token())

        created.extend(topic_set.all())
        create_topics(kafka_admin, topic_set, partitions=partitions)

        return topic_set

    yield _create

    delete_topics_quietly(kafka_admin, created)


def test_a_valid_event_is_persisted_and_its_offset_committed(
    postgres_url: str, topics: Any
) -> None:
    """One valid record: row committed to PostgreSQL, offset committed after it."""
    topic_set = topics()
    group_id = f"e2e-valid-{unique_token()}"

    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = os.path.join(tmpdir, "consumer.log")
        process, handle = _spawn(
            CONSUMER_MODULE,
            _child_environment(postgres_url, topic_set, group_id=group_id),
            log_path,
        )

        try:
            _publish(topic_set.main, [_valid_event_bytes()])
            _wait_for_rows(postgres_url, 1, description="the persisted event")
        finally:
            code = _stop(process, handle, log_path=log_path)

        assert code == 0, _log_text(log_path)

    assert _event_ids(postgres_url) == {"evt-1"}
    assert _committed_offset(group_id, topic_set.main) == 1, (
        "the offset must be committed only after the destination write; "
        "committed offset 1 means record 0 was acknowledged"
    )


def test_a_duplicate_delivery_creates_exactly_one_row(
    postgres_url: str, topics: Any
) -> None:
    """The same envelope twice: two deliveries, one row, both offsets committed."""
    topic_set = topics()
    group_id = f"e2e-duplicate-{unique_token()}"
    value = _valid_event_bytes()

    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = os.path.join(tmpdir, "consumer.log")
        process, handle = _spawn(
            CONSUMER_MODULE,
            _child_environment(postgres_url, topic_set, group_id=group_id),
            log_path,
        )

        try:
            _publish(topic_set.main, [value, value])

            wait_until(
                lambda: _committed_offset(group_id, topic_set.main) == 2,
                deadline_s=ROW_DEADLINE_S,
                interval_s=0.25,
                description="both deliveries acknowledged",
            )
        finally:
            code = _stop(process, handle, log_path=log_path)

        assert code == 0, _log_text(log_path)

    assert _event_rows(postgres_url) == 1, (
        "ON CONFLICT (event_id) DO NOTHING must absorb the redelivery, not "
        "insert a second row and not dead-letter the duplicate"
    )


def test_an_invalid_event_reaches_the_dlq_and_does_not_block_the_next_event(
    postgres_url: str, topics: Any
) -> None:
    """An undecodable record is dead-lettered, and the next record still lands."""
    topic_set = topics()
    group_id = f"e2e-dlq-{unique_token()}"

    with tempfile.TemporaryDirectory() as tmpdir:
        log_path = os.path.join(tmpdir, "consumer.log")
        process, handle = _spawn(
            CONSUMER_MODULE,
            _child_environment(postgres_url, topic_set, group_id=group_id),
            log_path,
        )

        try:
            _publish(topic_set.main, [b"\xff\xfe", _valid_event_bytes(event_id="evt-2")])
            _wait_for_rows(postgres_url, 1, description="the valid event after the poison")
        finally:
            code = _stop(process, handle, log_path=log_path)

        assert code == 0, _log_text(log_path)

    assert _event_ids(postgres_url) == {"evt-2"}, (
        "the invalid record must not be persisted, and it must not prevent the "
        "next record from being persisted"
    )

    dead_letters = _drain(topic_set.dlq, 1)
    assert len(dead_letters) == 1, (
        f"the invalid record must be dead-lettered exactly once; found {len(dead_letters)}"
    )

    payload = json.loads(dead_letters[0].value())
    assert payload["failure"]["code"] == "INVALID_UTF8"
    assert payload["failure"]["stage"] == "validation"
    assert payload["source"]["topic"] == topic_set.main
    assert payload["source"]["offset"] == 0
    assert _committed_offset(group_id, topic_set.main) == 2


def test_sigterm_finishes_the_in_flight_record_and_hands_the_rest_to_the_next_instance(
    postgres_url: str, topics: Any
) -> None:
    """Graceful stop: exit 0 after the in-flight record, and the rest survive.

    A record polled but not started stays uncommitted, which is the documented
    contract: the next instance in the same group redelivers it. The assertion
    is therefore "no record is lost", checked against the rows the second
    instance persists, never "each record was delivered once".
    """
    topic_set = topics()
    group_id = f"e2e-sigterm-{unique_token()}"

    with tempfile.TemporaryDirectory() as tmpdir:
        first_log = os.path.join(tmpdir, "first.log")
        first, first_handle = _spawn(
            CONSUMER_MODULE,
            _child_environment(postgres_url, topic_set, group_id=group_id),
            first_log,
        )

        try:
            _publish(
                topic_set.main,
                [_valid_event_bytes(event_id=f"evt-{index}") for index in range(3)],
            )

            wait_until(
                lambda: _event_rows(postgres_url) >= 1,
                deadline_s=ROW_DEADLINE_S,
                interval_s=0.25,
                description="the first instance to persist a record",
            )
        finally:
            first_code = _stop(first, first_handle, log_path=first_log)

        assert first_code == 0, (
            "a stop signal must produce a clean shutdown, not a killed process; "
            f"log: {_log_text(first_log)}"
        )

        persisted_before = _event_ids(postgres_url)
        committed_before = _committed_offset(group_id, topic_set.main)

        second_log = os.path.join(tmpdir, "second.log")
        second, second_handle = _spawn(
            CONSUMER_MODULE,
            _child_environment(postgres_url, topic_set, group_id=group_id),
            second_log,
        )

        try:
            wait_until(
                lambda: "partitions assigned" in _log_text(second_log),
                deadline_s=STARTUP_DEADLINE_S,
                interval_s=0.25,
                description="the second instance to join the group",
            )
            _wait_for_rows(
                postgres_url,
                3,
                description="the second instance to persist the remaining records",
            )
        finally:
            second_code = _stop(second, second_handle, log_path=second_log)

        assert second_code == 0, _log_text(second_log)

    assert committed_before <= len(persisted_before), (
        "a committed offset must never be ahead of the persisted rows: "
        f"committed={committed_before}, persisted={len(persisted_before)}"
    )
    assert _event_ids(postgres_url) == {"evt-0", "evt-1", "evt-2"}, (
        "every published record must be persisted across the handoff; "
        f"persisted={sorted(_event_ids(postgres_url))}"
    )


def test_a_failed_database_write_is_retried_after_the_database_recovers(
    postgres_url: str, topics: Any
) -> None:
    """A failing destination defers the record, then a recovered one persists it.

    The fault is injected where it actually matters: a trigger makes every
    ``events`` insert raise, so the consumer classifies the error as a
    transient database failure, publishes to the retry topic and commits the
    source offset only after that publish is confirmed. Removing the trigger is
    the recovery; the retry runtime then forwards the original bytes to the
    main topic and the same consumer persists them.
    """
    topic_set = topics()
    main_group = f"e2e-retry-main-{unique_token()}"
    value = _valid_event_bytes(event_id="evt-retry")

    _require_rejected_inserts(postgres_url)

    with tempfile.TemporaryDirectory() as tmpdir:
        consumer_log = os.path.join(tmpdir, "consumer.log")
        retry_log = os.path.join(tmpdir, "retry.log")

        consumer, consumer_handle = _spawn(
            CONSUMER_MODULE,
            _child_environment(postgres_url, topic_set, group_id=main_group),
            consumer_log,
        )
        retry: Any = None
        retry_handle: Any = None

        try:
            _publish(topic_set.main, [value])

            deferred = _drain(topic_set.retry, 1)
            assert len(deferred) == 1, (
                "a transient database failure must defer the record to the "
                f"retry topic; found {len(deferred)} retry record(s). "
                f"log: {_log_text(consumer_log)}"
            )

            assert _committed_offset(main_group, topic_set.main) == 1, (
                "the source offset is committed only after the retry publish "
                "was confirmed, so it must already be 1 here"
            )
            assert _event_rows(postgres_url) == 0

            _allow_inserts_again(postgres_url)

            retry, retry_handle = _spawn(
                RETRY_MODULE,
                _child_environment(postgres_url, topic_set, group_id=main_group),
                retry_log,
            )

            _wait_for_rows(
                postgres_url,
                1,
                description="the recovered database to receive the retried record",
            )
        finally:
            retry_code = (
                _stop(retry, retry_handle, log_path=retry_log)
                if retry is not None
                else 0
            )
            consumer_code = _stop(consumer, consumer_handle, log_path=consumer_log)

        assert consumer_code == 0, _log_text(consumer_log)
        assert retry_code == 0, _log_text(retry_log)

    assert _event_ids(postgres_url) == {"evt-retry"}


def test_the_relay_publishes_a_pending_row_and_a_restart_keeps_it(
    postgres_url: str, topics: Any
) -> None:
    """An outbox row reaches the broker, is marked published, and stays so.

    The row is enqueued the way the application enqueues one, the relay runtime
    publishes it, and the row becomes ``published`` only after the broker
    confirmed the write. Restarting the relay must not publish it a second
    time, because a published row is no longer pending.
    """
    from sqlalchemy.orm import Session

    from ai_eval_platform.storage.models import OutboxEvent
    from ai_eval_platform.storage.repositories import OutboxEventRepository

    topic_set = topics()
    event_id = f"evt-outbox-{unique_token()}"

    with _engine(postgres_url) as engine, Session(engine) as session:
        _row, created = OutboxEventRepository(session).enqueue(
            event_id=event_id,
            aggregate_type="evaluation_run",
            aggregate_id="run-1",
            topic=topic_set.main,
            message_key="run-1",
            payload=json.loads(_valid_event_bytes(event_id=event_id)),
        )
        session.commit()

    assert created is True, "enqueue must create the row this test relies on"
    assert _outbox_status(postgres_url, event_id) == "pending"

    with tempfile.TemporaryDirectory() as tmpdir:
        first_log = os.path.join(tmpdir, "relay.log")
        first, first_handle = _spawn(
            RELAY_MODULE,
            _child_environment(
                postgres_url,
                topic_set,
                group_id=f"e2e-relay-{unique_token()}",
                overrides={"AI_EVAL_OUTBOX_RELAY": "1"},
            ),
            first_log,
        )

        try:
            published = _drain(topic_set.main, 1)
            wait_until(
                lambda: _outbox_status(postgres_url, event_id) == "published",
                deadline_s=ROW_DEADLINE_S,
                interval_s=0.25,
                description="the outbox row to be marked published",
            )
            time.sleep(2.0)
        finally:
            first_code = _stop(first, first_handle, log_path=first_log)

        assert first_code == 0, _log_text(first_log)

        second_event_id = f"evt-outbox-{unique_token()}"

        with _engine(postgres_url) as engine, Session(engine) as session:
            OutboxEventRepository(session).enqueue(
                event_id=second_event_id,
                aggregate_type="evaluation_run",
                aggregate_id="run-1",
                topic=topic_set.main,
                message_key="run-1",
                payload=json.loads(_valid_event_bytes(event_id=second_event_id)),
            )
            session.commit()

        second_log = os.path.join(tmpdir, "relay-restarted.log")
        second, second_handle = _spawn(
            RELAY_MODULE,
            _child_environment(
                postgres_url,
                topic_set,
                group_id=f"e2e-relay-{unique_token()}",
                overrides={"AI_EVAL_OUTBOX_RELAY": "1"},
            ),
            second_log,
        )

        try:
            resumed = _drain(topic_set.main, 2, window_s=ROW_DEADLINE_S)
            wait_until(
                lambda: _outbox_status(postgres_url, second_event_id) == "published",
                deadline_s=ROW_DEADLINE_S,
                interval_s=0.25,
                description="the restarted relay to publish the new pending row",
            )
            time.sleep(2.0)
        finally:
            second_code = _stop(second, second_handle, log_path=second_log)

        assert second_code == 0, _log_text(second_log)
        assert len(resumed) == 2, (
            "the restarted relay must publish the pending row it finds; "
            f"the topic holds {len(resumed)} record(s)"
        )

    assert len(published) == 1, (
        f"the pending row must be published once; found {len(published)} record(s)"
    )

    payload = json.loads(published[0].value())
    assert payload["event_id"] == event_id

    after_restart = _drain(topic_set.main, 3, window_s=6.0)
    assert len(after_restart) == 2, (
        "each pending row must be published once, and a restart must not "
        f"republish a published one; the topic holds {len(after_restart)} record(s)"
    )
    assert _outbox_status(postgres_url, event_id) == "published"


def test_a_wrong_topic_name_exits_2_for_every_runtime(
    postgres_url: str, topics: Any
) -> None:
    """A misspelled topic is a configuration error, not a silent idle process."""
    from sqlalchemy.orm import Session

    from ai_eval_platform.storage.repositories import OutboxEventRepository

    topic_set = topics()
    missing = f"topic-that-does-not-exist-{unique_token()}"

    def _run(module: str, overrides: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", module],
            cwd=str(REPO_ROOT),
            env=_child_environment(
                postgres_url,
                topic_set,
                group_id=f"e2e-wrong-{unique_token()}",
                overrides={
                    "KAFKA_TOPIC_CHECK_TIMEOUT_SECONDS": "3",
                    "AI_EVAL_OUTBOX_RELAY": "1",
                    **overrides,
                },
            ),
            capture_output=True,
            text=True,
            timeout=STARTUP_DEADLINE_S,
        )

    consumer = _run(CONSUMER_MODULE, {"KAFKA_INPUT_TOPIC": missing})

    assert consumer.returncode == 2, (
        "a missing input topic must exit 2, not 0 or 1; "
        f"stderr: {consumer.stderr.strip()}"
    )
    assert missing in consumer.stderr

    retry = _run(RETRY_MODULE, {"KAFKA_RETRY_TOPIC": missing})

    assert retry.returncode == 2, (
        "a missing retry topic must exit 2, not 0 or 1; "
        f"stderr: {retry.stderr.strip()}"
    )
    assert missing in retry.stderr

    event_id = f"evt-wrong-topic-{unique_token()}"

    with _engine(postgres_url) as engine, Session(engine) as session:
        OutboxEventRepository(session).enqueue(
            event_id=event_id,
            aggregate_type="evaluation_run",
            aggregate_id="run-1",
            topic=missing,
            message_key="run-1",
            payload=json.loads(_valid_event_bytes(event_id=event_id)),
        )
        session.commit()

    relay = _run(RELAY_MODULE, {})

    assert relay.returncode == 2, (
        "a pending row whose topic does not exist must exit 2, not 0 or 1; "
        f"stderr: {relay.stderr.strip()}"
    )
    assert missing in relay.stderr
