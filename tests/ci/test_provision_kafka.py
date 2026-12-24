"""Tests for broker readiness and topic provisioning.

The rules that matter are about failure classification, so they are proven with
a fake admin client and a fake clock: a transient error retries, a permanent
error does not, a deadline eventually fails, and an existing topic with the
wrong shape fails while naming the topic and the mismatch.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tools.ci.provision_kafka import (
    ProvisionError,
    ensure_topic,
    error_name,
    topic_shape,
    wait_for_metadata,
)


class FakeKafkaError(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._name = name

    def name(self) -> str:
        return self._name


class FakeKafkaException(Exception):
    """Mirrors confluent_kafka.KafkaException: the error rides in args[0]."""

    def __init__(self, name: str) -> None:
        super().__init__(FakeKafkaError(name))


class FakeFuture:
    def __init__(self, *, value=None, error: BaseException | None = None) -> None:
        self._value = value
        self._error = error

    def result(self, timeout=None):  # noqa: ARG002
        if self._error is not None:
            raise self._error
        return self._value


class FakeAdmin:
    def __init__(
        self,
        *,
        create_errors: list[BaseException | None] | None = None,
        describe_partitions: int = 3,
        describe_replicas: int = 1,
        metadata_errors: list[BaseException | None] | None = None,
        brokers: dict | None = None,
    ) -> None:
        self.create_errors = list(create_errors or [])
        self.describe_partitions = describe_partitions
        self.describe_replicas = describe_replicas
        self.metadata_errors = list(metadata_errors or [])
        self.brokers = {0: "broker"} if brokers is None else brokers
        self.create_calls: list[list] = []
        self.describe_calls: list[list[str]] = []
        self.metadata_calls = 0

    def create_topics(self, topics, operation_timeout=None):  # noqa: ARG002
        batch = list(topics)
        self.create_calls.append(batch)
        error = self.create_errors.pop(0) if self.create_errors else None
        return {topic.topic: FakeFuture(error=error) for topic in batch}

    def describe_topics(self, topics):
        self.describe_calls.append(list(topics))
        partitions = [
            SimpleNamespace(replicas=list(range(self.describe_replicas)))
            for _ in range(self.describe_partitions)
        ]
        described = [SimpleNamespace(partitions=partitions)]
        return {name: FakeFuture(value=described) for name in topics}

    def list_topics(self, timeout=None):  # noqa: ARG002
        self.metadata_calls += 1
        error = self.metadata_errors.pop(0) if self.metadata_errors else None

        if error is not None:
            raise error

        return SimpleNamespace(brokers=self.brokers)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def topic_factory(calls: list[tuple[str, int, int]]):
    def factory(name: str, partitions: int, replication_factor: int):
        calls.append((name, partitions, replication_factor))
        return SimpleNamespace(
            topic=name,
            num_partitions=partitions,
            replication_factor=replication_factor,
        )

    return factory


def ensure(admin: FakeAdmin, clock: FakeClock, **overrides):
    defaults = dict(
        partitions=3,
        replication_factor=1,
        deadline_s=6.0,
        interval_s=2.0,
        clock=clock.clock,
        sleep=clock.sleep,
        topic_factory=topic_factory([]),
    )
    defaults.update(overrides)
    return ensure_topic(admin, "it_probe", **defaults)


class TestErrorClassification:
    def test_reads_the_error_name_from_a_kafka_exception(self):
        assert error_name(FakeKafkaException("NOT_CONTROLLER")) == "NOT_CONTROLLER"

    def test_reads_the_error_name_from_any_object_with_name(self):
        assert error_name(FakeKafkaError("INVALID_PARTITIONS")) == "INVALID_PARTITIONS"

    def test_returns_none_for_an_unclassifiable_exception(self):
        assert error_name(RuntimeError("something else")) is None


class TestEnsureTopic:
    def test_creates_the_topic_with_the_requested_shape(self):
        admin, clock = FakeAdmin(), FakeClock()
        calls: list[tuple[str, int, int]] = []

        shape = ensure(admin, clock, topic_factory=topic_factory(calls))

        assert shape.created is True
        assert (shape.partitions, shape.replication_factor) == (3, 1)
        assert calls == [("it_probe", 3, 1)]
        assert clock.sleeps == []

    def test_a_transient_error_is_retried(self):
        admin = FakeAdmin(create_errors=[FakeKafkaException("NOT_CONTROLLER"), None])
        clock = FakeClock()

        shape = ensure(admin, clock)

        assert shape.created is True
        assert len(admin.create_calls) == 2
        assert clock.sleeps == [2.0]

    def test_a_permanent_error_fails_immediately(self):
        admin = FakeAdmin(create_errors=[FakeKafkaException("INVALID_PARTITIONS")])
        clock = FakeClock()

        with pytest.raises(ProvisionError, match="INVALID_PARTITIONS"):
            ensure(admin, clock)

        assert len(admin.create_calls) == 1
        assert clock.sleeps == []

    def test_an_unclassified_error_is_not_retried(self):
        admin = FakeAdmin(create_errors=[FakeKafkaException("SOMETHING_UNEXPECTED")])
        clock = FakeClock()

        with pytest.raises(ProvisionError, match="unclassified"):
            ensure(admin, clock)

        assert len(admin.create_calls) == 1

    def test_a_transient_error_gives_up_at_the_deadline(self):
        admin = FakeAdmin(
            create_errors=[FakeKafkaException("NOT_CONTROLLER") for _ in range(10)]
        )
        clock = FakeClock()

        with pytest.raises(ProvisionError, match="within 6s"):
            ensure(admin, clock)

        # Attempts at t=0, 2, 4 and 6; the sleep that would pass the deadline
        # ends the loop instead of starting another attempt.
        assert len(admin.create_calls) == 4
        assert clock.now >= 6.0

    def test_an_existing_topic_with_the_expected_shape_is_accepted(self):
        admin = FakeAdmin(create_errors=[FakeKafkaException("TOPIC_ALREADY_EXISTS")])
        clock = FakeClock()

        shape = ensure(admin, clock)

        assert shape.created is False
        assert (shape.partitions, shape.replication_factor) == (3, 1)
        assert admin.describe_calls == [["it_probe"]]

    def test_an_existing_topic_with_wrong_partitions_fails_with_both_numbers(self):
        admin = FakeAdmin(
            create_errors=[FakeKafkaException("TOPIC_ALREADY_EXISTS")],
            describe_partitions=2,
        )
        clock = FakeClock()

        with pytest.raises(ProvisionError) as excinfo:
            ensure(admin, clock)

        message = str(excinfo.value)
        assert "it_probe" in message
        assert "2 partition" in message
        assert "expected 3" in message

    def test_an_existing_topic_with_wrong_replication_factor_fails(self):
        admin = FakeAdmin(
            create_errors=[FakeKafkaException("TOPIC_ALREADY_EXISTS")],
            describe_replicas=3,
        )
        clock = FakeClock()

        with pytest.raises(ProvisionError, match="replication factor"):
            ensure(admin, clock)


class TestTopicShape:
    def test_reports_partitions_and_replication_factor(self):
        shape = topic_shape(FakeAdmin(describe_partitions=4, describe_replicas=2), "t")

        assert (shape.partitions, shape.replication_factor) == (4, 2)
        assert shape.created is False

    def test_a_topic_with_no_partitions_is_an_error(self):
        with pytest.raises(ProvisionError, match="no partitions"):
            topic_shape(FakeAdmin(describe_partitions=0), "t")

    def test_a_topic_with_no_replicas_is_an_error(self):
        with pytest.raises(ProvisionError, match="no replicas"):
            topic_shape(FakeAdmin(describe_partitions=2, describe_replicas=0), "t")


class TestWaitForMetadata:
    def test_returns_once_the_broker_answers(self):
        admin = FakeAdmin(metadata_errors=[FakeKafkaException("TRANSPORT"), None])
        clock = FakeClock()

        wait_for_metadata(admin, deadline_s=10, clock=clock.clock, sleep=clock.sleep)

        assert admin.metadata_calls == 2
        assert clock.sleeps == [2.0]

    def test_times_out_with_the_last_error(self):
        admin = FakeAdmin(
            metadata_errors=[FakeKafkaException("TRANSPORT") for _ in range(10)]
        )
        clock = FakeClock()

        with pytest.raises(ProvisionError, match="did not answer metadata within 10s"):
            wait_for_metadata(
                admin, deadline_s=10, clock=clock.clock, sleep=clock.sleep
            )

    def test_a_broker_with_no_live_brokers_is_not_ready(self):
        admin = FakeAdmin(brokers={})
        clock = FakeClock()

        with pytest.raises(ProvisionError, match="no live brokers"):
            wait_for_metadata(admin, deadline_s=10, clock=clock.clock, sleep=clock.sleep)
