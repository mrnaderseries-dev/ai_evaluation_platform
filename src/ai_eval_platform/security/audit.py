"""Security audit writes, in two deliberately different modes.

A *successful* membership change and its audit row are one transaction: if the
audit row cannot be written, the change did not happen. That is the only way
"every role change is recorded" can be true rather than aspirational.

A *denied* attempt is the opposite case. The request transaction is rolling
back, so anything written through it disappears. Denials therefore use their
own short transaction, after the main one has failed, and must never raise into
the response: an authorization decision is already made, and turning it into a
500 because the log was unavailable would be worse than a missing row. When
that fallback also fails the failure is counted and the denial is logged, which
is the honest limit of the guarantee.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from ai_eval_platform.observability.metrics import SECURITY_AUDIT_WRITE_FAILURES
from ai_eval_platform.storage.models import SecurityAuditEvent
from ai_eval_platform.storage.postgres import session_scope
from ai_eval_platform.storage.repositories import SecurityAuditRepository
from ai_eval_platform.tenancy.context import Actor

logger = logging.getLogger(__name__)

OUTCOME_SUCCESS = "success"
OUTCOME_DENIED = "denied"
OUTCOME_FAILURE = "failure"

SessionFactory = Callable[[], Any]


def _jsonable(value: Any) -> dict[str, Any]:
    """Reduce a detail mapping to what a JSON column can hold."""
    if not value:
        return {}

    try:
        encoded = json.dumps(value, default=str, sort_keys=True)
    except (TypeError, ValueError):
        return {}

    decoded = json.loads(encoded)
    return decoded if isinstance(decoded, dict) else {}


def build_event(
    *,
    action: str,
    outcome: str,
    actor: Actor,
    tenant_id: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    detail: dict[str, Any] | None = None,
    correlation_id: str | None = None,
) -> SecurityAuditEvent:
    return SecurityAuditEvent(
        tenant_id=tenant_id,
        actor_type=actor.actor_type,
        actor_id=actor.actor_id,
        actor_label=actor.label,
        action=action,
        target_type=target_type,
        target_id=target_id,
        outcome=outcome,
        detail=_jsonable(detail or {}),
        correlation_id=correlation_id,
    )


class SecurityAuditWriter:
    """Writes inside the caller's transaction, so the change and its record agree."""

    def __init__(self, session: Any) -> None:
        self._repository = SecurityAuditRepository(session)

    def record(
        self,
        *,
        action: str,
        outcome: str,
        actor: Actor,
        tenant_id: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        detail: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> SecurityAuditEvent:
        return self._repository.add(
            build_event(
                action=action,
                outcome=outcome,
                actor=actor,
                tenant_id=tenant_id,
                target_type=target_type,
                target_id=target_id,
                detail=detail,
                correlation_id=correlation_id,
            )
        )


class DeniedAttemptAuditWriter:
    """Persists denials after the request transaction has been rolled back."""

    def __init__(self, session_factory: Callable[[], Any] | None = None) -> None:
        self._session_factory = session_factory or session_scope

    @contextmanager
    def _session(self) -> Iterator[Any]:
        with self._session_factory() as session:
            yield session

    def record(
        self,
        *,
        action: str,
        actor: Actor,
        tenant_id: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        detail: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> bool:
        """Return True when the denial was persisted; never raise."""
        event = build_event(
            action=action,
            outcome=OUTCOME_DENIED,
            actor=actor,
            tenant_id=tenant_id,
            target_type=target_type,
            target_id=target_id,
            detail=detail,
            correlation_id=correlation_id,
        )

        try:
            with self._session() as session:
                SecurityAuditRepository(session).add(event)
        except Exception:
            SECURITY_AUDIT_WRITE_FAILURES.labels(outcome=OUTCOME_DENIED).inc()
            logger.error(
                "security_audit_write_failed action=%s tenant_id=%s outcome=%s",
                action,
                tenant_id or "-",
                OUTCOME_DENIED,
            )
            return False

        return True


__all__ = [
    "DeniedAttemptAuditWriter",
    "OUTCOME_DENIED",
    "OUTCOME_FAILURE",
    "OUTCOME_SUCCESS",
    "SecurityAuditWriter",
    "build_event",
]
