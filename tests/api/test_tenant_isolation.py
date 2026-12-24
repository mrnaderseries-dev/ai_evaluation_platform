"""Tenant isolation, driven through the HTTP routes and the real repositories.

Every request carries either a session cookie plus an explicit tenant header or
a tenant-bound deployment key. The tests cover the cases the audit called out:
a foreign id is indistinguishable from a missing one, writes are owned by the
verified scope, a shared key cannot cross tenants, and unowned legacy rows are
not reachable through a tenant scope.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from ai_eval_platform.api import evaluations as evaluations_module
from ai_eval_platform.api import rca as rca_module
from ai_eval_platform.api import release_routes as release_module
from ai_eval_platform.api import runs as runs_module
from ai_eval_platform.api.main import create_app
from ai_eval_platform.api.security import API_KEY_ENV
from ai_eval_platform.api.tenant_access import TENANT_KEY_ENV
from ai_eval_platform.security.session import (
    SESSION_COOKIE_NAME,
    SessionPolicy,
    hash_token,
)
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Base,
    Event,
    EventObservation,
    OIDCIdentity,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    PersistedSignal,
    Run,
    User,
)
from ai_eval_platform.storage.repositories import EventRepository
from ai_eval_platform.tenancy.service import TenancyService

ISSUER = "https://idp.example.test"
NOW = datetime.now(timezone.utc)
POLICY = SessionPolicy(ttl_seconds=600, cookie_secure=False)


@pytest.fixture()
def engine(tmp_path):
    eng = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'tenancy.db'}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(eng)

    try:
        yield eng
    finally:
        eng.dispose()


@contextmanager
def unit_of_work(engine):
    with Session(engine, expire_on_commit=False, autoflush=False) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def _override_session(engine):
    def factory():
        with unit_of_work(engine) as session:
            yield session

    return factory


def _session_factory(engine):
    def factory():
        return unit_of_work(engine)

    return factory


@pytest.fixture()
def seeded(engine):
    with Session(engine) as session:
        for user_id in ("user-a", "user-b"):
            session.add(User(user_id=user_id, display_name=user_id, status="active"))
            session.add(
                OIDCIdentity(
                    identity_id=f"identity-{user_id}",
                    user_id=user_id,
                    issuer=ISSUER,
                    subject=f"subject-{user_id}",
                    email=f"{user_id}@example.test",
                    email_verified=True,
                )
            )

        session.commit()
        service = TenancyService(session)
        tenant_a = service.create_tenant(
            slug="alpha", name="Alpha", owner_user_id="user-a"
        ).tenant_id
        tenant_b = service.create_tenant(
            slug="beta", name="Beta", owner_user_id="user-b"
        ).tenant_id
        session.commit()

        tokens = {}
        for user_id, tenant_id in (("user-a", tenant_a), ("user-b", tenant_b)):
            user = session.get(User, user_id)
            identity = session.scalar(
                select(OIDCIdentity).where(OIDCIdentity.user_id == user_id)
            )
            token, _ = service.issue_session(
                user=user, identity=identity, policy=POLICY
            )
            tokens[user_id] = token

        session.add(Agent(agent_id="agent-a", name="agent-a", tenant_id=tenant_a))
        session.add(Agent(agent_id="agent-b", name="agent-b", tenant_id=tenant_b))
        session.add(
            Run(
                run_id="run-a",
                agent_id="agent-a",
                status="completed",
                tenant_id=tenant_a,
            )
        )
        session.add(
            Run(
                run_id="run-b",
                agent_id="agent-b",
                status="completed",
                tenant_id=tenant_b,
            )
        )
        session.add(
            Run(
                run_id="run-legacy",
                agent_id="agent-a",
                status="completed",
                tenant_id=None,
            )
        )

        for suffix, tenant_id in (("a", tenant_a), ("b", tenant_b)):
            session.add(
                EventObservation(
                    observation_id=f"obs-{suffix}",
                    source_event_id=f"event-{suffix}",
                    projection_version="1",
                    agent_id=f"agent-{suffix}",
                    run_id=f"run-{suffix}",
                    event_type="model_called",
                    system_id="system",
                    occurred_at=NOW,
                    observed_at=NOW,
                    sequence_number=1,
                    attributes={},
                    tenant_id=tenant_id,
                )
            )
            session.add(
                PersistedSignal(
                    signal_id=f"signal-{suffix}",
                    origin="base_observation",
                    source_event_id=f"event-{suffix}",
                    projection_version="1",
                    agent_id=f"agent-{suffix}",
                    signal_type="base",
                    scope="run",
                    run_id=f"run-{suffix}",
                    detected_at=NOW,
                    payload={},
                    payload_type="base",
                    tenant_id=tenant_id,
                )
            )

        session.add(
            PersistedEvaluationPlan(
                plan_id="plan-a",
                agent_id="agent-a",
                agent_type="agentic_rag",
                from_agent_version_id="v0",
                to_agent_version_id="v1",
                change_id="change-a",
                strategy_name="agentic_rag",
                strategy_version="1.0",
                policy_version="1.0.0",
                status="executing",
                content_hash="hash",
                plan_payload={},
                tenant_id=tenant_a,
            )
        )
        session.add(
            PersistedPlanExecution(
                execution_id="exec-a",
                plan_id="plan-a",
                status="running",
                evaluation_run_ids=[],
                tenant_id=tenant_a,
            )
        )
        session.add(
            AgentVersion(
                agent_version_id="version-b",
                agent_id="agent-b",
                version="v1",
                tenant_id=tenant_b,
            )
        )
        session.commit()

    return {"tenant_a": tenant_a, "tenant_b": tenant_b, "tokens": tokens}


@pytest.fixture()
def client(engine, seeded, monkeypatch):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    monkeypatch.delenv(TENANT_KEY_ENV, raising=False)
    application = create_app()
    application.state.identity_runtime = SimpleNamespace(session_policy=POLICY)

    override = _override_session(engine)
    for module in (runs_module, evaluations_module, rca_module, release_module):
        application.dependency_overrides[module._session] = override
    application.dependency_overrides[release_module._session_factory] = (
        _session_factory(engine)
    )

    yield TestClient(application)
    application.dependency_overrides.clear()


def _login(client, token: str) -> None:
    client.cookies.set(SESSION_COOKIE_NAME, token, path="/")


def _headers(tenant_id: str) -> dict[str, str]:
    return {"X-Tenant-ID": tenant_id}


def test_a_member_reads_observations_and_signals_in_their_tenant(
    client, seeded
):
    _login(client, seeded["tokens"]["user-a"])

    observations = client.get(
        "/runs/run-a/observations", headers=_headers(seeded["tenant_a"])
    )
    signals = client.get(
        "/runs/run-a/signals", headers=_headers(seeded["tenant_a"])
    )

    assert observations.status_code == 200
    assert [row["observation_id"] for row in observations.json()] == ["obs-a"]
    assert signals.status_code == 200
    assert [row["signal_id"] for row in signals.json()] == ["signal-a"]


def test_every_foreign_read_is_a_404_not_a_403(client, seeded):
    _login(client, seeded["tokens"]["user-b"])

    for path in (
        "/runs/run-a/observations",
        "/runs/run-a/signals",
        f"/evaluations/exec-a/comparisons",
        f"/evaluations/exec-a/regressions",
        f"/evaluations/exec-a/decisions",
        "/api/v1/executions/exec-a",
    ):
        response = client.get(path, headers=_headers(seeded["tenant_b"]))
        assert response.status_code == 404, path

    # Knowing the foreign id but presenting the wrong tenant header is still
    # the same answer.
    foreign_header = client.get(
        "/runs/run-a/observations", headers=_headers(seeded["tenant_b"])
    )
    assert foreign_header.status_code == 404


def test_a_missing_tenant_header_is_refused(client, seeded):
    _login(client, seeded["tokens"]["user-a"])

    assert client.get("/runs/run-a/observations").status_code == 400


def test_registration_owns_the_agent_and_version(client, seeded, engine):
    _login(client, seeded["tokens"]["user-a"])

    response = client.post(
        "/api/v1/agents/versions",
        headers=_headers(seeded["tenant_a"]),
        json={"agent_id": "agent-new", "version": "v1"},
    )

    assert response.status_code == 201, response.text

    with Session(engine) as session:
        agent = session.get(Agent, "agent-new")
        version = session.get(
            AgentVersion, response.json()["agent_version_id"]
        )
        assert agent.tenant_id == seeded["tenant_a"]
        assert version.tenant_id == seeded["tenant_a"]


def test_a_foreign_agent_id_cannot_be_reused_or_read(client, seeded, engine):
    _login(client, seeded["tokens"]["user-b"])

    response = client.post(
        "/api/v1/agents/versions",
        headers=_headers(seeded["tenant_b"]),
        json={"agent_id": "agent-a", "version": "v2"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Not found."

    with Session(engine) as session:
        assert (
            session.scalar(
                select(AgentVersion).where(
                    AgentVersion.agent_id == "agent-a",
                    AgentVersion.version == "v2",
                )
            )
            is None
        )


def test_trigger_refuses_a_version_from_another_tenant(client, seeded):
    _login(client, seeded["tokens"]["user-a"])

    response = client.post(
        "/api/v1/evaluations/trigger",
        headers=_headers(seeded["tenant_a"]),
        json={"agent_version_id": "version-b"},
    )

    assert response.status_code == 404


def test_a_tenant_bound_key_is_limited_to_that_tenant(
    client, seeded, monkeypatch
):
    client.cookies.clear()
    monkeypatch.setenv(API_KEY_ENV, "deployment-key")
    monkeypatch.setenv(TENANT_KEY_ENV, seeded["tenant_a"])
    headers = {
        "Authorization": "Bearer deployment-key",
        "X-Tenant-ID": seeded["tenant_a"],
    }

    assert client.get("/runs/run-a/observations", headers=headers).status_code == 200
    assert client.get("/runs/run-b/observations", headers=headers).status_code == 404

    foreign_header = dict(headers, **{"X-Tenant-ID": seeded["tenant_b"]})
    assert (
        client.get("/runs/run-a/observations", headers=foreign_header).status_code
        == 404
    )


def test_a_key_without_a_binding_is_not_a_wildcard(client, seeded, monkeypatch):
    client.cookies.clear()
    monkeypatch.setenv(API_KEY_ENV, "deployment-key")
    monkeypatch.delenv(TENANT_KEY_ENV, raising=False)

    response = client.get(
        "/runs/run-a/observations",
        headers={
            "Authorization": "Bearer deployment-key",
            "X-Tenant-ID": seeded["tenant_a"],
        },
    )

    assert response.status_code == 403


def test_legacy_rows_are_invisible_to_a_tenant_but_reachable_in_dev(
    client, seeded, monkeypatch
):
    _login(client, seeded["tokens"]["user-a"])

    assert (
        client.get(
            "/runs/run-legacy/observations", headers=_headers(seeded["tenant_a"])
        ).status_code
        == 404
    )

    client.cookies.clear()
    client.app.state.identity_runtime = None
    monkeypatch.delenv(API_KEY_ENV, raising=False)

    assert client.get("/runs/run-legacy/observations").status_code == 200


def test_ingestion_children_inherit_the_run_tenant(engine, seeded):
    with Session(engine) as session:
        run = session.get(Run, "run-a")
        event = EventRepository(session).create_many(
            [
                Event(
                    event_id="event-inherited",
                    run_id=run.run_id,
                    sequence_number=99,
                    event_type="model_called",
                    occurred_at=NOW,
                    payload={
                        "model_id": "m",
                        "latency_ms": 10,
                    },
                )
            ]
        )[0]
        session.commit()

        event_tenant = event.tenant_id
        observation = session.scalar(
            select(EventObservation).where(
                EventObservation.source_event_id == "event-inherited"
            )
        )
        signal = session.scalar(
            select(PersistedSignal).where(
                PersistedSignal.source_event_id == "event-inherited"
            )
        )
        observation_tenant = observation.tenant_id if observation else None
        signal_tenant = signal.tenant_id if signal else None

    assert event_tenant == seeded["tenant_a"]
    assert observation is not None
    assert observation_tenant == seeded["tenant_a"]
    assert signal is not None
    assert signal_tenant == seeded["tenant_a"]


def test_a_parent_version_from_another_tenant_is_refused_as_not_found(
    client, seeded, engine
):
    _login(client, seeded["tokens"]["user-a"])
    headers = _headers(seeded["tenant_a"])

    foreign = client.post(
        "/api/v1/agents/versions",
        headers=headers,
        json={
            "agent_id": "agent-a",
            "version": "v-foreign-parent",
            "parent_version_id": "version-b",
        },
    )
    missing = client.post(
        "/api/v1/agents/versions",
        headers=headers,
        json={
            "agent_id": "agent-a",
            "version": "v-missing-parent",
            "parent_version_id": "missing-version",
        },
    )

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json() == {"detail": "Not found."}

    with Session(engine) as session:
        versions = list(
            session.scalars(
                select(AgentVersion).where(
                    AgentVersion.agent_id == "agent-a",
                    AgentVersion.version.in_(
                        ("v-foreign-parent", "v-missing-parent")
                    ),
                )
            )
        )
        assert versions == []
