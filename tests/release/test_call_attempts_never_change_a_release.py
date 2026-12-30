"""Rows about agent calls change no decision, no reason, no metric value and no stored hash."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.storage.agent_call_attempts import (
    AttemptCause,
    AttemptResult,
    close_attempt,
    close_lost_attempts,
    open_attempt,
)
from ai_eval_platform.storage.models import AgentCallAttempt, Base, Run

from tests.release.semantics4_support import NOW, Invoker
from tests.release.test_3c2_never_changes_a_release import RECORDED
from tests.release.test_gaps_never_change_a_release import SEMANTICS, _measured, _release
from tests.release.test_run_evidence_release import plan5, rules5

RECORDED_BEFORE_0027 = RECORDED | {
    "5.0.0": "9a23772109c8887f2e664f2988698d4111024732c8f5cccde65c5a3b9bc45104",
}
CASES = [
    *(pytest.param(item.id, *item.values[:2], id=item.id) for item in SEMANTICS),
    pytest.param("5.0.0", rules5, plan5, id="5.0.0"),
]


def _open(session, run, case_id, cause):
    return open_attempt(
        session, run_id=run.run_id, execution_id=run.metadata_json["evaluation_execution_id"],
        case_id=case_id, cause=cause, started_at=NOW,
    )


class RecordingInvoker(Invoker):
    def __init__(self, session_factory):
        super().__init__()
        self.session_factory = session_factory

    def invoke(self, **kwargs):
        case_id = f"case-{int(kwargs['question'].split()[2]):03d}"
        with self.session_factory() as session:
            run = session.scalar(select(Run).where(Run.status == "running"))
            for cause, code in ((AttemptCause.FIRST, "SERVICE_UNAVAILABLE"), (AttemptCause.HTTP, None)):
                attempt = _open(session, run, case_id, cause)
                close_attempt(
                    session, attempt.attempt_id, AttemptResult(failure_code=code),
                    ended_at=NOW + timedelta(seconds=1),
                )
        return super().invoke(**kwargs)


def _other_tables(session_factory):
    with session_factory() as session:
        return {
            name: sorted(map(repr, session.execute(select(table))))
            for name, table in Base.metadata.tables.items()
            if name != AgentCallAttempt.__tablename__
        }


@pytest.mark.parametrize(("semantics", "rules", "plan"), CASES)
def test_a_decision_and_its_hashes_stay_as_recorded(session_factory, semantics, rules, plan):
    outcome = _release(session_factory, rules(), plan(), RecordingInvoker(session_factory), profile=False)
    measured = _measured(session_factory)
    found = content_hash([list(map(str, outcome)), [list(map(str, row)) for row in measured]])
    assert (outcome[3], found) == (semantics, RECORDED_BEFORE_0027[semantics])

    decided = _other_tables(session_factory)
    assert decided["policy_decisions"] and decided["evidence_bundles"]
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(AgentCallAttempt)) == 120
        run = session.scalar(select(Run).order_by(Run.run_id).limit(1))
        _open(session, run, "case-001", AttemptCause.PERSON)
        assert close_lost_attempts(session, run.run_id, found_at=NOW + timedelta(seconds=9)) == 1
    assert _other_tables(session_factory) == decided
