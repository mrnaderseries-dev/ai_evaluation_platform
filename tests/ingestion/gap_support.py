from __future__ import annotations

import hashlib
import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.entrypoints import composition
from ai_eval_platform.ingestion.delivery_classifier import DeliveryClassifier
from ai_eval_platform.ingestion.dlq import DeadLetterQueue
from ai_eval_platform.ingestion.event_validator import EventValidator, ValidationSuccess
from ai_eval_platform.ingestion.kafka_consumer import KafkaEventConsumer
from ai_eval_platform.ingestion.retry_policy import RetryConfig, RetryPolicy
from ai_eval_platform.ingestion.retry_publisher import RetryPublisher
from ai_eval_platform.storage.coverage_gaps import RefusedEventLedger
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Base,
    CoverageGapOccurrence,
    Run,
    Tenant,
)
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.test_ingestion_db import make_session_scope

AGENT = "agent:agent-1"
WORKER = "worker"


def seed(engine, *runs, tenant_id="t-1"):
    with Session(engine) as db:
        if db.get(Tenant, tenant_id) is None:
            db.add(Tenant(tenant_id=tenant_id, name=tenant_id, slug=tenant_id))
            db.flush()
            db.add(Agent(agent_id=f"agent-{tenant_id}", name="a", tenant_id=tenant_id))
            db.flush()
            db.add(
                AgentVersion(
                    agent_version_id=f"av-{tenant_id}",
                    agent_id=f"agent-{tenant_id}",
                    version="1",
                    tenant_id=tenant_id,
                )
            )
            db.flush()
        for run_id in runs:
            db.add(
                Run(
                    run_id=run_id,
                    agent_id=f"agent-{tenant_id}",
                    agent_version_id=f"av-{tenant_id}",
                    status="running",
                    tenant_id=tenant_id,
                )
            )
        db.commit()


def document(event_id, event_type="model_called", payload=None, **overrides):
    item = {
        "event_id": event_id,
        "schema_version": "1.1",
        "system_id": "gaia-agent",
        "system_version": "1",
        "run_id": "run-1",
        "event_type": event_type,
        "timestamp": "2026-10-04T00:00:00+00:00",
        "producer_id": AGENT,
        "evidence_basis": "CLAIMED",
        "payload": {"model_id": "m"} if payload is None else payload,
    }
    item.update(overrides)
    return {key: value for key, value in item.items() if value is not None}


def encoded(item) -> bytes:
    return json.dumps(item).encode("utf-8")


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def store(engine, *items):
    for item in items:
        result = EventValidator().validate(encoded(item))
        assert isinstance(result, ValidationSuccess), result
        with Session(engine) as session:
            EventRepository(session).insert_from_envelope(result.event)
            session.commit()


def gaps(engine, kind=None):
    with Session(engine, expire_on_commit=False) as session:
        rows = session.scalars(
            select(CoverageGapOccurrence).order_by(
                CoverageGapOccurrence.kind,
                CoverageGapOccurrence.code,
                CoverageGapOccurrence.source_key,
            )
        ).all()
    return [row for row in rows if kind is None or row.kind == kind]


def codes(engine, kind):
    return [row.code for row in gaps(engine, kind)]


def consumer_for(engine, source, producer, *, ledger_scope=None, session_scope=None):
    scope = session_scope or make_session_scope(engine)
    return KafkaEventConsumer(
        consumer=source,
        validator=EventValidator(),
        session_factory=scope,
        handler_factory=composition._handler_factory,
        classifier=DeliveryClassifier(),
        retry_policy=RetryPolicy(RetryConfig(max_attempts=3)),
        retry_publisher=RetryPublisher(producer, "events.retry"),
        dlq=DeadLetterQueue(producer, "events.dlq"),
        refused_events=RefusedEventLedger(ledger_scope or scope),
    )


@pytest.fixture()
def gap_engine():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    seed(engine, "run-1", "run-2")
    try:
        yield engine
    finally:
        engine.dispose()
