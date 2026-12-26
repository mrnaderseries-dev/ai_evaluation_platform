"""Contract 8.1: the owner closes a gap, and a gap that returns after a fix is a regression."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.storage.coverage_gaps import (
    CoverageGapRepository,
    GapKind,
    GapOccurrence,
)
from ai_eval_platform.storage.gap_resolutions import (
    GapResolutionRepository,
    GapStatus,
    Resolution,
)
from ai_eval_platform.storage.models import CoverageGapResolution
from ai_eval_platform.storage.repositories import EntityNotFoundError

from tests.ingestion.gap_support import gap_engine, seed

T0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
VERSION = "av-t-1"
KIND, CODE = GapKind.EVENT_REFUSED, "INVALID_ENVELOPE"


class Ledger:
    def __init__(self, engine):
        self.engine = engine

    def seen(self, day, key, *, kind=KIND, code=CODE, version=VERSION, tenant="t-1"):
        with Session(self.engine) as session:
            CoverageGapRepository(session, clock=lambda: T0 + timedelta(days=day)).record([
                GapOccurrence(kind=kind, code=code, stage="s", source_key=key,
                              agent_version_id=version, tenant_id=tenant)
            ])
            session.commit()

    def close(self, day, resolution=Resolution.FIX_AGENT, *, kind=KIND, code=CODE, version=VERSION, **values):
        with Session(self.engine, expire_on_commit=False) as session:
            row = GapResolutionRepository(session, clock=lambda: T0 + timedelta(days=day)).resolve(
                version, kind, code, resolution,
                reason=values.pop("reason", "done"), resolved_by=values.pop("resolved_by", "owner"), **values,
            )
            session.commit()
            return row

    def states(self, **scope):
        with Session(self.engine) as session:
            return GapResolutionRepository(session).states(**(scope or {"tenant_id": "t-1"}))

    def status(self):
        (state,) = self.states()
        return state.status


@pytest.fixture()
def ledger(gap_engine):
    return Ledger(gap_engine)


def test_a_gap_is_open_until_it_is_resolved(ledger):
    ledger.seen(0, "a")
    ledger.seen(1, "b")
    (state,) = ledger.states()
    assert (state.agent_version_id, state.kind, state.code, state.count) == (VERSION, KIND.value, CODE, 2)
    assert (state.status, state.resolution, state.reason, state.resolved_by) == (GapStatus.OPEN, None, None, None)
    assert state.last_seen - state.first_seen == timedelta(days=1)


@pytest.mark.parametrize("resolution", list(Resolution))
def test_every_resolution_closes_and_says_why_who_and_when(ledger, resolution):
    ledger.seen(0, "a")
    row = ledger.close(1, resolution, reason="because", resolved_by="nader")
    assert row.tenant_id == "t-1"
    (state,) = ledger.states()
    assert (state.status, state.resolution, state.reason, state.resolved_by) == (
        GapStatus.CLOSED, resolution, "because", "nader",
    )
    assert state.resolved_at.replace(tzinfo=timezone.utc) == T0 + timedelta(days=1)


@pytest.mark.parametrize("resolution", list(Resolution))
def test_only_a_fix_can_regress(ledger, resolution):
    ledger.seen(0, "a")
    ledger.close(1, resolution)
    ledger.seen(2, "b")
    fixes = {Resolution.FIX_AGENT, Resolution.FIX_ADAPTER}
    assert ledger.status() is (GapStatus.REGRESSED if resolution in fixes else GapStatus.CLOSED)


def test_a_late_redelivery_of_an_old_occurrence_does_not_reopen(ledger):
    ledger.seen(0, "a")
    ledger.close(1)
    ledger.seen(5, "a")
    assert ledger.status() is GapStatus.CLOSED
    assert ledger.states()[0].count == 1


def test_an_occurrence_at_the_moment_of_the_fix_is_not_newer(ledger):
    ledger.seen(1, "a")
    ledger.close(1)
    assert ledger.status() is GapStatus.CLOSED


def test_the_latest_resolution_counts_and_the_earlier_one_stays(ledger, gap_engine):
    ledger.seen(0, "a")
    ledger.close(1)
    ledger.seen(2, "b")
    assert ledger.status() is GapStatus.REGRESSED
    ledger.close(3, Resolution.FIX_ADAPTER)
    assert ledger.status() is GapStatus.CLOSED
    ledger.seen(4, "c")
    assert ledger.status() is GapStatus.REGRESSED
    ledger.close(5, Resolution.NOT_NOW)
    ledger.seen(6, "d")
    assert ledger.status() is GapStatus.CLOSED
    with Session(gap_engine) as session:
        assert len(session.scalars(select(CoverageGapResolution)).all()) == 3


def test_a_resolution_touches_only_its_own_kind_code_and_version(ledger, gap_engine):
    seed(gap_engine, "run-9", tenant_id="t-2")
    ledger.seen(0, "a")
    ledger.seen(0, "b", code="OTHER")
    ledger.seen(0, "a", kind=GapKind.RUN_INCOMPLETE)
    ledger.seen(0, "c", version="av-t-2", tenant="t-2")
    ledger.seen(0, "d", version=None, tenant=None)
    ledger.close(1)
    closed = [s for s in ledger.states(limit=50) if s.status is GapStatus.CLOSED]
    assert [(s.agent_version_id, s.kind, s.code) for s in closed] == [(VERSION, KIND.value, CODE)]
    assert len(ledger.states(limit=50)) == 5
    assert [s.agent_version_id for s in ledger.states(tenant_id="t-2")] == ["av-t-2"]
    assert [s.agent_version_id for s in ledger.states(unowned=True)] == [None]
    assert len(ledger.states(agent_version_id=VERSION)) == 3


def test_the_most_frequent_gap_comes_first(ledger):
    ledger.seen(0, "a", code="A_RARE")
    for key in "xyz":
        ledger.seen(0, key, code="Z_FREQUENT")
    assert [s.code for s in ledger.states()] == ["Z_FREQUENT", "A_RARE"]


def test_a_gap_that_was_never_seen_or_belongs_to_another_tenant_cannot_be_closed(ledger):
    with pytest.raises(EntityNotFoundError):
        ledger.close(1)
    ledger.seen(0, "a")
    for wrong in ({"code": "OTHER"}, {"version": "nope"}, {"tenant_id": "t-2"}, {"unowned": True}):
        with pytest.raises(EntityNotFoundError):
            ledger.close(1, **wrong)


@pytest.mark.parametrize(
    "values", [{"reason": ""}, {"reason": " \n"}, {"reason": "x" * 501}, {"resolved_by": " "}, {"resolved_by": "x" * 256}]
)
def test_a_reason_and_a_name_are_required_and_short(ledger, values):
    ledger.seen(0, "a")
    with pytest.raises(ValueError):
        ledger.close(1, **values)


def test_an_unknown_resolution_is_refused(ledger):
    ledger.seen(0, "a")
    with pytest.raises(ValueError):
        ledger.close(1, "FIXED")
