"""Rows of investigations change no decision, no reason, no metric value and no stored hash."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.investigation import ControlKind, Experiment, FailingVersion, RequestOutcome
from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.storage.case_investigations import (
    ControlCase,
    claim_investigation,
    close_request,
    create_investigation,
    finish_with_verdict,
    open_request,
)
from ai_eval_platform.storage.models import Base, CaseInvestigation, EvaluationCase, InvestigationRequest, Run

from tests.release.conftest import BASELINE_VERSION
from tests.release.semantics4_support import NOW, Invoker
from tests.release.test_call_attempts_never_change_a_release import CASES, RECORDED_BEFORE_0027
from tests.release.test_gaps_never_change_a_release import _measured, _release
from tests.storage.investigation_support import SERVER_ERROR

REQUESTS_WHILE_DECIDING = 20
OWN_TABLES = {CaseInvestigation.__tablename__, InvestigationRequest.__tablename__}


def _codes():
    return {"failure_code": "SERVER_ERROR", "stop_reason": "AGENT_ERROR"}


def _finished_rows(run, case):
    row = CaseInvestigation(
        investigation_id=f"i-{run.run_id}"[:64], execution_id=run.metadata_json["evaluation_execution_id"],
        run_id=run.run_id, case_id=case.case_id, dataset_version_id=case.dataset_version_id,
        failing_version_id=run.agent_version_id, failing_version="NEW", control_kind="NONE",
        cases_asked=1, cases_answered=0, **_codes(), created_at=NOW, state="FINISHED",
        verdict_code="SUSPECT_NEW_VERSION", origin="OBSERVED", started_at=NOW, ended_at=NOW,
    )
    request = InvestigationRequest(
        investigation_id=row.investigation_id, experiment="SAME_CASE", request_number=1, case_id=case.case_id,
        agent_version_id=run.agent_version_id, started_at=NOW, ended_at=NOW, outcome="FAILED", **_codes(),
    )
    return row, request


class InvestigatedInvoker(Invoker):
    def __init__(self, session_factory):
        super().__init__()
        self.session_factory = session_factory
        self.asked = 0

    def invoke(self, **kwargs):
        with self.session_factory() as session:
            run = session.scalar(select(Run).where(Run.status == "running"))
            case = session.get(EvaluationCase, f"case-{int(kwargs['question'].split()[2]):03d}")
            row, request = _finished_rows(run, case)
            session.add(row)
            session.flush()
            if self.asked < REQUESTS_WHILE_DECIDING:
                session.add(request)
                self.asked += 1
        return super().invoke(**kwargs)


def _other_tables(session_factory):
    with session_factory() as session:
        return {
            name: sorted(map(repr, session.execute(select(table))))
            for name, table in Base.metadata.tables.items() if name not in OWN_TABLES
        }


def _add_failed_run(session_factory):
    with session_factory() as session:
        done = session.scalar(select(Run).where(Run.agent_version_id != BASELINE_VERSION).order_by(Run.run_id).limit(1))
        session.add(Run(
            run_id="failed", agent_id=done.agent_id, agent_version_id=done.agent_version_id, status="failed",
            started_at=NOW, metadata_json=dict(done.metadata_json),
        ))
        return done.metadata_json["evaluation_execution_id"]


def _investigate(session_factory, execution_id):
    with session_factory() as session:
        create_investigation(
            session, run_id="failed", execution_id=execution_id, case_id="case-001", other_version_id=BASELINE_VERSION,
            failing_version=FailingVersion.NEW, original=SERVER_ERROR, created_at=NOW,
            control=ControlCase(ControlKind.ANSWERED_BEFORE, "case-002", cases_asked=2, cases_answered=1),
        )
        lease = claim_investigation(session, owner="worker", lease_seconds=60, now=NOW)
        request = open_request(session, lease, Experiment.CONTROL_CASE, started_at=NOW)
        close_request(
            session, lease, request.request_id, RequestOutcome.FAILED, failure=SERVER_ERROR,
            ended_at=NOW + timedelta(seconds=1),
        )
        return finish_with_verdict(session, lease, ended_at=NOW + timedelta(seconds=2)).code


@pytest.mark.parametrize(("semantics", "rules", "plan"), CASES)
def test_a_decision_and_its_hashes_stay_as_recorded(session_factory, semantics, rules, plan):
    outcome = _release(session_factory, rules(), plan(), InvestigatedInvoker(session_factory), profile=False)
    measured = _measured(session_factory)
    found = content_hash([list(map(str, outcome)), [list(map(str, row)) for row in measured]])
    assert (outcome[3], found) == (semantics, RECORDED_BEFORE_0027[semantics])
    with session_factory() as session:
        rows = [session.scalar(select(func.count()).select_from(model)) for model in (CaseInvestigation, InvestigationRequest)]
        assert rows == [60, REQUESTS_WHILE_DECIDING]

    execution_id = _add_failed_run(session_factory)
    decided = _other_tables(session_factory)
    assert decided["policy_decisions"] and decided["evidence_bundles"]
    assert _investigate(session_factory, execution_id) == "SUSPECT_ENVIRONMENT"
    assert _other_tables(session_factory) == decided
