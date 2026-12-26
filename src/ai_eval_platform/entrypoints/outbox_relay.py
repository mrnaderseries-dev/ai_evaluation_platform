"""Outbox relay runtime entry point.

Builds only the relay dependency tree: an ORM session factory, a
delivery-confirmed producer registered with the dispatcher, and the relay loop.
The process must never construct an HTTP server or a Kafka consumer.

Publication is at-least-once, not exactly-once. A crash after the broker
confirms a record and before the row is marked ``published`` publishes that
record again on restart; consumers deduplicate on ``event_id``.

Shutdown contract: SIGTERM/SIGINT/SIGBREAK stop the loop, the item already in
flight finishes, and ``stop_bounded`` is bounded by
``SHUTDOWN_DEADLINE_SECONDS``. Rows that were not started stay pending.

Exit codes: ``0`` clean shutdown, ``2`` configuration error, ``1`` runtime
failure.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from ai_eval_platform.infrastructure.kafka.topics import missing_topics

logger = logging.getLogger(__name__)

SHUTDOWN_DEADLINE_SECONDS = 5.0
POLL_INTERVAL_SECONDS = 0.1
TOPIC_CHECK_INTERVAL_SECONDS = 5.0

_shutdown = False


def _signal_handler(signum: int, frame: Any) -> None:
    global _shutdown
    _shutdown = True


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ai-eval-platform-outbox-relay",
        description="Publish pending outbox records to Kafka.",
    )
    parser.add_argument(
        "--health",
        action="store_true",
        help="Check configuration, then exit.",
    )
    return parser.parse_args(argv)


@dataclass
class _Database:
    scope: Any
    engine: Any

    def dispose(self) -> None:
        self.engine.dispose()


def _database(database_url: str) -> _Database:
    from sqlalchemy.orm import sessionmaker

    from ai_eval_platform.infrastructure.postgres import (
        create_engine_for_postgres,
    )
    from ai_eval_platform.infrastructure.sqlite import create_engine_for_sqlite

    if database_url.startswith("sqlite"):
        engine = create_engine_for_sqlite(database_url)
    else:
        engine = create_engine_for_postgres(database_url)

    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )

    @contextmanager
    def scope():
        session = factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return _Database(scope=scope, engine=engine)


def _check_relay_topics(relay: Any, producer: Any, settings: Any, monitor: Any) -> None:
    """Bounded mid-run check of the topics pending rows still need."""
    pending = relay.pending_topics()

    if not pending:
        monitor.record_available()
        return

    try:
        available = producer.topic_names(settings.topic_check_timeout_seconds)
    except Exception:  # noqa: BLE001 - an unreadable broker counts as unavailable
        monitor.record_unavailable(pending)
        return

    missing = missing_topics(available, pending)

    if missing:
        monitor.record_unavailable(missing)
    else:
        monitor.record_available()


def main(argv: list[str] | None = None) -> int:
    """Console script entry point. Returns 0 on a clean, bounded shutdown."""
    global _shutdown
    _shutdown = False

    import signal

    from ai_eval_platform.entrypoints.composition import (
        RuntimeUnavailableError,
        probe_engine,
    )
    from ai_eval_platform.infrastructure.config import (
        RuntimeConfigurationError,
        load_settings,
    )
    from ai_eval_platform.infrastructure.kafka import (
        ConfluentProducer,
        KafkaConfigurationError,
        KafkaUnavailableError,
        load_settings as load_kafka_settings,
    )
    from ai_eval_platform.infrastructure.kafka.topics import (
        KafkaTopicUnavailableError,
        TopicAvailabilityMonitor,
        require_topics,
    )
    from ai_eval_platform.observability.logging import setup_logging
    from ai_eval_platform.observability.metrics import (
        register_database_gauges,
        start_metrics_server,
    )
    from ai_eval_platform.observability.tracing import configure_tracing
    from ai_eval_platform.ingestion.outbox import (
        OutboxRelay,
        build_relay_dispatcher,
        register_outbox_producer_factory,
        relay_enabled_from_environment,
    )

    arguments = _parse_args(argv)

    if arguments.health:
        from ai_eval_platform.entrypoints.health import run_one

        return run_one("outbox-relay")

    signal.signal(signal.SIGTERM, _signal_handler)
    signal.signal(signal.SIGINT, _signal_handler)

    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _signal_handler)

    setup_logging("outbox-relay")
    configure_tracing("ai-eval-platform-outbox-relay")
    start_metrics_server(component="outbox-relay")

    try:
        settings = load_settings(require_database=True)
    except RuntimeConfigurationError as exc:
        print(
            f"ai-eval-platform-outbox-relay: configuration error: {exc}",
            file=sys.stderr,
        )
        return 2

    if not relay_enabled_from_environment():
        print(
            "ai-eval-platform-outbox-relay: AI_EVAL_OUTBOX_RELAY is not set; "
            "nothing to do.",
            file=sys.stderr,
        )
        return 2

    try:
        kafka_settings = load_kafka_settings()
    except KafkaConfigurationError as exc:
        print(
            f"ai-eval-platform-outbox-relay: configuration error: {exc}",
            file=sys.stderr,
        )
        return 2

    database: _Database | None = None
    producer: ConfluentProducer | None = None
    relay: OutboxRelay | None = None

    try:
        database = _database(settings.database_url)
        probe_engine(database.engine)
        register_database_gauges(database.scope)

        producer = ConfluentProducer(kafka_settings)
        producer.probe()

        register_outbox_producer_factory(lambda: producer)

        dispatcher = build_relay_dispatcher(database.scope)
        relay = OutboxRelay(
            dispatcher,
            interval_seconds=settings.outbox_relay_interval_seconds,
        )

        owed_topics = dispatcher.pending_topics()

        if owed_topics:
            require_topics(
                producer.topic_names,
                owed_topics,
                timeout_s=kafka_settings.topic_check_timeout_seconds,
            )
    except (
        RuntimeConfigurationError,
        KafkaConfigurationError,
        KafkaUnavailableError,
    ) as exc:
        if producer is not None:
            producer.close()

        if database is not None:
            database.dispose()

        print(
            f"ai-eval-platform-outbox-relay: configuration error: {exc}",
            file=sys.stderr,
        )
        return 2
    except RuntimeUnavailableError as exc:
        if producer is not None:
            producer.close()

        if database is not None:
            database.dispose()

        print(
            f"ai-eval-platform-outbox-relay: runtime unavailable: {exc}",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - surface the error to the operator
        if producer is not None:
            producer.close()

        if database is not None:
            database.dispose()

        print(
            f"ai-eval-platform-outbox-relay: failed to construct relay: {exc}",
            file=sys.stderr,
        )
        return 1

    relay.start()
    exit_code = 0
    monitor = TopicAvailabilityMonitor(
        unavailable_timeout_s=kafka_settings.topic_unavailable_timeout_seconds
    )
    last_topic_check: float | None = None

    try:
        while not _shutdown and relay.running:
            now = time.monotonic()

            if (
                last_topic_check is None
                or now - last_topic_check >= TOPIC_CHECK_INTERVAL_SECONDS
            ):
                last_topic_check = now
                _check_relay_topics(relay, producer, kafka_settings, monitor)

            time.sleep(POLL_INTERVAL_SECONDS)
    except KafkaTopicUnavailableError as exc:
        print(
            f"ai-eval-platform-outbox-relay: runtime failure: {exc}",
            file=sys.stderr,
        )
        exit_code = 1
    except KeyboardInterrupt:
        pass
    except Exception:  # noqa: BLE001 - report, then stop deterministically
        logger.exception("outbox relay loop failed")
        exit_code = 1
    finally:
        stopped = relay.stop_bounded(timeout=SHUTDOWN_DEADLINE_SECONDS)

        if not stopped:
            print(
                "ai-eval-platform-outbox-relay: shutdown deadline exceeded; "
                "the in-flight item did not finish in time.",
                file=sys.stderr,
            )
            exit_code = 1

        register_outbox_producer_factory(None)

        if producer is not None:
            producer.close()

        if database is not None:
            database.dispose()

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
