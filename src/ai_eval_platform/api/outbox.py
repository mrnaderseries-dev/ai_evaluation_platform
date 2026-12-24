"""Operator view of the transactional outbox.

The outbox is the reason a persisted decision is eventually published. When it
is healthy that is invisible; when it is not, the failure must not be invisible
too. ``GET /outbox/backlog`` reports:

* ``pending`` — rows waiting to be published;
* ``exhausted`` — rows that used up ``max_attempts`` and will not be retried
  without intervention (these are the ones that would otherwise be silently
  missing from the broker);
* ``oldest_pending_at`` — how far behind the relay is;
* ``relay_enabled`` — always ``false`` for the API, because the relay runs as
  a separate process. It distinguishes "nothing to publish" from "nothing is
  publishing in this process".

Read-only: it counts rows and never publishes, retries or mutates anything.
"""

from __future__ import annotations

from collections.abc import Generator

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ai_eval_platform.api.models import OutboxBacklogResponse
from ai_eval_platform.ingestion.outbox import max_attempts_from_environment
from ai_eval_platform.storage.postgres import get_session
from ai_eval_platform.storage.repositories import OutboxEventRepository

router = APIRouter(prefix="/outbox", tags=["outbox"])


def _session() -> Generator[Session, None, None]:
    session = get_session()
    try:
        yield session
    finally:
        session.close()


@router.get("/backlog", response_model=OutboxBacklogResponse)
def get_outbox_backlog(
    session: Session = Depends(_session),
) -> OutboxBacklogResponse:
    max_attempts = max_attempts_from_environment()
    repository = OutboxEventRepository(session)

    return OutboxBacklogResponse(
        pending=repository.count_pending(),
        exhausted=repository.count_exhausted(max_attempts),
        oldest_pending_at=repository.oldest_pending_created_at(),
        max_attempts=max_attempts,
        relay_enabled=False,
    )
