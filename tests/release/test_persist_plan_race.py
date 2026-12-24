from __future__ import annotations

import pytest

from ai_eval_platform.release.domain import ReleasePersistenceError
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.storage.models import PersistedEvaluationPlan
from ai_eval_platform.storage.repositories import PersistedEvaluationPlanRepository
from tests.release.conftest import build_plan


def _service(session_factory):
    return ReleaseEvaluationService(session_factory=session_factory, executor=FixtureAgentExecutor())


def _lose_the_race(monkeypatch):
    original_get = PersistedEvaluationPlanRepository.get
    calls = {"count": 0}

    def get(self, plan_id):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return original_get(self, plan_id)

    monkeypatch.setattr(PersistedEvaluationPlanRepository, "get", get)
    return calls


def test_a_plan_inserted_concurrently_with_the_same_content_is_reused(session_factory, monkeypatch):
    plan = build_plan()
    first = _service(session_factory).persist_plan(plan)
    calls = _lose_the_race(monkeypatch)

    second = _service(session_factory).persist_plan(plan)

    assert calls["count"] == 2
    assert second.plan_id == first.plan_id
    assert second.content_hash == first.content_hash
    with session_factory() as session:
        assert session.query(PersistedEvaluationPlan).count() == 1


def test_a_plan_inserted_concurrently_with_different_content_is_refused(session_factory, monkeypatch):
    plan = build_plan()
    _service(session_factory).persist_plan(plan)
    with session_factory() as session:
        row = session.get(PersistedEvaluationPlan, plan.plan_id)
        row.content_hash = "0" * 64
    _lose_the_race(monkeypatch)

    with pytest.raises(ReleasePersistenceError, match="different content"):
        _service(session_factory).persist_plan(plan)


def test_a_plan_inserted_concurrently_for_another_tenant_is_refused(session_factory, monkeypatch):
    from ai_eval_platform.storage.models import Tenant

    with session_factory() as session:
        session.add(Tenant(tenant_id="tenant-x", name="X", slug="tenant-x"))
    plan = build_plan()
    _service(session_factory).persist_plan(plan, tenant_id="tenant-x")
    _lose_the_race(monkeypatch)

    with pytest.raises(ReleasePersistenceError, match="different tenant"):
        _service(session_factory).persist_plan(plan)
