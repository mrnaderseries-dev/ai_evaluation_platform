"""Composition roots for the messaging runtimes.

Each builder constructs exactly the dependency tree of one process: no HTTP
application, no change trigger and no other runtime. The application layer
(``ai_eval_platform.ingestion``) deliberately does not import infrastructure, so
the wiring lives here, where the console scripts already resolve their
dependencies.

Startup validation is split in two:

* configuration that is missing or invalid raises
  :class:`RuntimeConfigurationError` and the process exits ``2`` without
  retrying, because retrying cannot change an absent variable;
* a dependency that is not reachable yet (PostgreSQL starting, broker leader
  election) is retried with exponential backoff inside a bounded budget and
  then raises :class:`RuntimeUnavailableError`.

Resources are closed on every exit path. A resource that was created is closed
by the runtime or by the builder's failure path; a resource that was never
created is never touched.
"""

from __future__ import annotations

import logging
import time
from contextlib import AbstractContextManager
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable, Mapping, Protocol, Sequence

from ai_eval_platform.infrastructure.kafka.config import KafkaSettings
from ai_eval_platform.infrastructure.kafka.consumer import KafkaConsumerClient
from ai_eval_platform.infrastructure.kafka.errors import KafkaUnavailableError
from ai_eval_platform.infrastructure.kafka.producer import ConfluentProducer
from ai_eval_platform.infrastructure.kafka.topics import require_topics
from ai_eval_platform.ingestion.delivery_classifier import DeliveryClassifier
from ai_eval_platform.ingestion.dlq import DeadLetterQueue
from ai_eval_platform.ingestion.event_router import build_event_router
from ai_eval_platform.ingestion.event_validator import EventValidator
from ai_eval_platform.ingestion.handler import (
    AgentPolicyEventHandler,
    BehaviorEventHandler,
    ContextEventHandler,
    EvaluationEventHandler,
    ExecutionEventHandler,
    UnregisteredEventHandler,
)
from ai_eval_platform.ingestion.kafka_consumer import KafkaEventConsumer
from ai_eval_platform.ingestion.kafka_record import KafkaRecord
from ai_eval_platform.ingestion.retry_consumer import RetryConsumerLoop
from ai_eval_platform.ingestion.retry_dispatcher import RetryDispatcher
from ai_eval_platform.ingestion.retry_policy import RetryConfig, RetryPolicy
from ai_eval_platform.ingestion.retry_publisher import RetryPublisher
from ai_eval_platform.storage.postgres import (
    check_connection,
    dispose_engine,
    session_scope,
)
from ai_eval_platform.storage.coverage_gaps import RefusedEventLedger
from ai_eval_platform.storage.repositories import EventRepository

if TYPE_CHECKING:
    from ai_eval_platform.evaluation.engines.http_invoker import HttpAgentInvoker

logger = logging.getLogger(__name__)

STARTUP_PROBE_ATTEMPTS = 12
STARTUP_PROBE_BASE_DELAY_SECONDS = 0.5
STARTUP_PROBE_MAX_DELAY_SECONDS = 4.0
CONSUMER_POLL_TIMEOUT_SECONDS = 1.0
FAILURE_BACKOFF_INITIAL_SECONDS = 0.1
FAILURE_BACKOFF_MAX_SECONDS = 5.0
BROKER_PROBE_TIMEOUT_SECONDS = 10.0


class RuntimeConfigurationError(RuntimeError):
    """A setting is missing or invalid; startup must not be retried."""


class RuntimeUnavailableError(RuntimeError):
    """A dependency stayed unreachable for the whole startup budget."""


class ConfirmedProducerPort(Protocol):
    def publish(
        self,
        *,
        topic: str,
        value: bytes,
        key: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout_s: float = 30.0,
    ) -> None: ...

    def close(self) -> None: ...


def _describe(partitions: Sequence[Any]) -> str:
    rendered = [
        f"{getattr(item, 'topic', '?')}[{getattr(item, 'partition', '?')}]"
        for item in partitions
    ]
    return ", ".join(rendered) if rendered else "(none)"


def _on_assign(partitions: Sequence[Any]) -> None:
    logger.info("kafka partitions assigned: %s", _describe(partitions))


def _on_revoke(partitions: Sequence[Any]) -> None:
    logger.info("kafka partitions revoked: %s", _describe(partitions))


def _bounded_probe(description: str, probe: Callable[[], None]) -> None:
    delay = STARTUP_PROBE_BASE_DELAY_SECONDS

    for attempt in range(1, STARTUP_PROBE_ATTEMPTS + 1):
        try:
            probe()
            return
        except Exception as exc:
            if attempt == STARTUP_PROBE_ATTEMPTS:
                raise RuntimeUnavailableError(
                    f"{description} did not become available after "
                    f"{STARTUP_PROBE_ATTEMPTS} attempts "
                    f"({type(exc).__name__})."
                ) from None

            logger.warning(
                "%s is not ready yet (attempt %s/%s): %s",
                description,
                attempt,
                STARTUP_PROBE_ATTEMPTS,
                type(exc).__name__,
            )
            time.sleep(delay)
            delay = min(delay * 2, STARTUP_PROBE_MAX_DELAY_SECONDS)


def validate_messaging_environment() -> Any:
    """Load runtime settings and reject anything the consumer cannot use."""
    from ai_eval_platform.infrastructure.config import (
        RuntimeConfigurationError as SettingsError,
    )
    from ai_eval_platform.infrastructure.config import load_settings

    try:
        settings = load_settings(require_database=True)
    except SettingsError as exc:
        raise RuntimeConfigurationError(str(exc)) from None

    if not settings.database_url.startswith("postgresql"):
        raise RuntimeConfigurationError(
            "DATABASE_URL must be a PostgreSQL URL for the Kafka runtimes."
        )

    return settings


def probe_database() -> None:
    """Wait, bounded, until PostgreSQL answers; keep the engine for the runtime."""
    try:
        _bounded_probe(
            "PostgreSQL",
            lambda: _require(
                check_connection(), "PostgreSQL connection check failed."
            ),
        )
    except RuntimeUnavailableError:
        dispose_engine()
        raise


def build_http_agent_invoker(
    environ: Mapping[str, str] | None = None,
) -> "HttpAgentInvoker | None":
    """Build the HTTP transport to the agent under evaluation, if configured.

    Returns ``None`` when ``AI_EVAL_AGENT_URL`` is unset: no agent endpoint is
    configured, and a transport that guessed one would invoke the wrong agent
    rather than report the misconfiguration. A malformed setting raises
    :class:`RuntimeConfigurationError`, so the process exits ``2`` without
    retrying — retrying cannot fix a bad variable.
    """
    from ai_eval_platform.evaluation.engines.http_invoker import (
        http_invoker_from_environment,
    )
    from ai_eval_platform.evaluation.errors import EvaluationConfigurationError

    try:
        return http_invoker_from_environment(environ)
    except EvaluationConfigurationError as exc:
        raise RuntimeConfigurationError(str(exc)) from None


def probe_engine(engine: Any) -> None:
    """Bounded connectivity probe for an engine owned by the caller."""
    from sqlalchemy import text

    def _connect() -> None:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    _bounded_probe("PostgreSQL", _connect)


def _require(value: bool, message: str) -> None:
    if not value:
        raise RuntimeError(message)


def _handler_factory(session: Any) -> Any:
    repository = EventRepository(session)
    return build_event_router(
        execution_handler=ExecutionEventHandler(repository),
        context_handler=ContextEventHandler(repository),
        behavior_handler=BehaviorEventHandler(repository),
        evaluation_handler=EvaluationEventHandler(repository),
        agent_policy_handler=AgentPolicyEventHandler(repository),
        unregistered_handler=UnregisteredEventHandler(repository),
    )


class EventConsumerRuntime:
    """Owns the main-topic source, the event consumer and the producer."""

    def __init__(
        self,
        *,
        source: KafkaConsumerClient,
        handler: KafkaEventConsumer,
        producer: ConfirmedProducerPort,
        poll_timeout_seconds: float = CONSUMER_POLL_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._source = source
        self._handler = handler
        self._producer = producer
        self._poll_timeout = poll_timeout_seconds
        self._failure_backoff_initial = (
            FAILURE_BACKOFF_INITIAL_SECONDS
        )
        self._failure_backoff_max = FAILURE_BACKOFF_MAX_SECONDS
        self._sleep = sleep or time.sleep
        self._closed = False
        self._subscribed = False

    def run(self, should_stop: Callable[[], bool]) -> None:
        self._subscribe()
        failure_backoff = self._failure_backoff_initial

        while not should_stop():
            records = self._source.poll(self._poll_timeout)
            failed_partitions: set[tuple[str, int]] = set()
            failed = False

            for record in records:
                if should_stop():
                    return

                key = (record.topic, record.partition)

                if key in failed_partitions:
                    continue

                if self._source.is_revoked(record.topic, record.partition):
                    logger.info(
                        "record left uncommitted for a revoked partition: %s",
                        record.position,
                    )
                    continue

                outcome = self._handler.process(record)
                committed = getattr(outcome, "committed", True)

                if committed is False:
                    seek = getattr(self._source, "seek", None)

                    if callable(seek):
                        seek(record.topic, record.partition, record.offset)

                    failed_partitions.add(key)
                    failed = True

            if failed:
                self._sleep(failure_backoff)
                failure_backoff = min(
                    failure_backoff * 2,
                    self._failure_backoff_max,
                )
            else:
                failure_backoff = self._failure_backoff_initial

    def _subscribe(self) -> None:
        if self._subscribed:
            return

        self._source.subscribe(on_assign=_on_assign, on_revoke=_on_revoke)
        self._subscribed = True

    def close(self) -> None:
        if self._closed:
            return

        self._closed = True
        self._source.close()
        self._producer.close()


class RetryConsumerRuntime:
    """Owns the retry-topic source, the retry loop and the producer."""

    def __init__(
        self,
        *,
        source: KafkaConsumerClient,
        loop: RetryConsumerLoop,
        producer: ConfirmedProducerPort,
    ) -> None:
        self._source = source
        self._loop = loop
        self._producer = producer
        self._closed = False
        self._subscribed = False

    def run(self, should_stop: Callable[[], bool]) -> None:
        self._subscribe()
        self._loop.run(should_stop=should_stop)

    def _subscribe(self) -> None:
        if self._subscribed:
            return

        self._source.subscribe(on_assign=_on_assign, on_revoke=_on_revoke)
        self._subscribed = True

    def close(self) -> None:
        if self._closed:
            return

        self._closed = True
        self._source.close()
        self._producer.close()


def _require_messaging_topics(
    source: KafkaConsumerClient,
    settings: KafkaSettings,
) -> None:
    """Exit-worthy check: every topic these runtimes use must already exist."""
    require_topics(
        source.topic_names,
        (settings.input_topic, settings.retry_topic, settings.dlq_topic),
        timeout_s=settings.topic_check_timeout_seconds,
    )


def build_event_consumer(settings: KafkaSettings) -> EventConsumerRuntime:
    """Build the main-topic consumer runtime, or fail before it starts."""
    validate_messaging_environment()

    producer: ConfluentProducer | None = None
    source: KafkaConsumerClient | None = None

    try:
        producer = ConfluentProducer(settings)
        source = KafkaConsumerClient(settings)

        _bounded_probe(
            "Kafka broker",
            lambda: source.probe(BROKER_PROBE_TIMEOUT_SECONDS),
        )
        _require_messaging_topics(source, settings)
        probe_database()

        handler = KafkaEventConsumer(
            consumer=source,
            validator=EventValidator(),
            session_factory=session_scope,
            handler_factory=_handler_factory,
            classifier=DeliveryClassifier(),
            retry_policy=RetryPolicy(
                RetryConfig(max_attempts=settings.retry_max_attempts)
            ),
            retry_publisher=RetryPublisher(producer, settings.retry_topic),
            dlq=DeadLetterQueue(producer, settings.dlq_topic),
            refused_events=RefusedEventLedger(session_scope),
        )

        return EventConsumerRuntime(
            source=source,
            handler=handler,
            producer=producer,
        )
    except Exception:
        if source is not None:
            source.close()

        if producer is not None:
            producer.close()

        dispose_engine()
        raise


def build_retry_consumer(settings: KafkaSettings) -> RetryConsumerRuntime:
    """Build the retry-topic consumer runtime, or fail before it starts."""
    validate_messaging_environment()

    retry_settings = replace(
        settings,
        group_id=settings.resolved_retry_group_id(),
    )

    producer: ConfluentProducer | None = None
    source: KafkaConsumerClient | None = None

    try:
        producer = ConfluentProducer(settings)
        source = KafkaConsumerClient(
            retry_settings,
            topics=[settings.retry_topic],
        )

        _bounded_probe(
            "Kafka broker",
            lambda: source.probe(BROKER_PROBE_TIMEOUT_SECONDS),
        )
        _require_messaging_topics(source, settings)
        probe_database()

        dispatcher = RetryDispatcher(
            producer=producer,
            main_topic=settings.input_topic,
            dlq_topic=settings.dlq_topic,
            max_attempts=settings.retry_max_attempts,
            refused_events=RefusedEventLedger(session_scope),
        )

        return RetryConsumerRuntime(
            source=source,
            loop=RetryConsumerLoop(source=source, dispatcher=dispatcher),
            producer=producer,
        )
    except Exception:
        if source is not None:
            source.close()

        if producer is not None:
            producer.close()

        dispose_engine()
        raise


__all__ = [
    "EventConsumerRuntime",
    "KafkaUnavailableError",
    "RetryConsumerRuntime",
    "RuntimeConfigurationError",
    "RuntimeUnavailableError",
    "build_event_consumer",
    "build_http_agent_invoker",
    "build_retry_consumer",
    "probe_database",
    "probe_engine",
    "validate_messaging_environment",
]
