"""Agent profiles: strict content, one immutable row per version, no effect on hashes."""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import (
    AgentProfileConflictError,
    AgentProfileRepository,
    profile_content_hash,
)
from ai_eval_platform.storage.models import (
    Agent,
    AgentProfileRecord,
    AgentVersion,
    Base,
    Tenant,
)
from ai_eval_platform.storage.repositories import EntityNotFoundError


def content(**overrides):
    document = {
        "profile_version": "1.0.0",
        "visibility_level": "V2",
        "capabilities": {"tools": "YES", "retrieval": "NO"},
        "tools": [
            {
                "name": "search_docs",
                "purpose_group": "search",
                "effect": "READ",
                "trust_level": "high",
                "max_age_seconds": 3600,
            },
            {"name": "send_email", "purpose_group": "notify"},
        ],
        "required_tools": [{"name": "search_docs", "condition": "always"}],
        "limits": {"max_steps": 20, "max_time_seconds": 60},
        "registered_event_types": ["demo-agent.cache_hit"],
        "fixed_settings": {
            "model": "m-1",
            "prompt_version": "p1",
            "temperature": 0.0,
            "tool_versions": {"search_docs": "1.0"},
        },
    }
    document.update(overrides)
    return document


@pytest.fixture()
def session():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add(Tenant(tenant_id="t-1", name="t-1", slug="t-1"))
        db.flush()
        db.add(Agent(agent_id="agent-1", name="a", tenant_id="t-1"))
        for number in (1, 2):
            db.add(
                AgentVersion(
                    agent_version_id=f"av-{number}",
                    agent_id="agent-1",
                    version=str(number),
                    config={"temperature": 0.2},
                    tenant_id="t-1",
                )
            )
        db.commit()
        yield db
    engine.dispose()


def test_a_tool_without_an_effect_is_write_and_capabilities_default_to_unknown():
    profile = AgentProfile.model_validate(content())

    assert {tool.name: tool.effect.value for tool in profile.tools} == {
        "search_docs": "READ",
        "send_email": "WRITE",
    }
    assert profile.capabilities.model_dump(mode="json") == {
        "tools": "YES",
        "retrieval": "NO",
        "planning": "UNKNOWN",
        "memory": "UNKNOWN",
        "multi_turn": "UNKNOWN",
        "multi_agent": "UNKNOWN",
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"surprise": 1},
        {"profile_version": " "},
        {"visibility_level": "V4"},
        {"capabilities": {"tools": "MAYBE"}},
        {"capabilities": {"tools": True}},
        {"capabilities": {"flying": "YES"}},
        {"tools": [{"name": "a", "effect": "DELETE"}]},
        {"tools": [{"name": "a", "color": "red"}]},
        {"tools": [{"name": "a"}, {"name": "a"}]},
        {"tools": [{"name": "a", "max_age_seconds": -1}]},
        {"required_tools": [{"name": "not-listed", "condition": "always"}]},
        {"required_tools": [{"name": "search_docs"}]},
        {"limits": {"max_steps": 0}},
        {"limits": {"max_steps": "20"}},
        {"registered_event_types": ["cache_hit"]},
        {"registered_event_types": ["a.b", "a.b"]},
        {"fixed_settings": {"temperature": float("nan")}},
        {"fixed_settings": {"api_key": "x"}},
    ],
)
def test_the_schema_is_strict(overrides):
    with pytest.raises(ValidationError):
        AgentProfile.model_validate(content(**overrides))


def test_a_null_effect_is_an_undeclared_effect():
    profile = AgentProfile.model_validate(
        content(tools=[{"name": "search_docs", "effect": None}])
    )
    assert profile.tools[0].effect.value == "WRITE"


def test_the_hash_ignores_list_order_and_sees_every_change():
    base = AgentProfile.model_validate(content())
    shuffled = content()
    shuffled["tools"] = list(reversed(shuffled["tools"]))
    changed = copy.deepcopy(content())
    changed["tools"][1]["effect"] = "READ"

    assert profile_content_hash(AgentProfile.model_validate(shuffled)) == profile_content_hash(base)
    assert profile_content_hash(AgentProfile.model_validate(changed)) != profile_content_hash(base)
    assert len(profile_content_hash(base)) == 64


def test_the_same_content_twice_is_one_row_and_different_content_is_refused(session):
    repository = AgentProfileRepository(session)
    profile = AgentProfile.model_validate(content())

    first = repository.create("av-1", profile)
    again = repository.create("av-1", AgentProfile.model_validate(content()))
    assert again.profile_id == first.profile_id
    assert first.tenant_id == "t-1"
    assert first.content_hash == profile_content_hash(profile)

    with pytest.raises(AgentProfileConflictError) as refused:
        repository.create(
            "av-1", AgentProfile.model_validate(content(visibility_level="V3"))
        )
    assert "V3" not in str(refused.value)

    session.expire_all()
    assert session.scalar(select(func.count()).select_from(AgentProfileRecord)) == 1
    assert repository.get("av-1", "1.0.0") == profile


def test_versions_are_separate_rows_and_reads_are_tenant_scoped(session):
    repository = AgentProfileRepository(session)
    repository.create("av-1", AgentProfile.model_validate(content()))
    repository.create(
        "av-1",
        AgentProfile.model_validate(content(profile_version="1.1.0", visibility_level="V3")),
    )
    repository.create("av-2", AgentProfile.model_validate(content(visibility_level="V1")))

    assert repository.get("av-1", "1.1.0").visibility_level.value == "V3"
    assert repository.get("av-2", "1.0.0").visibility_level.value == "V1"
    assert repository.get("av-1", "1.0.0", tenant_id="t-1") is not None
    assert repository.get("av-1", "1.0.0", tenant_id="t-2") is None
    assert repository.get("av-1", "1.0.0", unowned=True) is None
    assert repository.get("av-1", "9") is None


def test_a_profile_needs_an_existing_agent_version(session):
    with pytest.raises(EntityNotFoundError):
        AgentProfileRepository(session).create(
            "missing", AgentProfile.model_validate(content())
        )


def test_a_profile_never_touches_the_agent_version_config(session):
    AgentProfileRepository(session).create("av-1", AgentProfile.model_validate(content()))
    session.commit()
    session.expire_all()

    assert session.get(AgentVersion, "av-1").config == {"temperature": 0.2}
