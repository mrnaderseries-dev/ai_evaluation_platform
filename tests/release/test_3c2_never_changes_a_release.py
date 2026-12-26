"""Item 1 to 6 of phase 3C-2 leave decisions, hashes and metric values as recorded before them."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.ingestion.event_validator import EventValidator
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import Event, PersistedSignal, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.gap_support import document, encoded
from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION
from tests.release.semantics4_support import Invoker
from tests.release.test_gaps_never_change_a_release import (
    SEMANTICS,
    _measured,
    _release,
)

RECORDED = {
    "2.0.0": "a7de631e44c3273b337579ad4cfbada45d82bbadf7efdd6c2cfa0b48c99f958b",
    "3.0.0": "f5d283ee62cc0e2e46545aba75345da8ce98804488e08c6308f39e5ae11576f3",
    "4.0.0": "f1a0a9de1603beb431d34411353b99ec84f694722a42089a12f14308c7ef6f94",
}


class PlanningInvoker(Invoker):
    def __init__(self, session_factory):
        super().__init__()
        self.session_factory = session_factory

    def invoke(self, **kwargs):
        with self.session_factory() as session:
            run_id = session.scalar(select(Run.run_id).where(Run.status == "running"))
            if session.scalar(select(func.count()).select_from(Event)) == 1:
                for version in (BASELINE_VERSION, CANDIDATE_VERSION):
                    AgentProfileRepository(session).create(version, AgentProfile(
                        profile_version="1", visibility_level="V3", adapter_version="a1",
                        limits={"max_events": 100, "max_payload_bytes": 100_000},
                    ))
            key = run_id[:30]
            for name, payload in (
                ("plan_created", {"plan_id": "p", "steps": [{"step_id": "s", "description": "d"}]}),
                ("memory_read", {"memory_key": "k", "source": None, "age_seconds": None, "found": False}),
                ("memory_written", {"memory_key": "k", "source": "s", "replaced": False}),
                ("plan_changed", {"plan_id": "p", "added_steps": [], "removed_step_ids": ["s"],
                                  "reordered_step_ids": [], "reason": "r"}),
            ):
                item = document(
                    f"{key}:{name}", name, payload, run_id=run_id, producer_id="adapter",
                    derived_from=[f"{key}:plan_changed-later", f"{run_id}:final"],
                )
                EventRepository(session).insert_from_envelope(EventValidator().validate(encoded(item)).event)
        return super().invoke(**kwargs)


@pytest.mark.parametrize(
    ("semantics", "rules", "plan"),
    [pytest.param(item.id, *item.values[:2], id=item.id) for item in SEMANTICS],
)
@pytest.mark.parametrize("busy", [False, True])
def test_decision_reasons_and_metric_values_are_those_recorded(session_factory, semantics, rules, plan, busy):
    invoker = PlanningInvoker(session_factory) if busy else Invoker()
    outcome = _release(session_factory, rules(), plan(), invoker, profile=False)
    measured = _measured(session_factory)
    assert content_hash([list(map(str, outcome)), [list(map(str, row)) for row in measured]]) == RECORDED[semantics]
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(PersistedSignal)) == 0
        planned = session.scalar(
            select(func.count()).select_from(Event).where(Event.event_type.in_(("plan_created", "memory_read")))
        )
        assert planned == (120 if busy else 0)
        assert not any(session.scalars(select(Run.events_refused_by_limit)))
