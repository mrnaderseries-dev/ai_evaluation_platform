"""Contract 8, TOOL_UNDECLARED: one gap for each run and tool that the newest profile does not name."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage import coverage_gaps
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import Event, Run

from tests.ingestion.gap_support import document, gap_engine, gaps, seed, store

KIND = "TOOL_UNDECLARED"
CODE = "TOOL_NOT_IN_PROFILE"
SECRET_TOOL = "zqx7marker tool"


def profile(engine, *tools, version="1", agent_version="av-t-1"):
    with Session(engine) as session:
        AgentProfileRepository(session).create(agent_version, AgentProfile(
            profile_version=version, visibility_level="V2", adapter_version="a1",
            tools=[{"name": name} for name in tools],
        ))
        session.commit()


def called(event_id, tool, *, run_id="run-1", number=1, call_id=None):
    return document(event_id, "tool_called", {"tool_id": "id", "tool_name": tool, "call_id": call_id or event_id},
                    run_id=run_id, sequence_number=number)


def completed(event_id, tool, *, run_id="run-1", number=2, call_id="c"):
    return document(event_id, "tool_completed", {
        "tool_id": "id", "tool_name": tool, "call_id": call_id, "success": True, "latency_ms": 1, "result": "r",
        "error_code": None, "unknown_fields": ["error_code"], "tool_version": "1",
    }, run_id=run_id, sequence_number=number)


def test_an_undeclared_tool_is_one_gap_for_each_run_and_tool(gap_engine):
    profile(gap_engine, "search")
    store(
        gap_engine,
        called("a", "other"), called("b", "other", number=2), completed("c", "other", number=3, call_id="a"),
        called("d", "third", number=4), called("e", "search", number=5),
        called("f", "other", run_id="run-2"),
    )
    rows = gaps(gap_engine, KIND)
    assert sorted((row.run_id, row.code) for row in rows) == [("run-1", CODE), ("run-1", CODE), ("run-2", CODE)]
    assert {(row.agent_version_id, row.profile_version, row.adapter_version, row.tenant_id) for row in rows} == {
        ("av-t-1", "1", "a1", "t-1")
    }


def test_a_result_without_its_call_counts_as_use(gap_engine):
    profile(gap_engine, "search")
    store(gap_engine, completed("c", "other"))
    assert len(gaps(gap_engine, KIND)) == 1


def test_a_redelivery_adds_nothing(gap_engine):
    profile(gap_engine)
    store(gap_engine, called("a", "other"), called("a", "other"))
    assert len(gaps(gap_engine, KIND)) == 1


def test_no_profile_means_no_gap(gap_engine):
    store(gap_engine, called("a", "other"))
    assert gaps(gap_engine, KIND) == []


def test_the_newest_profile_counts(gap_engine):
    profile(gap_engine, "search")
    profile(gap_engine, "search", "other", version="2")
    store(gap_engine, called("a", "other"))
    assert gaps(gap_engine, KIND) == []
    profile(gap_engine, "search", version="3")
    store(gap_engine, called("b", "other", run_id="run-2"))
    assert [row.profile_version for row in gaps(gap_engine, KIND)] == ["3"]


def test_the_profile_of_another_version_is_not_used(gap_engine):
    seed(gap_engine, "run-9", tenant_id="t-2")
    profile(gap_engine, "search", agent_version="av-t-2")
    store(gap_engine, called("a", "other"))
    assert gaps(gap_engine, KIND) == []


def test_the_tool_name_is_in_no_column_of_the_ledger(gap_engine):
    profile(gap_engine)
    store(gap_engine, called("a", SECRET_TOOL))
    (row,) = gaps(gap_engine, KIND)
    values = [str(getattr(row, column.key)) for column in row.__table__.columns]
    assert not any("zqx7marker" in value for value in values)
    assert len(row.source_key) == 64


def test_a_failing_ledger_changes_neither_the_event_nor_the_run(gap_engine, monkeypatch):
    profile(gap_engine)

    def broken(*_args, **_kwargs):
        raise RuntimeError("ledger down")

    monkeypatch.setattr(AgentProfileRepository, "latest_tool_names", broken)
    store(gap_engine, called("a", "other"))
    with Session(gap_engine) as session:
        assert session.scalar(select(func.count()).select_from(Event)) == 1
        assert session.get(Run, "run-1").status == "running"
    assert gaps(gap_engine, KIND) == []


def test_a_database_error_in_the_savepoint_keeps_the_event(gap_engine, monkeypatch):
    profile(gap_engine)
    monkeypatch.setattr(coverage_gaps, "TOOL_NOT_IN_PROFILE", "not a stable name")
    store(gap_engine, called("a", "other"))
    with Session(gap_engine) as session:
        assert session.scalar(select(func.count()).select_from(Event)) == 1
    assert gaps(gap_engine, KIND) == []
