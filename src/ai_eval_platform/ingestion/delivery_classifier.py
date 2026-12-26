from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import IntegrityError

from ai_eval_platform.storage.event_identity import EventIdentityConflictError
from ai_eval_platform.storage.event_limits import EventLimitExceededError

if TYPE_CHECKING:
    from .event_validator import ValidationFailure


class DeliveryAction(str, Enum):
    ACCEPT = "accept"
    RETRY = "retry"
    DLQ = "dlq"


@dataclass(frozen=True, slots=True)
class DeliveryDecision:
    action: DeliveryAction
    reason: str
    code: str | None = None


SEQUENCE_CONFLICT_CODE = "EVENT_SEQUENCE_CONFLICT"
EVENT_ID_CONFLICT_CODE = "EVENT_ID_CONFLICT"
EVENT_PRIMARY_KEY = "events_pkey"
EVENT_SEQUENCE_CONSTRAINT = "uq_event_run_sequence"

_SQLITE_UNIQUE_COLUMNS: dict[tuple[str, ...], str] = {
    ("events.event_id",): EVENT_PRIMARY_KEY,
    ("events.run_id", "events.sequence_number"): EVENT_SEQUENCE_CONSTRAINT,
}
_QUOTED_CONSTRAINT = re.compile(r'constraint "([^"]+)"', re.IGNORECASE)
_SQLITE_UNIQUE = re.compile(r"^UNIQUE constraint failed: (.+)$")
_MISSING = object()


def violated_constraint(error: BaseException) -> str | None:
    if not isinstance(error, IntegrityError):
        return None

    driver_error = getattr(error, "orig", None)

    if driver_error is None:
        return None

    diagnostics = getattr(driver_error, "diag", None)
    name = getattr(diagnostics, "constraint_name", None)

    if isinstance(name, str) and name:
        return name

    lines = str(driver_error).strip().splitlines()

    if not lines:
        return None

    message = lines[0].strip()
    quoted = _QUOTED_CONSTRAINT.search(message)

    if quoted is not None:
        return quoted.group(1)

    unique = _SQLITE_UNIQUE.match(message)

    if unique is not None:
        columns = tuple(part.strip() for part in unique.group(1).split(","))
        return _SQLITE_UNIQUE_COLUMNS.get(columns)

    return None


def _sequence_was_supplied(event: Any) -> bool:
    if event is None:
        return True

    return getattr(event, "sequence_number", _MISSING) is not None


class DeliveryClassifier:
    def classify(
        self,
        error: BaseException | None,
        *,
        event: Any = None,
    ) -> DeliveryDecision:
        if error is None:
            return DeliveryDecision(
                DeliveryAction.ACCEPT,
                "Event processed successfully.",
            )

        if isinstance(error, EventIdentityConflictError):
            return DeliveryDecision(
                DeliveryAction.DLQ,
                (
                    "Event id conflict: the same event_id was delivered with "
                    "different content."
                ),
                code=EVENT_ID_CONFLICT_CODE,
            )

        if isinstance(error, EventLimitExceededError):
            return DeliveryDecision(
                DeliveryAction.DLQ,
                "The event is above a limit of the agent profile.",
                code=error.code,
            )

        if isinstance(error, IntegrityError):
            return self._classify_integrity_error(error, event)


        if self._is_routing_error(error):
            return DeliveryDecision(
                DeliveryAction.DLQ,
                "Event has no valid route.",
            )

        if self._is_permanent_domain_error(error):
            return DeliveryDecision(
                DeliveryAction.DLQ,
                "Permanent domain processing error.",
            )

        if self._is_transient_database_error(error):
            return DeliveryDecision(
                DeliveryAction.RETRY,
                "Transient database failure.",
            )

        if self._is_transient_kafka_error(error):
            return DeliveryDecision(
                DeliveryAction.RETRY,
                "Transient Kafka failure.",
            )

        return DeliveryDecision(
            DeliveryAction.RETRY,
            "Unknown error; retry for safety.",
        )

    @staticmethod
    def _classify_integrity_error(
        error: IntegrityError,
        event: Any,
    ) -> DeliveryDecision:
        constraint = violated_constraint(error)

        if constraint == EVENT_PRIMARY_KEY:
            return DeliveryDecision(
                DeliveryAction.ACCEPT,
                "Duplicate event ignored safely.",
            )

        if constraint == EVENT_SEQUENCE_CONSTRAINT:
            if not _sequence_was_supplied(event):
                return DeliveryDecision(
                    DeliveryAction.RETRY,
                    (
                        "Sequence number allocated by the platform lost a race "
                        "in its run; the retry allocates a new number."
                    ),
                )

            return DeliveryDecision(
                DeliveryAction.DLQ,
                (
                    "Sequence conflict: a different event already holds this "
                    "run's sequence_number."
                ),
                code=SEQUENCE_CONFLICT_CODE,
            )

        return DeliveryDecision(
            DeliveryAction.DLQ,
            "Permanent constraint violation.",
        )

    def classify_validation_failure(
        self,
        failure: "ValidationFailure",
    ) -> DeliveryDecision:
        """Every validation failure is permanent and goes straight to the DLQ.

        Validation failures are not retryable: the bytes will fail identically
        on every subsequent attempt, so retrying them would spin forever. They
        are surfaced through the classifier (rather than special-cased in the
        consumer) so that "why" stays in one place.
        """
        return DeliveryDecision(
            DeliveryAction.DLQ,
            (
                f"Event failed validation at stage "
                f"'{failure.stage.value}' with code "
                f"'{failure.code.value}'."
            ),
        )

    @staticmethod
    def _is_routing_error(
        error: BaseException,
    ) -> bool:
        from ai_eval_platform.ingestion.event_router import (
            RouterError,
        )

        return isinstance(error, RouterError)

    @staticmethod
    def _is_permanent_domain_error(
        error: BaseException,
    ) -> bool:
        from ai_eval_platform.ingestion.handler import (
            HandlerError,
        )

        return isinstance(error, HandlerError)

    @staticmethod
    def _is_transient_database_error(
        error: BaseException,
    ) -> bool:
        from sqlalchemy.exc import (
            DBAPIError,
            OperationalError,
        )

        return isinstance(
            error,
            (
                OperationalError,
                DBAPIError,
            ),
        )

    @staticmethod
    def _is_transient_kafka_error(
        error: BaseException,
    ) -> bool:
        """Transient Kafka failure -> RETRY.

        Checks the application's own :class:`PublishError` hierarchy rather
        than importing ``confluent_kafka``. The infrastructure layer maps
        broker-specific errors onto those types, which keeps this module
        free of the Kafka client (see ``test_kafka_config.py``) and means the
        predicate works whether or not the library is installed.
        """
        from ai_eval_platform.ingestion.producer import (
            PublishError,
            RetryablePublishError,
        )

        if isinstance(error, RetryablePublishError):
            return True

        # A PublishError that is not explicitly retryable is treated as
        # transient: losing a record to an over-eager DLQ is worse than
        # retrying, since retries are bounded by RetryPolicy.
        return isinstance(error, PublishError)