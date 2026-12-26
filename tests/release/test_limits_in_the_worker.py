"""A limit on the worker path: the run fails as other refused steps do, and never looks complete."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.plan_executor import AgentAnswer
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.release.service import ReleaseExecutionError
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import CoverageGapOccurrence, Event, Run

from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION, build_plan
from tests.release.semantics4_support import evaluators


class Agent:
    def invoke(self, **_kwargs):
        return AgentAnswer(
            content="4", latency_ms=1, model_name="m", model_version="1",
            model_provider="p", input_tokens=5, output_tokens=1,
        )


@pytest.mark.parametrize(
    ("limits", "code"),
    [({"max_events": 1}, "EVENT_LIMIT_EXCEEDED"), ({"max_payload_bytes": 5}, "PAYLOAD_LIMIT_EXCEEDED")],
)
def test_a_step_above_a_limit_fails_the_run_and_leaves_its_lifecycle(session_factory, seeded, limits, code):
    with session_factory() as session:
        for version in (BASELINE_VERSION, CANDIDATE_VERSION):
            AgentProfileRepository(session).create(
                version, AgentProfile(profile_version="1", visibility_level="V1", limits=limits)
            )
    trigger = ApiTriggerService(session_factory=session_factory, invoker=Agent(), evaluators=evaluators())
    start = trigger.begin(build_plan())
    with pytest.raises(ReleaseExecutionError):
        trigger.execute(start.execution_id)

    with session_factory() as session:
        (run,) = session.scalars(select(Run)).all()
        assert (run.status, run.completeness, run.events_refused_by_limit) == ("failed", "INCOMPLETE", True)
        assert run.error_type == "EvaluationExecutionError"
        kinds = {event.event_type: event.payload for event in session.scalars(select(Event))}
        assert set(kinds) == {"run_started", "run_failed"}
        assert kinds["run_failed"]["stop_reason"] == "INVALID_OUTPUT"
        gaps = {(row.kind, row.code, row.stage) for row in session.scalars(select(CoverageGapOccurrence))}
        assert ("EVENT_REFUSED", code, "agent_output") in gaps
        assert ("RUN_INCOMPLETE", "EVENTS_REFUSED_BY_LIMIT", "completeness") in gaps
