"""A profile says how WRITE tools are kept away from real data, without touching stored profiles."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import (
    AgentProfileConflictError,
    AgentProfileRepository,
    profile_content,
    profile_content_hash,
)
from ai_eval_platform.storage.models import AgentProfileRecord, utc_now

from tests.ingestion.gap_support import gap_engine
from tests.storage.test_profile_limits_and_adapter import FULL, SMALL, STORED_BY_3C1, VERSION

WRITE_TOOL = {"name": "cancel_order", "effect": "WRITE"}
READ_TOOL = {"name": "find_order", "effect": "READ"}


def _profile(version="1", **content):
    return AgentProfile(profile_version=version, visibility_level="V1", **content)


def _stored(engine, *profiles):
    with Session(engine) as session:
        repository = AgentProfileRepository(session)
        for profile in profiles:
            repository.create(VERSION, profile)
        session.commit()
        return repository.unhandled_write_tools(VERSION)


@pytest.mark.parametrize(
    ("content", "recorded"),
    [
        (SMALL, "9360adb8730c2738270b278071dd827c057325c2fe5db4d5af05394354fded0b"),
        (FULL, "b3107304b0f32062fcfbc611ccbbcc8c4b83cf5557b10b9a8fc8a854e75735d0"),
    ],
)
def test_a_profile_without_write_handling_hashes_as_before(content, recorded):
    explicit = AgentProfile(**content, write_handling=None)
    assert profile_content_hash(explicit) == profile_content_hash(AgentProfile(**content)) == recorded
    assert "write_handling" not in profile_content(explicit)


def test_a_stored_profile_with_an_undeclared_write_tool_still_loads_and_does_not_conflict(gap_engine):
    old = {**STORED_BY_3C1, "tools": [
        {"name": "mail", "purpose_group": None, "effect": "WRITE", "trust_level": None, "max_age_seconds": None}
    ]}
    with Session(gap_engine) as session:
        session.add(AgentProfileRecord(
            profile_id="old", tenant_id="t-1", agent_version_id=VERSION, profile_version="1",
            content=old, content_hash=content_hash(old), created_at=utc_now(),
        ))
        session.commit()
        repository = AgentProfileRepository(session)
        loaded = repository.get(VERSION, "1", tenant_id="t-1")
        assert loaded.write_handling is None
        assert profile_content(loaded) == old
        assert repository.create(VERSION, loaded).profile_id == "old"
        assert repository.unhandled_write_tools(VERSION) == ("mail",)


@pytest.mark.parametrize("handling", ["STAND_IN", "ISOLATED_COPY"])
def test_the_declaration_is_content_and_is_read_back(gap_engine, handling):
    profile = _profile(tools=[WRITE_TOOL], write_handling=handling)
    assert profile_content_hash(profile) != profile_content_hash(_profile(tools=[WRITE_TOOL]))
    assert _stored(gap_engine, profile) == ()
    with Session(gap_engine) as session:
        repository = AgentProfileRepository(session)
        assert repository.get(VERSION, "1", tenant_id="t-1") == profile
        with pytest.raises(AgentProfileConflictError):
            repository.create(VERSION, _profile(tools=[WRITE_TOOL]))


@pytest.mark.parametrize("value", ["", "stand_in", "NONE", "REAL", True])
def test_any_other_declaration_is_refused(value):
    with pytest.raises(ValidationError):
        _profile(tools=[WRITE_TOOL], write_handling=value)


@pytest.mark.parametrize(
    ("tools", "expected"),
    [
        ([WRITE_TOOL, READ_TOOL], ("cancel_order",)),
        ([{"name": "undeclared"}], ("undeclared",)),
        ([{"name": "nothing", "effect": None}], ("nothing",)),
        ([READ_TOOL], ()),
        ([], ()),
    ],
)
def test_an_undeclared_effect_counts_as_write(gap_engine, tools, expected):
    assert _stored(gap_engine, _profile(tools=tools)) == expected


def test_no_profile_names_no_tool(gap_engine):
    assert _stored(gap_engine) == ()


@pytest.mark.parametrize("newest_is_declared", [True, False])
def test_only_the_newest_profile_counts(gap_engine, newest_is_declared):
    declared = {"tools": [WRITE_TOOL], "write_handling": "STAND_IN"}
    contents = [{"tools": [WRITE_TOOL]}, declared]
    if not newest_is_declared:
        contents.reverse()
    names = _stored(gap_engine, *(_profile(str(n), **content) for n, content in enumerate(contents)))
    assert names == (() if newest_is_declared else ("cancel_order",))


@pytest.mark.parametrize(
    "change",
    [
        {"tools": [{"name": "raw"}]},
        {"tools": [{"name": "raw", "effect": "read"}]},
        {"tools": [{"name": "raw", "effect": "WRITE"}], "write_handling": "TRUST_ME"},
    ],
)
def test_stored_content_that_no_schema_checked_is_not_trusted(gap_engine, change):
    content = {**STORED_BY_3C1, **change}
    with Session(gap_engine) as session:
        session.add(AgentProfileRecord(
            profile_id="raw", tenant_id="t-1", agent_version_id=VERSION, profile_version="1",
            content=content, content_hash=content_hash(content), created_at=utc_now(),
        ))
        session.commit()
        assert AgentProfileRepository(session).unhandled_write_tools(VERSION) == ("raw",)
