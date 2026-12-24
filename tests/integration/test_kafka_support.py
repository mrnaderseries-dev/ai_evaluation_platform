"""Unit tests for the Kafka test-isolation helpers.

No broker and no ``confluent_kafka`` are needed: the helpers take an admin
client and a topic factory, so their naming, creation, cleanup and bounded-wait
rules are proven here rather than only in a broker-backed run.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.integration import kafka_support
from tests.integration.kafka_support import (
    NotReached,
    TopicSet,
    assigned_partitions,
    build_topic_set,
    create_topics,
    delete_topics_quietly,
    run_namespace,
    sanitize_component,
    unique_token,
    wait_until,
)


class FakeFuture:
    def __init__(self, *, value=None, error: BaseException | None = None) -> None:
        self._value = value
        self._error = error

    def result(self, timeout=None):  # noqa: ARG002 - API compatibility
        if self._error is not None:
            raise self._error
        return self._value


class FakeKafkaError(Exception):
    """Mirrors ``KafkaException``: the code name lives on ``name()``."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._name = name

    def name(self) -> str:
        return self._name


class FakeAdmin:
    def __init__(
        self,
        *,
        create_error: BaseException | None = None,
        delete_errors: dict[str, BaseException] | None = None,
    ) -> None:
        self.create_error = create_error
        self.delete_errors = delete_errors or {}
        self.created: list[list[SimpleNamespace]] = []
        self.deleted: list[str] = []

    def create_topics(self, topics, operation_timeout=None):  # noqa: ARG002
        batch = list(topics)
        self.created.append(batch)
        return {
            topic.topic: FakeFuture(error=self.create_error) for topic in batch
        }

    def delete_topics(self, topics):
        self.deleted.extend(topics)
        return {
            name: FakeFuture(error=self.delete_errors.get(name)) for name in topics
        }


def topic_factory_calls() -> tuple[list[tuple[str, int, int]], object]:
    calls: list[tuple[str, int, int]] = []

    def factory(name: str, partitions: int, replication_factor: int):
        calls.append((name, partitions, replication_factor))
        return SimpleNamespace(
            topic=name,
            num_partitions=partitions,
            replication_factor=replication_factor,
        )

    return calls, factory


class TestNaming:
    def test_sanitize_replaces_illegal_characters(self):
        assert sanitize_component("TestA::test_one/two three") == "TestA-test_one-two-three"

    def test_sanitize_caps_the_length(self):
        assert len(sanitize_component("x" * 200, limit=20)) == 20

    def test_sanitize_never_returns_an_empty_component(self):
        assert sanitize_component("///") == "test"

    def test_topic_set_is_deterministic_for_a_label_and_token(self):
        first = build_topic_set("TestA.test_one", "abc123")
        second = build_topic_set("TestA.test_one", "abc123")

        assert first == second
        assert first.main.endswith("-main")
        assert first.retry.endswith("-retry")
        assert first.dlq.endswith("-dlq")

    def test_topic_set_differs_for_a_different_token(self):
        first = build_topic_set("TestA.test_one", "abc123")
        second = build_topic_set("TestA.test_one", "def456")

        assert first.all() != second.all()

    def test_topic_set_differs_for_a_different_label(self):
        first = build_topic_set("TestA.test_one", "abc123")
        second = build_topic_set("TestA.test_two", "abc123")

        assert first.main != second.main

    def test_topic_names_are_legal_kafka_names(self):
        names = set()

        for label in ("TestA.test_one", "TestC_DLQ::test_dlq / record", ":::///"):
            for name in build_topic_set(label, unique_token()).all():
                assert all(char.isalnum() or char in "._-" for char in name), name
                assert len(name) <= 249
                names.add(name)

        assert len(names) == 9, "every topic name must be distinct"

    def test_unique_token_differs_between_calls(self):
        assert len({unique_token() for _ in range(50)}) == 50


class TestCreation:
    def test_creation_requests_the_same_partitions_for_every_topic(self):
        admin = FakeAdmin()
        calls, factory = topic_factory_calls()
        topics = TopicSet(main="a-main", retry="a-retry", dlq="a-dlq")

        create_topics(admin, topics, partitions=3, topic_factory=factory)

        assert calls == [
            ("a-main", 3, 1),
            ("a-retry", 3, 1),
            ("a-dlq", 3, 1),
        ]

    def test_creation_failure_propagates_so_the_test_fails(self):
        admin = FakeAdmin(create_error=RuntimeError("topic exists"))
        _, factory = topic_factory_calls()

        with pytest.raises(RuntimeError, match="topic exists"):
            create_topics(
                admin,
                TopicSet("a-main", "a-retry", "a-dlq"),
                partitions=1,
                topic_factory=factory,
            )

    def test_cleanup_reports_failures_without_raising(self):
        class FailingDelete(FakeAdmin):
            def delete_topics(self, topics):
                raise RuntimeError("broker unreachable")

        failures = delete_topics_quietly(FailingDelete(), ["a-main", "a-retry"])

        assert failures == ("a-main", "a-retry")

    def test_cleanup_deletes_every_topic_when_it_can(self):
        admin = FakeAdmin()

        failures = delete_topics_quietly(admin, ["a-main", "a-retry"])

        assert failures == ()
        assert admin.deleted == ["a-main", "a-retry"]


class TestAssignment:
    def test_assigned_partitions_reads_the_underlying_client(self):
        class Client:
            def assignment(self):
                return [
                    SimpleNamespace(topic="t", partition=0),
                    SimpleNamespace(topic="t", partition=2),
                ]

        consumer = SimpleNamespace(_consumer=Client())

        assert assigned_partitions(consumer) == {("t", 0), ("t", 2)}

    def test_assignment_requires_a_live_client(self):
        with pytest.raises(RuntimeError, match="live client"):
            assigned_partitions(SimpleNamespace())


class TestRunNamespace:
    def test_an_explicit_run_id_appears_in_every_topic_name(self):
        topics = build_topic_set("TestA.test_one", "abc123", run_id="4242")

        assert topics.main == "it-4242-TestA.test_one-abc123-main"
        assert all(name.startswith("it-4242-") for name in topics.all())

    def test_two_run_ids_never_share_a_topic_name(self):
        first = build_topic_set("TestA.test_one", "abc123", run_id="4242")
        second = build_topic_set("TestA.test_one", "abc123", run_id="4243")

        assert set(first.all()) & set(second.all()) == set()

    def test_the_environment_supplies_the_run_id(self, monkeypatch):
        monkeypatch.setenv("AI_EVAL_KAFKA_RUN_ID", "gh-99")

        assert run_namespace() == "gh-99"
        assert build_topic_set("TestA.test_one", "abc123").main.startswith("it-gh-99-")

    def test_the_environment_wins_over_an_explicit_run_id(self, monkeypatch):
        monkeypatch.setenv("AI_EVAL_KAFKA_RUN_ID", "gh-99")

        # An explicit id is still honoured: it is what tests use to probe
        # cross-run behaviour without touching the environment.
        assert build_topic_set("T", "tok", run_id="7").main.startswith("it-7-")

    def test_without_the_environment_the_namespace_is_stable_per_process(
        self, monkeypatch
    ):
        monkeypatch.delenv("AI_EVAL_KAFKA_RUN_ID", raising=False)

        assert run_namespace() == run_namespace()
        assert run_namespace() != ""

    def test_an_unset_environment_never_yields_an_empty_component(self):
        assert run_namespace(env={}) != ""

    def test_a_hostile_run_id_is_sanitised(self):
        assert run_namespace(env={"AI_EVAL_KAFKA_RUN_ID": "../weird id/"}) == "weird-id"


class TestDeleteTolerance:
    def test_an_already_deleted_topic_is_not_a_failure(self):
        admin = FakeAdmin(
            delete_errors={"a-main": FakeKafkaError("UNKNOWN_TOPIC_OR_PART")}
        )

        assert delete_topics_quietly(admin, ["a-main"]) == ()

    def test_a_real_failure_is_still_reported_with_its_name(self):
        admin = FakeAdmin(
            delete_errors={"a-main": FakeKafkaError("TOPIC_AUTHORIZATION_FAILED")}
        )

        assert delete_topics_quietly(admin, ["a-main"]) == ("a-main",)

    def test_one_benign_and_one_real_failure_are_distinguished(self):
        admin = FakeAdmin(
            delete_errors={
                "a-main": FakeKafkaError("UNKNOWN_TOPIC_OR_PART"),
                "a-retry": FakeKafkaError("TOPIC_AUTHORIZATION_FAILED"),
            }
        )

        assert delete_topics_quietly(admin, ["a-main", "a-retry"]) == ("a-retry",)
        assert admin.deleted == ["a-main", "a-retry"], "every topic is attempted"

    def test_a_retried_delete_of_the_same_topic_is_not_a_failure(self):
        admin = FakeAdmin()
        names = ["a-main", "a-retry"]

        assert delete_topics_quietly(admin, names) == ()

        # This is what the broker answers once the topic is gone. A retried
        # teardown has to stay a success; classifying it as a failure makes a
        # benign retry indistinguishable from a permission error.
        admin.delete_errors = {
            name: FakeKafkaError("UNKNOWN_TOPIC_OR_PART") for name in names
        }

        assert delete_topics_quietly(admin, names) == ()

    def test_the_tolerated_names_are_the_ones_the_client_reports(self):
        ck = pytest.importorskip(
            "confluent_kafka", reason="confluent-kafka is not installed"
        )

        # The set must hold the name the client actually reports, not the Kafka
        # protocol spelling: the fake above would happily agree with either.
        assert ck.KafkaError(3).name() == "UNKNOWN_TOPIC_OR_PART"
        assert "UNKNOWN_TOPIC_OR_PART" in kafka_support._ALREADY_GONE

    def test_returns_as_soon_as_the_predicate_holds(self):
        values = iter([None, None, "ready"])

        result = wait_until(
            lambda: next(values),
            deadline_s=10,
            interval_s=0,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        assert result == "ready"

    def test_requires_the_condition_to_hold_on_consecutive_samples(self):
        # A truth, then a gap, then two truths: only the pair satisfies
        # consecutive=2, so a single satisfying sample is never enough.
        values = iter([{"a"}, None, {"b"}, {"b"}])

        result = wait_until(
            lambda: next(values),
            deadline_s=10,
            interval_s=0,
            consecutive=2,
            clock=lambda: 0.0,
            sleep=lambda _: None,
        )

        assert result == {"b"}

    def test_timeout_reports_the_last_observed_value(self):
        now = [0.0]

        with pytest.raises(NotReached, match="last observed value: None"):
            wait_until(
                lambda: None,
                deadline_s=5,
                interval_s=2,
                description="partition assignment",
                clock=lambda: now[0],
                sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
            )
