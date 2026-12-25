"""``GET /runs/{run_id}/observations`` follows the contract order of events.

The events are written through ``EventRepository.create`` so their
observations are the real projections. The seeded ``obs-a`` row has no source
event; it stays readable and is read as the legacy producer.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ai_eval_platform.storage.models import Event
from ai_eval_platform.storage.repositories import EventRepository

from tests.api import test_tenant_isolation as tenancy

engine = tenancy.engine
seeded = tenancy.seeded
client = tenancy.client

T0 = datetime(2026, 10, 4, tzinfo=timezone.utc)


def _write(engine, tenant_id):
    rows = [
        ("a1", "agent", 1, None),
        ("w1", "worker", 1, None),
        ("a2", "agent", 2, "w1"),
        ("a3", "agent", 3, None),
        ("w2", "worker", 2, "a3"),
    ]
    with Session(engine) as session:
        repository = EventRepository(session)
        for event_id, producer, number, parent in rows:
            repository.create(
                Event(
                    event_id=event_id,
                    schema_version="1.1",
                    system_id="system",
                    run_id="run-a",
                    producer_id=producer,
                    evidence_basis="OBSERVED" if producer == "worker" else "CLAIMED",
                    sequence_number=number,
                    parent_event_id=parent,
                    event_type="model_called",
                    occurred_at=T0,
                    payload={"model_id": "m"},
                    tenant_id=tenant_id,
                )
            )
        session.commit()


def test_observations_are_returned_in_the_contract_order(client, engine, seeded):
    _write(engine, seeded["tenant_a"])
    tenancy._login(client, seeded["tokens"]["user-a"])

    response = client.get(
        "/runs/run-a/observations", headers=tenancy._headers(seeded["tenant_a"])
    )

    assert response.status_code == 200
    sources = [
        row["source_event_id"]
        for row in response.json()
        if row["source_event_id"] != "event-a"
    ]
    assert sources == ["a1", "w1", "a2", "a3", "w2"]
    assert "obs-a" in [row["observation_id"] for row in response.json()]


def test_observation_pages_follow_the_same_order(client, engine, seeded):
    _write(engine, seeded["tenant_a"])
    tenancy._login(client, seeded["tokens"]["user-a"])
    headers = tenancy._headers(seeded["tenant_a"])

    pages = [
        [
            row["observation_id"]
            for row in client.get(
                f"/runs/run-a/observations?limit=2&offset={offset}",
                headers=headers,
            ).json()
        ]
        for offset in (0, 2, 4)
    ]
    whole = [
        row["observation_id"]
        for row in client.get("/runs/run-a/observations", headers=headers).json()
    ]

    assert [item for page in pages for item in page] == whole
