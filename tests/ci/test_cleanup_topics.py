"""Unit tests for the run-scoped Kafka topic cleanup.

No broker and no ``confluent_kafka``: the cleanup takes an admin client, so its
selection, tolerance and failure rules are provable here. The broker-backed
behaviour (does the broker actually delete) is only proven by a CI run, and this
module never claims otherwise.

Prefixes follow the real shape ``it-<run id>-``; the minimum length guard means
a short id still yields at least eight characters, so the fixtures use a
realistic run id rather than "42".
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tools.ci import cleanup_topics

RUN_PREFIX = "it-42424-"


class FakeFuture:
    def __init__(self, *, error: BaseException | None = None) -> None:
        self._error = error

    def result(self, timeout=None):  # noqa: ARG002 - API compatibility
        if self._error is not None:
            raise self._error
        return None


class FakeKafkaError(Exception):
    """Mirrors ``KafkaException``: the code name is exposed as ``name()``."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self._name = name

    def name(self) -> str:
        return self._name


class FakeAdmin:
    def __init__(
        self,
        topics: list[str],
        *,
        errors: dict[str, BaseException] | None = None,
        list_error: BaseException | None = None,
        removes_on_error: bool = False,
    ) -> None:
        self.topics = {name: SimpleNamespace(topic=name) for name in topics}
        self.errors = errors or {}
        self.list_error = list_error
        self.removes_on_error = removes_on_error
        self.deleted: list[str] = []

    def list_topics(self, timeout=None):  # noqa: ARG002 - API compatibility
        if self.list_error is not None:
            raise self.list_error
        return SimpleNamespace(topics=self.topics)

    def delete_topics(self, names):
        """Model a broker: an accepted delete removes the topic from metadata.

        ``removes_on_error`` covers the "already gone" answer, where the delete
        reports an error precisely because there is nothing left to delete.
        """
        futures = {}

        for name in names:
            self.deleted.append(name)
            error = self.errors.get(name)
            futures[name] = FakeFuture(error=error)

            if error is None or self.removes_on_error:
                self.topics.pop(name, None)

        return futures


class LaggingBrokerAdmin(FakeAdmin):
    """A broker that accepts a delete but lists the topic one poll longer.

    A resolved ``DeleteTopics`` future means the controller accepted the
    request, not that metadata already reflects it. That window is the one the
    verification step has to ride out instead of reporting as a failure.
    """

    def __init__(self, topics: list[str], *, lag_polls: int = 1) -> None:
        super().__init__(topics)
        self.lag_polls = lag_polls
        self.rejections = 0

    def list_topics(self, timeout=None):  # noqa: ARG002 - API compatibility
        if self.lag_polls > 0 and self.deleted:
            self.lag_polls -= 1
            return SimpleNamespace(topics=dict(self.topics))

        for name in self.deleted:
            self.topics.pop(name, None)

        return SimpleNamespace(topics=self.topics)

    def delete_topics(self, names):
        futures = {}

        for name in names:
            if name in self.topics:
                self.deleted.append(name)
                futures[name] = FakeFuture()
            else:
                self.rejections += 1
                futures[name] = FakeFuture(
                    error=FakeKafkaError("UNKNOWN_TOPIC_OR_PART")
                )

        return futures


class TestPrefix:
    def test_an_empty_prefix_is_refused(self):
        with pytest.raises(cleanup_topics.PrefixError):
            cleanup_topics.validate_prefix("   ")

    def test_a_broad_prefix_is_refused(self):
        with pytest.raises(cleanup_topics.PrefixError, match="too broad"):
            cleanup_topics.validate_prefix("it-")

    def test_a_run_scoped_prefix_is_accepted(self):
        assert cleanup_topics.validate_prefix(RUN_PREFIX) == RUN_PREFIX


class TestSelection:
    def test_only_the_exact_prefix_is_selected(self):
        names = [
            f"{RUN_PREFIX}TestA-main-ab",
            "it-43434-TestA-main-ab",
            # Run 424240's topics must not be swept by run 42424: the prefix
            # carries the trailing dash, so a longer id cannot match it.
            "it-424240-TestA-main-ab",
            "shared.infrastructure.topic",
        ]

        assert cleanup_topics.select_topics(names, RUN_PREFIX) == [
            f"{RUN_PREFIX}TestA-main-ab"
        ]

    def test_nothing_matching_is_success(self):
        admin = FakeAdmin(["it-43434-other-main-ab"])

        assert cleanup_topics.run(admin, RUN_PREFIX) == 0
        assert admin.deleted == []

    def test_another_run_is_never_deleted(self):
        admin = FakeAdmin(
            [
                f"{RUN_PREFIX}TestA-main-ab",
                f"{RUN_PREFIX}TestC-dlq-cd",
                "it-43434-TestA-main-ab",
                "it_ci_probe",
            ]
        )

        assert cleanup_topics.run(admin, RUN_PREFIX) == 0
        assert sorted(admin.deleted) == [
            f"{RUN_PREFIX}TestA-main-ab",
            f"{RUN_PREFIX}TestC-dlq-cd",
        ]


class TestDeletion:
    def test_an_already_deleted_topic_is_not_a_failure(self):
        name = f"{RUN_PREFIX}x-main-ab"
        admin = FakeAdmin([name], removes_on_error=True)
        admin.errors[name] = FakeKafkaError("UNKNOWN_TOPIC_OR_PART")

        assert cleanup_topics.run(admin, RUN_PREFIX) == 0

    def test_a_real_failure_is_reported_with_the_topic_name(self, capsys):
        broken = f"{RUN_PREFIX}x-main-ab"
        healthy = f"{RUN_PREFIX}x-dlq-ab"
        admin = FakeAdmin([broken, healthy])
        admin.errors[broken] = FakeKafkaError("TOPIC_AUTHORIZATION_FAILED")

        assert cleanup_topics.run(admin, RUN_PREFIX) == 1

        out = capsys.readouterr().out
        assert broken in out
        assert "TOPIC_AUTHORIZATION_FAILED" in out
        assert f"deleted {healthy}" in out, "one failure must not stop the rest"

    def test_an_unlistable_broker_is_not_reported_as_clean(self, capsys):
        admin = FakeAdmin([], list_error=RuntimeError("connection refused"))

        assert cleanup_topics.run(admin, RUN_PREFIX) == 1
        assert "could not list topics" in capsys.readouterr().out

    def test_one_topic_without_a_future_is_a_failure(self):
        class NoFuture(FakeAdmin):
            def delete_topics(self, names):
                return {}

        assert cleanup_topics.run(NoFuture([f"{RUN_PREFIX}x-main-ab"]), RUN_PREFIX) == 1


class TestIdempotency:
    def test_a_deletion_that_lags_in_metadata_is_confirmed_not_failed(self):
        admin = LaggingBrokerAdmin([f"{RUN_PREFIX}a-main", f"{RUN_PREFIX}a-dlq"])

        # Both deletions were accepted, but metadata lists them once more: that
        # window is ridden out, not reported as a failure.
        assert (
            cleanup_topics.run(
                admin,
                RUN_PREFIX,
                verify_timeout_s=30,
                interval_s=0,
                sleep=lambda _: None,
            )
            == 0
        )
        assert sorted(admin.deleted) == [f"{RUN_PREFIX}a-dlq", f"{RUN_PREFIX}a-main"]

        # Nothing is left, so the same cleanup again is a no-op success rather
        # than a failure for topics that are already gone.
        assert cleanup_topics.run(admin, RUN_PREFIX) == 0
        assert admin.rejections == 0

    def test_the_tolerated_names_are_the_ones_the_client_reports(self):
        ck = pytest.importorskip(
            "confluent_kafka", reason="confluent-kafka is not installed"
        )

        # The fakes above would agree with any spelling; the real client is the
        # only authority for what ``error_name`` will actually return.
        assert ck.KafkaError(3).name() == "UNKNOWN_TOPIC_OR_PART"
        assert "UNKNOWN_TOPIC_OR_PART" in cleanup_topics._ALREADY_GONE


class TestVerification:
    """A delete that was merely accepted must not be reported as a cleanup."""

    def test_a_topic_that_survives_its_deletion_fails_the_step(self, capsys):
        class StickyAdmin(FakeAdmin):
            def delete_topics(self, names):
                self.deleted.extend(names)
                return {name: FakeFuture() for name in names}

        name = f"{RUN_PREFIX}x-main-ab"
        admin = StickyAdmin([name])

        assert (
            cleanup_topics.run(
                admin, RUN_PREFIX, verify_timeout_s=0, sleep=lambda _: None
            )
            == 1
        )

        out = capsys.readouterr().out
        assert name in out
        assert "still present" in out

    def test_a_listing_failure_during_verification_is_reported_separately(self, capsys):
        class GoesDownAfterDelete(FakeAdmin):
            def __init__(self, topics):
                super().__init__(topics)
                self.calls = 0

            def list_topics(self, timeout=None):  # noqa: ARG002
                self.calls += 1

                if self.calls == 1:
                    return SimpleNamespace(topics=self.topics)

                raise RuntimeError("connection reset")

            def delete_topics(self, names):
                self.deleted.extend(names)
                return {name: FakeFuture() for name in names}

        admin = GoesDownAfterDelete([f"{RUN_PREFIX}x-main-ab"])

        assert (
            cleanup_topics.run(
                admin, RUN_PREFIX, verify_timeout_s=0, sleep=lambda _: None
            )
            == 1
        )
        assert "could not confirm deletion" in capsys.readouterr().out


class TestInvocation:
    def test_a_broad_prefix_exits_two_without_needing_the_client(self):
        assert cleanup_topics.main(["--bootstrap", "127.0.0.1:9092", "--prefix", "it-"]) == 2

    def test_a_missing_prefix_is_a_usage_error(self):
        with pytest.raises(SystemExit) as excinfo:
            cleanup_topics.main(["--bootstrap", "127.0.0.1:9092"])

        assert excinfo.value.code == 2
