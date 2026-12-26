"""Optional profile fields added in 3C-2 leave every stored profile as it was."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import (
    AgentProfileConflictError,
    AgentProfileRepository,
    profile_content_hash,
)
from ai_eval_platform.storage.models import AgentProfileRecord, utc_now

from tests.ingestion.gap_support import document, gap_engine, gaps, store

VERSION = "av-t-1"
SMALL = {"profile_version": "1", "visibility_level": "V0"}
FULL = {
    "profile_version": "2026.1", "visibility_level": "V2", "capabilities": {"tools": "YES"},
    "tools": [
        {"name": "search", "purpose_group": "lookup", "effect": "READ", "trust_level": "high", "max_age_seconds": 60},
        {"name": "mail"},
    ],
    "required_tools": [{"name": "search", "condition": "always"}],
    "limits": {"max_steps": 10, "max_time_seconds": 2.5},
    "registered_event_types": ["demo.step"],
    "fixed_settings": {"model": "m", "temperature": 0.0, "tool_versions": {"search": "1"}},
}
UNKNOWN = "UNKNOWN"
STORED_BY_3C1 = {
    "profile_version": "1", "visibility_level": "V0",
    "capabilities": dict.fromkeys(
        ("tools", "retrieval", "planning", "memory", "multi_turn", "multi_agent"), UNKNOWN
    ),
    "tools": [], "required_tools": [], "limits": {"max_steps": None, "max_time_seconds": None},
    "registered_event_types": [],
    "fixed_settings": {"model": None, "prompt_version": None, "temperature": None, "tool_versions": None},
}


@pytest.mark.parametrize(
    ("content", "recorded"),
    [
        (SMALL, "9360adb8730c2738270b278071dd827c057325c2fe5db4d5af05394354fded0b"),
        (FULL, "b3107304b0f32062fcfbc611ccbbcc8c4b83cf5557b10b9a8fc8a854e75735d0"),
    ],
)
def test_a_profile_without_the_new_fields_hashes_as_before_this_phase(content, recorded):
    assert profile_content_hash(AgentProfile(**content)) == recorded
    explicit = {**content, "adapter_version": None}
    explicit["limits"] = {**content.get("limits", {}), "max_events": None, "max_payload_bytes": None}
    assert profile_content_hash(AgentProfile(**explicit)) == recorded


def test_a_row_stored_by_3c1_is_read_and_created_again_without_a_conflict(gap_engine):
    digest = content_hash(STORED_BY_3C1)
    with Session(gap_engine) as session:
        session.add(
            AgentProfileRecord(
                profile_id="old", tenant_id="t-1", agent_version_id=VERSION, profile_version="1",
                content=STORED_BY_3C1, content_hash=digest, created_at=utc_now(),
            )
        )
        session.commit()
        repository = AgentProfileRepository(session)
        assert repository.get(VERSION, "1", tenant_id="t-1") == AgentProfile(**SMALL)
        assert repository.create(VERSION, AgentProfile(**SMALL)).profile_id == "old"
        with pytest.raises(AgentProfileConflictError):
            repository.create(VERSION, AgentProfile(**SMALL, adapter_version="a1"))


@pytest.mark.parametrize(
    "change", [{"adapter_version": "a1"}, {"limits": {"max_events": 5}}, {"limits": {"max_payload_bytes": 5}}]
)
def test_each_new_field_is_content_and_is_read_back(gap_engine, change):
    profile = AgentProfile(**SMALL, **change)
    assert profile_content_hash(profile) != profile_content_hash(AgentProfile(**SMALL))
    with Session(gap_engine) as session:
        repository = AgentProfileRepository(session)
        repository.create(VERSION, profile)
        session.commit()
        session.expire_all()
        assert repository.get(VERSION, "1", tenant_id="t-1") == profile


@pytest.mark.parametrize(
    "change",
    [
        {"adapter_version": ""}, {"adapter_version": " a"}, {"adapter_version": "a" * 101},
        {"limits": {"max_events": 0}}, {"limits": {"max_events": True}}, {"limits": {"max_events": "5"}},
        {"limits": {"max_payload_bytes": 0}}, {"limits": {"max_payload_bytes": 1.5}},
    ],
)
def test_a_bad_value_is_refused(change):
    with pytest.raises(ValidationError):
        AgentProfile(**SMALL, **change)


def test_a_gap_names_the_adapter_version_of_the_profile(gap_engine):
    with Session(gap_engine) as session:
        AgentProfileRepository(session).create(VERSION, AgentProfile(**SMALL, adapter_version="a1"))
        session.commit()
    store(gap_engine, document("u", "demo.step", {}))
    (row,) = gaps(gap_engine)
    assert (row.profile_version, row.adapter_version) == ("1", "a1")
