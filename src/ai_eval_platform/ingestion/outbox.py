"""Dispatch persisted outbox rows to the broker, at least once.

Why this module exists
----------------------
``outbox_events`` was a table with a repository and no worker: a domain change
could commit while the event describing it was never published, and nothing
reported the gap. That is worse than having no outbox, because the table looks
like the guarantee is in place. This module closes it:

* :class:`OutboxDispatcher` reads ``pending`` rows and publishes each one
  through a :class:`~ai_eval_platform.ingestion.producer.ConfirmedProducer`;
* :class:`OutboxRelay` runs that on an interval in a daemon thread, started
  only when the deployment asks for it.

What is guaranteed, and what is not
-----------------------------------
**Guaranteed.** A row reaches ``published`` only after the broker confirmed
delivery. A failed delivery leaves the row ``pending`` with ``attempts``
incremented and ``last_error`` recorded, so the next pass retries it. A row is
never deleted or silently dropped: once ``attempts`` reaches the configured
maximum it is skipped by the relay but still counted by
:meth:`OutboxDispatcher.backlog` as ``exhausted``, which is what an operator
needs to see.

**Not guaranteed.** Exactly-once publication. Two workers may read the same
``pending`` row before either publishes it, in which case the broker receives
the same record twice. Every record therefore carries the stable ``event_id``
both in the payload and in the ``event_id`` header, so the consumer deduplicates
on it — which is the same key ingestion already deduplicates on. Making the
claim itself exclusive would need a persisted claim timestamp, i.e. a schema
change that this module deliberately does not make.

The same duplicate arises from an abrupt exit: a crash after the broker
confirms a record and before the ``published`` update leaves the row pending,
so the next process publishes it again. Consumers are idempotent on
``event_id``, so the end-to-end guarantee is at-least-once, never exactly-once.

**Not claimed.** A database that committed but never came back does not publish
anything; the rows survive in PostgreSQL and publish on the next poll. An
outbox stored in the same database cannot make a database outage survivable —
it makes "row committed" and "event published" *eventually* consistent.

Ordering
--------
Rows are read oldest-first, but no ordering is promised across a failed row:
a retry of an older event may be published after a newer one. Consumers that
need per-aggregate ordering must key on ``message_key`` and tolerate this.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ai_eval_platform.observability.logging import correlation_scope, log_event
from ai_eval_platform.observability.metrics import (
    record_lease_lost,
    record_outbox_claims_reclaimed,
    record_outbox_failure,
    record_outbox_published,
)
from ai_eval_platform.observability.tracing import inject_headers, span
from ai_eval_platform.storage.repositories import OutboxEventRepository

logger = logging.getLogger(__name__)

#: Version of the outbox envelope shape, echoed in the record headers.
OUTBOX_SCHEMA_VERSION = "1.1"

#: ``event_type`` of the record emitted when a release decision is recorded.
DECISION_EVENT_TYPE = "release.decision.recorded"

#: Prefix of the deterministic ``event_id`` a decision event is enqueued under.
#: Deterministic because re-recording the same decision must not enqueue a
#: second publication.
DECISION_EVENT_ID_PREFIX = "release-decision:"

DEFAULT_BATCH_SIZE = 100
DEFAULT_MAX_ATTEMPTS = 10
DEFAULT_INTERVAL_SECONDS = 5.0

_ENV_RELAY = "AI_EVAL_OUTBOX_RELAY"
_ENV_INTERVAL = "AI_EVAL_OUTBOX_INTERVAL_SECONDS"
_ENV_BATCH_SIZE = "AI_EVAL_OUTBOX_BATCH_SIZE"
_ENV_MAX_ATTEMPTS = "AI_EVAL_OUTBOX_MAX_ATTEMPTS"
_ENV_DECISION_TOPIC = "AI_EVAL_OUTBOX_DECISION_TOPIC"
_ENV_CLAIM_SECONDS = "AI_EVAL_OUTBOX_CLAIM_SECONDS"
_ENV_RELAY_OWNER = "AI_EVAL_OUTBOX_RELAY_OWNER"

_DEFAULT_DECISION_TOPIC = "release-decisions"

#: A claimed row is invisible to other relays until this lapses. Kept short
#: enough that a crashed relay's rows return quickly, long enough that one
#: publish (bounded by the producer's timeout) finishes inside the lease.
DEFAULT_CLAIM_SECONDS = 60.0

_TRUTHY = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class DeliveryOutcome:
    """What happened to one row in one dispatch pass."""

    outbox_event_id: str
    event_id: str
    published: bool
    attempts: int
    error: str | None = None


@dataclass(frozen=True)
class DispatchReport:
    """The result of one ``dispatch_once`` pass."""

    attempted: int
    published: int
    failed: int
    exhausted: int
    pending_after: int

    @property
    def clean(self) -> bool:
        return self.failed == 0 and self.exhausted == 0


@dataclass(frozen=True)
class OutboxBacklog:
    """Operator-visible state of the outbox, derivable from the table alone."""

    pending: int
    exhausted: int
    oldest_pending_at: datetime | None
    max_attempts: int

    @property
    def draining(self) -> bool:
        """No row has used up its attempts."""
        return self.exhausted == 0


@dataclass(frozen=True)
class _PendingRecord:
    """A row copied out of the session, so no transaction spans publishing."""

    outbox_event_id: str
    event_id: str
    topic: str
    message_key: str
    payload: dict[str, Any]
    attempts: int


def relay_enabled_from_environment() -> bool:
    """Whether this process was asked to run the relay."""
    return os.getenv(_ENV_RELAY, "").strip().lower() in _TRUTHY


def decision_event_topic() -> str:
    """Topic a recorded release decision is published to."""
    configured = os.getenv(_ENV_DECISION_TOPIC, "").strip()
    return configured or _DEFAULT_DECISION_TOPIC


def max_attempts_from_environment() -> int:
    return _positive_int_from_environment(_ENV_MAX_ATTEMPTS, DEFAULT_MAX_ATTEMPTS)


def relay_owner_from_environment() -> str:
    """A stable relay identity for this process.

    ``AI_EVAL_OUTBOX_RELAY_OWNER`` lets an operator name a relay (useful in
    logs, and for a supervised restart that must keep the same identity).
    Without it a unique id is generated per dispatcher, so two processes never
    share a claim by accident.
    """
    configured = os.getenv(_ENV_RELAY_OWNER, "").strip()
    return configured or f"outbox-relay:{uuid.uuid4().hex[:12]}"


def claim_seconds_from_environment() -> float:
    return _float_from_environment(_ENV_CLAIM_SECONDS, DEFAULT_CLAIM_SECONDS)


def release_decision_event(
    *,
    decision_id: str,
    execution_id: str,
    plan_id: str,
    evidence_bundle_id: str,
    outcome: str,
    rule_id: str,
    reasons: tuple[str, ...],
    missing_requirements: tuple[str, ...],
    policy_name: str,
    policy_version: str,
    policy_content_hash: str,
    candidate_version_id: str,
    baseline_version_id: str | None,
    evidence_ids: tuple[str, ...],
    decided_at: datetime,
    decision_semantics_version: str | None = None,
    rule_category: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """``(event_id, payload)`` for one persisted release decision.

    The payload is built from the persisted row only — the same facts the
    operator API and the policy engine read — so an external consumer sees the
    decision that was actually stored, not a re-evaluation of it.
    """
    event_id = f"{DECISION_EVENT_ID_PREFIX}{decision_id}"

    payload: dict[str, Any] = {
        "schema_version": OUTBOX_SCHEMA_VERSION,
        "event_type": DECISION_EVENT_TYPE,
        "event_id": event_id,
        "decision_id": decision_id,
        "execution_id": execution_id,
        "plan_id": plan_id,
        "evidence_bundle_id": evidence_bundle_id,
        "outcome": outcome,
        "rule_id": rule_id,
        "reasons": list(reasons),
        "missing_requirements": list(missing_requirements),
        "policy_name": policy_name,
        "policy_version": policy_version,
        "policy_content_hash": policy_content_hash,
        "candidate_version_id": candidate_version_id,
        "baseline_version_id": baseline_version_id,
        "evidence_ids": list(evidence_ids),
        "decided_at": decided_at.isoformat(),
        "decision_semantics_version": decision_semantics_version,
        "rule_category": rule_category,
    }

    return event_id, payload


def _positive_int_from_environment(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()

    if not raw:
        return default

    try:
        value = int(raw)
    except ValueError:
        logger.warning("%s=%r is not an integer; using %s.", name, raw, default)
        return default

    if value <= 0:
        logger.warning("%s=%r must be positive; using %s.", name, raw, default)
        return default

    return value


def _float_from_environment(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()

    if not raw:
        return default

    try:
        value = float(raw)
    except ValueError:
        logger.warning("%s=%r is not a number; using %s.", name, raw, default)
        return default

    if value <= 0:
        logger.warning(
            "%s=%r must be positive; using %s.", name, raw, default
        )
        return default

    return value


class OutboxDispatcher:
    """Publishes pending outbox rows, at least once, per row.

    ``session_factory`` must yield a session usable as a context manager that
    commits on success (``sessionmaker`` and
    :func:`ai_eval_platform.storage.postgres.session_scope` both qualify).
    A row is read, then the session is closed, then the broker is called, then
    a *new* transaction records the outcome — so no database transaction is
    ever held open across a broker round trip.
    """

    def __init__(
        self,
        session_factory: Callable[[], Any],
        producer: Any,
        *,
        batch_size: int = DEFAULT_BATCH_SIZE,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        owner: str | None = None,
        claim_seconds: float = DEFAULT_CLAIM_SECONDS,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")

        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")

        if claim_seconds <= 0:
            raise ValueError("claim_seconds must be positive")

        self._session_factory = session_factory
        self._producer = producer
        self._batch_size = batch_size
        self._max_attempts = max_attempts
        #: One dispatcher is one relay. The identity is stable for the process
        #: lifetime and is what makes a claim attributable.
        self._owner = str(owner or "").strip() or (
            f"outbox-relay:{uuid.uuid4().hex[:12]}"
        )
        self._claim_seconds = float(claim_seconds)

    @property
    def batch_size(self) -> int:
        return self._batch_size

    @property
    def max_attempts(self) -> int:
        return self._max_attempts

    @property
    def owner(self) -> str:
        return self._owner

    def pending_topics(self) -> tuple[str, ...]:
        """Topics named by rows that still need publishing."""
        with self._session_factory() as session:
            return OutboxEventRepository(session).pending_topics(self._max_attempts)

    def backlog(self) -> OutboxBacklog:
        with self._session_factory() as session:
            repository = OutboxEventRepository(session)

            return OutboxBacklog(
                pending=repository.count_pending(),
                exhausted=repository.count_exhausted(self._max_attempts),
                oldest_pending_at=repository.oldest_pending_created_at(),
                max_attempts=self._max_attempts,
            )

    def release_claims(self) -> int:
        """Return this relay's abandoned claims to ``pending``.

        A relay that dies between claiming a batch and publishing it leaves
        rows ``claimed`` and therefore invisible to the next pass. Claiming is
        only safe if the claim can be recovered, so the relay releases its own
        claims once, at startup, before its first dispatch. An expired claim
        held by another relay is also recoverable; a **live** claim held by
        another relay is not touched --- that relay may be publishing it right
        now.
        """
        with self._session_factory() as session:
            return OutboxEventRepository(session).release_claims(
                owner=self._owner
            )

    def dispatch_once(self) -> DispatchReport:
        """Publish one batch; never raises because of a single bad record."""
        with correlation_scope(prefix="outbox-"), span("outbox.batch"):
            records = self._pending_batch()

            published = 0
            failed = 0

            for record in records:
                outcome = self._deliver(record)

                if outcome.published:
                    published += 1
                else:
                    failed += 1

            backlog = self.backlog()

            if records:
                log_event(
                    logger,
                    logging.INFO,
                    "outbox batch dispatched",
                    batch_size=len(records),
                    published=published,
                    pending=backlog.pending,
                    component="outbox",
                )

        return DispatchReport(
            attempted=len(records),
            published=published,
            failed=failed,
            exhausted=backlog.exhausted,
            pending_after=backlog.pending,
        )

    def drain(self, *, max_batches: int = 10) -> tuple[DispatchReport, ...]:
        """Dispatch up to ``max_batches`` batches, stopping when a pass is empty."""
        if max_batches <= 0:
            raise ValueError("max_batches must be positive")

        reports: list[DispatchReport] = []

        for _ in range(max_batches):
            report = self.dispatch_once()
            reports.append(report)

            if report.attempted == 0:
                break

        return tuple(reports)

    def _pending_batch(self) -> tuple[_PendingRecord, ...]:
        with self._session_factory() as session:
            rows = OutboxEventRepository(session).claim_pending(
                limit=self._batch_size,
                owner=self._owner,
                max_attempts=self._max_attempts,
                lease_seconds=self._claim_seconds,
            )

            return tuple(
                _PendingRecord(
                    outbox_event_id=str(row.outbox_event_id),
                    event_id=str(row.event_id),
                    topic=str(row.topic),
                    message_key=str(row.message_key),
                    payload=_payload_mapping(row.payload),
                    attempts=int(row.attempts or 0),
                )
                for row in rows
            )

    def _deliver(self, record: _PendingRecord) -> DeliveryOutcome:
        malformed = _malformed_payload_reason(record)

        if malformed is not None:
            # Do not invent an envelope. Count the attempt and keep the row
            # visible, exactly as a broker rejection would.
            row = self._record_failure(record.outbox_event_id, malformed)
            record_outbox_failure("malformed_payload")
            logger.error(
                "Outbox row %s (%s) is not deliverable: %s",
                record.outbox_event_id,
                record.event_id,
                malformed,
            )
            return DeliveryOutcome(
                outbox_event_id=record.outbox_event_id,
                event_id=record.event_id,
                published=False,
                attempts=int(row.attempts or 0),
                error=malformed,
            )

        headers = {
            "event_id": record.event_id,
            "outbox_event_id": record.outbox_event_id,
            "outbox_schema_version": OUTBOX_SCHEMA_VERSION,
        }
        try:
            with span(
                "outbox.publish",
                attributes={
                    "topic": record.topic,
                    "outbox_event_id": record.outbox_event_id,
                    "component": "outbox",
                },
            ):
                inject_headers(headers)
                self._producer.publish(
                    topic=record.topic,
                    value=_serialized(record.payload),
                    key=record.message_key.encode("utf-8"),
                    headers=headers,
                )
        except Exception as exc:  # any failure means "not durable"
            row = self._record_failure(record.outbox_event_id, exc)
            record_outbox_failure("publish_error")
            logger.warning(
                "Outbox delivery failed for %s (%s); attempt %s: %s",
                record.outbox_event_id,
                record.event_id,
                row.attempts,
                exc,
            )
            return DeliveryOutcome(
                outbox_event_id=record.outbox_event_id,
                event_id=record.event_id,
                published=False,
                attempts=int(row.attempts or 0),
                error=str(exc),
            )

        acknowledged = self._mark_published(record.outbox_event_id)

        if not acknowledged:
            # The lease lapsed and another relay reclaimed the row. This relay
            # must not claim it was published; the record will be delivered by
            # its new owner (at-least-once, consumers deduplicate on event_id).
            row = self._read(record.outbox_event_id)
            record_outbox_failure("claim_lost")
            record_lease_lost("outbox")
            logger.warning(
                "Outbox claim for %s (%s) was lost before acknowledgement; "
                "leaving it to its new owner.",
                record.outbox_event_id,
                record.event_id,
            )
            return DeliveryOutcome(
                outbox_event_id=record.outbox_event_id,
                event_id=record.event_id,
                published=False,
                attempts=int(row.attempts or 0),
                error="claim ownership was lost before acknowledgement",
            )

        row = self._read(record.outbox_event_id)
        record_outbox_published()

        return DeliveryOutcome(
            outbox_event_id=record.outbox_event_id,
            event_id=record.event_id,
            published=True,
            attempts=int(row.attempts or 0),
        )

    def _mark_published(self, outbox_event_id: str) -> bool:
        with self._session_factory() as session:
            return OutboxEventRepository(session).acknowledge(
                outbox_event_id, owner=self._owner
            )

    def _read(self, outbox_event_id: str) -> Any:
        with self._session_factory() as session:
            return OutboxEventRepository(session).get_required(outbox_event_id)

    def _record_failure(self, outbox_event_id: str, error: Any) -> Any:
        with self._session_factory() as session:
            return OutboxEventRepository(session).record_failure(
                outbox_event_id, str(error), owner=self._owner
            )


class OutboxRelay:
    """Runs a dispatcher on a fixed interval in a daemon thread.

    The loop owns only its cadence: whether a given row is publishable is
    decided by the database state and the dispatcher, so starting or stopping
    this thread cannot change whether an event is eventually delivered.
    """

    def __init__(
        self,
        dispatcher: OutboxDispatcher,
        *,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        on_report: Callable[[DispatchReport], None] | None = None,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")

        self._dispatcher = dispatcher
        self._interval = float(interval_seconds)
        self._on_report = on_report
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def interval_seconds(self) -> float:
        return self._interval

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return

        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="outbox-relay",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()

        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def wait(self, timeout: float | None = None) -> bool:
        """Block until the relay thread stops. True when it is not running."""
        thread = self._thread

        if thread is None:
            return True

        thread.join(timeout)
        return not thread.is_alive()

    def stop_bounded(self, timeout: float = 5.0) -> bool:
        """Signal the loop and let the item in flight finish within ``timeout``.

        Returns True when the thread is no longer running. Records that were
        not started are left pending in the database; they are deliberately not
        drained, so shutdown stays bounded.
        """
        self._stop.set()
        return self.wait(timeout)

    def pending_topics(self) -> tuple[str, ...]:
        """Topics the relay currently owes a publication."""
        return self._dispatcher.pending_topics()

    def tick(self) -> DispatchReport:
        report = self._dispatcher.dispatch_once()

        if report.exhausted:
            logger.error(
                "Outbox has %s row(s) that exhausted %s delivery attempts.",
                report.exhausted,
                self._dispatcher.max_attempts,
            )

        if self._on_report is not None:
            self._on_report(report)

        return report

    def _loop(self) -> None:
        try:
            released = self._dispatcher.release_claims()
        except Exception:  # recovery is best-effort; dispatch still runs
            logger.exception("Could not release abandoned outbox claims")
        else:
            if released:
                record_outbox_claims_reclaimed(released)
                logger.warning(
                    "Returned %s abandoned outbox claim(s) to pending.",
                    released,
                )

        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # a failed pass must not kill the relay
                logger.exception("Outbox dispatch pass failed")

            self._stop.wait(self._interval)


#: A deployment registers how to build a broker producer; the application
#: lifecycle starts the relay. Keeping the producer behind a factory means the
#: API module never imports a client or reads broker credentials.
ProducerFactory = Callable[[], Any]

_factory_lock = threading.Lock()
_producer_factory: ProducerFactory | None = None


def register_outbox_producer_factory(factory: ProducerFactory | None) -> None:
    """Register (or clear, with ``None``) the producer the relay publishes with."""
    global _producer_factory

    with _factory_lock:
        _producer_factory = factory


def build_relay_dispatcher(
    session_factory: Callable[[], Any],
    *,
    producer: Any | None = None,
    batch_size: int | None = None,
    max_attempts: int | None = None,
    owner: str | None = None,
    claim_seconds: float | None = None,
) -> OutboxDispatcher:
    """Build a dispatcher, using the registered producer factory by default.

    Raises ``RuntimeError`` when no producer factory is registered: a relay
    that cannot publish must fail fast rather than look healthy.
    """
    if producer is None:
        with _factory_lock:
            factory = _producer_factory

        if factory is None:
            raise RuntimeError(
                "no outbox producer factory is registered; the relay cannot "
                "publish. Register one before starting the relay."
            )

        producer = factory()

    return OutboxDispatcher(
        session_factory,
        producer,
        batch_size=(
            batch_size
            if batch_size is not None
            else _positive_int_from_environment(
                _ENV_BATCH_SIZE, DEFAULT_BATCH_SIZE
            )
        ),
        max_attempts=(
            max_attempts
            if max_attempts is not None
            else max_attempts_from_environment()
        ),
        owner=(
            owner
            if owner is not None
            else relay_owner_from_environment()
        ),
        claim_seconds=(
            claim_seconds
            if claim_seconds is not None
            else claim_seconds_from_environment()
        ),
    )


def start_outbox_relay_from_environment(
    *,
    session_factory: Callable[[], Any] | None = None,
) -> OutboxRelay | None:
    """Start the relay only when the environment asks for it *and* it is wired.

    Disabled by default, for the same reason the change trigger is: importing
    the API must not open a database connection or spawn a thread. Enabled with
    ``AI_EVAL_OUTBOX_RELAY=1`` plus a registered producer factory; an enabled
    but unwired relay is logged and not started, so a misconfiguration cannot
    look like a working publisher.
    """
    if not relay_enabled_from_environment():
        return None

    with _factory_lock:
        factory = _producer_factory

    if factory is None:
        logger.warning(
            "%s is enabled but no outbox producer factory is registered; the "
            "relay was not started.",
            _ENV_RELAY,
        )
        return None

    if session_factory is None:
        from ai_eval_platform.storage.postgres import session_scope

        session_factory = session_scope

    dispatcher = OutboxDispatcher(
        session_factory,
        factory(),
        batch_size=_positive_int_from_environment(
            _ENV_BATCH_SIZE, DEFAULT_BATCH_SIZE
        ),
        max_attempts=max_attempts_from_environment(),
        owner=relay_owner_from_environment(),
        claim_seconds=claim_seconds_from_environment(),
    )

    interval = _float_from_environment(_ENV_INTERVAL, DEFAULT_INTERVAL_SECONDS)
    relay = OutboxRelay(dispatcher, interval_seconds=interval)
    relay.start()

    logger.info(
        "Outbox relay started with a %.3f second interval.", interval
    )

    return relay


def _payload_mapping(payload: Any) -> dict[str, Any]:
    """A mapping payload, or ``{}`` when the stored value is not one."""
    if isinstance(payload, dict):
        return dict(payload)

    if isinstance(payload, (str, bytes)):
        try:
            decoded = json.loads(payload)
        except (TypeError, ValueError):
            return {}

        return dict(decoded) if isinstance(decoded, dict) else {}

    return {}


def _malformed_payload_reason(record: _PendingRecord) -> str | None:
    if not record.payload:
        return "payload is empty or not a JSON object"

    return None


def _serialized(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload,
        separators=(",", ":"),
        sort_keys=True,
        default=str,
    ).encode("utf-8")


__all__ = [
    "DECISION_EVENT_ID_PREFIX",
    "DECISION_EVENT_TYPE",
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_CLAIM_SECONDS",
    "DEFAULT_INTERVAL_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "DeliveryOutcome",
    "DispatchReport",
    "OUTBOX_SCHEMA_VERSION",
    "OutboxBacklog",
    "OutboxDispatcher",
    "OutboxRelay",
    "ProducerFactory",
    "claim_seconds_from_environment",
    "decision_event_topic",
    "max_attempts_from_environment",
    "relay_owner_from_environment",
    "register_outbox_producer_factory",
    "release_decision_event",
    "relay_enabled_from_environment",
    "start_outbox_relay_from_environment",
]
