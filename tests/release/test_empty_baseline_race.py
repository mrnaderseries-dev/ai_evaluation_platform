from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_eval_platform.orchestration.api_trigger import EMPTY_BASELINE_PREFIX, ApiTriggerService
from ai_eval_platform.storage.models import Agent, AgentVersion

AGENT = "race-agent"
BASELINE = f"{EMPTY_BASELINE_PREFIX}{AGENT}"


def _plan():
    return SimpleNamespace(agent_id=AGENT, from_agent_version_id=BASELINE, to_agent_version_id="race-candidate")


def _service(session_factory):
    return ApiTriggerService(session_factory=session_factory, invoker=None)


def _seed(session_factory, *, baseline_agent=AGENT, status="internal-baseline"):
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT, name="Race"))
        if baseline_agent != AGENT:
            session.add(Agent(agent_id=baseline_agent, name="Other"))
        session.add(
            AgentVersion(
                agent_version_id=BASELINE,
                agent_id=baseline_agent,
                version="0.0.0-empty-baseline",
                status=status,
                config={},
            )
        )


def _lose_the_race(monkeypatch):
    original_get = Session.get
    calls = {"count": 0}

    def get(self, entity, ident, *args, **kwargs):
        if entity is AgentVersion and ident == BASELINE:
            calls["count"] += 1
            if calls["count"] == 1:
                return None
        return original_get(self, entity, ident, *args, **kwargs)

    monkeypatch.setattr(Session, "get", get)
    return calls


def test_a_baseline_inserted_concurrently_is_reused(session_factory, monkeypatch):
    _seed(session_factory)
    calls = _lose_the_race(monkeypatch)

    _service(session_factory)._ensure_baseline_version(_plan())

    assert calls["count"] == 2
    with session_factory() as session:
        assert session.query(AgentVersion).filter_by(agent_version_id=BASELINE).count() == 1


def test_a_conflicting_row_under_the_baseline_id_is_not_accepted(session_factory, monkeypatch):
    _seed(session_factory, status="registered")
    _lose_the_race(monkeypatch)

    with pytest.raises(IntegrityError):
        _service(session_factory)._ensure_baseline_version(_plan())


def test_the_baseline_is_created_once_without_a_race(session_factory):
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT, name="Race"))

    service = _service(session_factory)
    service._ensure_baseline_version(_plan())
    service._ensure_baseline_version(_plan())

    with session_factory() as session:
        row = session.get(AgentVersion, BASELINE)
        assert row.status == "internal-baseline"
        assert session.query(AgentVersion).filter_by(agent_version_id=BASELINE).count() == 1
