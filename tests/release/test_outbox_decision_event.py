"""A recorded decision and its outbox row are written together.

The outbox only means something if the queue entry is part of the same
transaction as the decision: a decision that committed without a queued
publication is exactly the "persisted evidence is silently missing" failure.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.ingestion.outbox import (
    DECISION_EVENT_ID_PREFIX,
    DECISION_EVENT_TYPE,
)
from ai_eval_platform.release import ReleasePersistenceError
from ai_eval_platform.storage.models import OutboxEvent, PolicyDecision

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    build_plan,
    engine,
    seeded,
    session_factory,
)
from tests.release.test_release_slice import correct_answers, make_service


def count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def test_a_recorded_decision_queues_one_publication(session_factory, seeded):
    service = make_service(session_factory, answers=correct_answers())

    result = service.run(build_plan(), idempotency_key="outbox-1")

    with session_factory() as session:
        (row,) = session.scalars(select(OutboxEvent))

    assert row.status == "pending"
    assert row.event_id == f"{DECISION_EVENT_ID_PREFIX}{result.decision_id}"
    assert row.aggregate_type == "policy_decision"
    assert row.aggregate_id == result.decision_id
    assert row.message_key == result.execution_id
    assert row.attempts == 0

    payload = dict(row.payload)
    assert payload["event_type"] == DECISION_EVENT_TYPE
    assert payload["decision_id"] == result.decision_id
    assert payload["execution_id"] == result.execution_id
    assert payload["evidence_bundle_id"] == result.bundle_id
    assert payload["outcome"] == result.outcome
    assert payload["rule_id"] == result.rule_id
    assert payload["reasons"] == list(result.reasons)

    with session_factory() as session:
        decision = session.get(PolicyDecision, result.decision_id)

    # The envelope carries the hash the decision row recorded, not one rebuilt
    # here, so a consumer can detect a policy change between the two.
    assert payload["policy_content_hash"] == decision.details["policy_content_hash"]


def test_repeating_the_decision_does_not_queue_a_second_publication(
    session_factory, seeded
):
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(build_plan(), idempotency_key="outbox-2")

    again = service.decide(result.bundle_id)

    assert again.decision_id == result.decision_id
    assert count(session_factory, PolicyDecision) == 1
    assert count(session_factory, OutboxEvent) == 1


def test_a_failure_to_queue_rolls_the_decision_back(
    session_factory, seeded, monkeypatch
):
    class ExplodingOutboxRepository:
        def __init__(self, session):
            self.session = session

        def enqueue(self, **kwargs):
            raise RuntimeError("simulated outbox write failure")

    monkeypatch.setattr(
        "ai_eval_platform.release.service.OutboxEventRepository",
        ExplodingOutboxRepository,
    )

    service = make_service(session_factory, answers=correct_answers())

    with pytest.raises(ReleasePersistenceError, match="queue the decision event"):
        service.run(build_plan(), idempotency_key="outbox-3")

    # Neither half of the pair survived: no decision, and no orphan publication.
    assert count(session_factory, PolicyDecision) == 0
    assert count(session_factory, OutboxEvent) == 0
