from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.evaluation.plan_executor import AgentToolCall
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import CoverageGapOccurrence, Run

from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION, engine, session_factory
from tests.release.privacy_support import ToolInvoker
from tests.release.test_gaps_never_change_a_release import SEMANTICS, _measured, _release, second_factory


class ProfiledInvoker(ToolInvoker):
    def __init__(self, session_factory, *tools):
        super().__init__(tool_calls=(AgentToolCall(name="calc", result="ok", latency_ms=1),))
        self.session_factory = session_factory
        self.tools = tools

    def invoke(self, **kwargs):
        if not self.questions:
            with self.session_factory() as session:
                for version in (BASELINE_VERSION, CANDIDATE_VERSION):
                    AgentProfileRepository(session).create(version, AgentProfile(
                        profile_version="1", visibility_level="V1", tools=[{"name": name} for name in self.tools],
                    ))
        return super().invoke(**kwargs)


@pytest.mark.parametrize(
    ("rules", "plan"), [pytest.param(*item.values[:2], id=item.id) for item in SEMANTICS]
)
def test_an_undeclared_tool_changes_no_run_metric_or_decision(session_factory, second_factory, rules, plan):
    known = _release(session_factory, rules(), plan(), ProfiledInvoker(session_factory, "calc"), profile=False)
    unknown = _release(second_factory, rules(), plan(), ProfiledInvoker(second_factory, "search"), profile=False)
    assert unknown == known
    assert content_hash(list(map(str, _measured(second_factory)))) == content_hash(list(map(str, _measured(session_factory))))

    def ledger(factory):
        with factory() as session:
            return [
                row.run_id for row in session.scalars(select(CoverageGapOccurrence))
                if row.kind == "TOOL_UNDECLARED"
            ], list(session.execute(select(Run.status, Run.completeness)))

    quiet, quiet_runs = ledger(session_factory)
    noted, noted_runs = ledger(second_factory)
    assert quiet == [] and len(noted) == len(set(noted)) == 60
    assert noted_runs == quiet_runs and {tuple(row) for row in noted_runs} == {("completed", "COMPLETE")}
