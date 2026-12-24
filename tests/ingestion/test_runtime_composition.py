"""The messaging builders validate configuration before acquiring resources.

A missing or unusable setting must stop the process with exit ``2`` and an
error that names variables only. A reachability problem is different: it is
retried within a bounded budget, and the process then exits non-zero.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.entrypoints.composition import (
    RuntimeConfigurationError,
    build_event_consumer,
    build_retry_consumer,
)
from ai_eval_platform.infrastructure.kafka.config import KafkaSettings


def make_settings() -> KafkaSettings:
    return KafkaSettings(
        bootstrap_servers="127.0.0.1:9092",
        group_id="group",
        input_topic="ai.events",
        dlq_topic="ai.events.dlq",
        retry_topic="ai.events.retry",
    )


@pytest.mark.parametrize("builder", [build_event_consumer, build_retry_consumer])
def test_builders_require_database_url(builder, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(RuntimeConfigurationError) as excinfo:
        builder(make_settings())

    assert "DATABASE_URL" in str(excinfo.value)


@pytest.mark.parametrize("builder", [build_event_consumer, build_retry_consumer])
def test_builders_reject_a_non_postgres_url(builder, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///:memory:")

    with pytest.raises(RuntimeConfigurationError) as excinfo:
        builder(make_settings())

    assert "DATABASE_URL" in str(excinfo.value)


def test_console_scripts_exit_2_without_configuration(monkeypatch, capsys):
    for name in (
        "DATABASE_URL",
        "KAFKA_BOOTSTRAP_SERVERS",
        "KAFKA_GROUP_ID",
        "KAFKA_INPUT_TOPIC",
        "KAFKA_DLQ_TOPIC",
        "KAFKA_RETRY_TOPIC",
    ):
        monkeypatch.delenv(name, raising=False)

    from ai_eval_platform.entrypoints import (
        kafka_consumer,
        kafka_retry_consumer,
        outbox_relay,
    )

    assert kafka_consumer.main([]) == 2
    assert kafka_retry_consumer.main([]) == 2
    assert outbox_relay.main([]) == 2

    stderr = capsys.readouterr().err

    assert "KAFKA_BOOTSTRAP_SERVERS" in stderr
    assert "DATABASE_URL" in stderr
