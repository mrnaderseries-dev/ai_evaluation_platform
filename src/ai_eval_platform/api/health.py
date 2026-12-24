"""Liveness and readiness probes.

``/health/live`` answers without any dependency, as before. ``/health/ready``
now checks the database with a bounded statement timeout and reports whether the
outbox is draining; it names states, never connection strings or error text. The
API does not open a broker connection, so Kafka is reported as configured or
not configured rather than guessed from a probe the API would then have to own.
"""

from __future__ import annotations

import os

from fastapi import APIRouter, Response
from sqlalchemy import text

from ai_eval_platform.storage.postgres import check_connection, get_session

router = APIRouter(tags=["health"])

READINESS_TIMEOUT_SECONDS = 2.0
KAFKA_ENV = "KAFKA_BOOTSTRAP_SERVERS"


@router.get("/health/live")
def liveness() -> dict[str, str]:
    return {"status": "ok"}


def _outbox_status() -> str:
    try:
        from ai_eval_platform.ingestion.outbox import (
            max_attempts_from_environment,
        )
        from ai_eval_platform.storage.repositories import OutboxEventRepository

        session = get_session()

        try:
            session.execute(text("SELECT 1"))
            repository = OutboxEventRepository(session)
            exhausted = repository.count_exhausted(
                max_attempts_from_environment()
            )
            pending = repository.count_pending()
        finally:
            session.close()

        if exhausted:
            return "degraded"

        return "ok" if pending else "empty"
    except Exception:
        return "unknown"


def _kafka_status() -> str:
    return "configured" if os.getenv(KAFKA_ENV, "").strip() else "not_configured"


@router.get("/health/ready")
def readiness(response: Response) -> dict[str, object]:
    database_ready = check_connection(timeout_seconds=READINESS_TIMEOUT_SECONDS)
    checks = {
        "database": "ok" if database_ready else "unavailable",
        "outbox": _outbox_status() if database_ready else "unknown",
        "kafka": _kafka_status(),
    }

    if not database_ready:
        response.status_code = 503
        return {"status": "not_ready", "checks": checks}

    return {"status": "ready", "checks": checks}
