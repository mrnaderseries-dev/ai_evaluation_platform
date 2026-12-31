from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode
from ai_eval_platform.evaluation.investigation import ControlKind, FailingVersion, SeenFailure
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.case_investigations import ControlCase, claim_investigation, create_investigation
from ai_eval_platform.storage.models import AgentVersion, Dataset, DatasetVersion, EvaluationCase, Run

from tests.storage.attempt_support import START, seed_execution

SERVER_ERROR = SeenFailure(failure_code=AgentFailureCode.SERVER_ERROR, stop_reason=StopReason.AGENT_ERROR)
BEFORE = ControlKind.ANSWERED_BEFORE
CASES = tuple("abcdefgh")
RUNS = tuple(f"run-{case}" for case in CASES)


def seed_failed_runs(engine, tenant_id="t-1", runs=RUNS):
    seed_execution(engine, *runs, tenant_id=tenant_id, cases=(*CASES, "control"))
    with Session(engine) as session:
        session.add(
            AgentVersion(
                agent_version_id=f"other-{tenant_id}", agent_id=f"agent-{tenant_id}", version="2", tenant_id=tenant_id
            )
        )
        session.execute(update(Run).where(Run.run_id.in_(runs)).values(status="failed"))
        session.commit()


def seed_dataset_without_owner(engine):
    with Session(engine) as session:
        session.add(Dataset(dataset_id="ds-free", name="ds-free"))
        session.flush()
        session.add(DatasetVersion(dataset_version_id="dv-free", dataset_id="ds-free", version="1", case_count=2))
        session.flush()
        for case in ("a", "control"):
            session.add(EvaluationCase(case_id=f"case-{case}-free", dataset_version_id="dv-free", question="1 + 1?"))
        session.commit()


def control(kind=BEFORE, case="case-control-t-1", asked=3, answered=2):
    return ControlCase(kind=kind, case_id=case, cases_asked=asked, cases_answered=answered)


def create(session, case="a", tenant_id="t-1", **changes):
    values = {
        "run_id": f"run-{case}", "execution_id": f"exec-{tenant_id}", "case_id": f"case-{case}-{tenant_id}",
        "failing_version": FailingVersion.NEW, "other_version_id": f"other-{tenant_id}",
        "control": control(case=f"case-control-{tenant_id}"), "original": SERVER_ERROR, "created_at": START,
    }
    return create_investigation(session, **(values | changes))


def claim(session, owner="worker-1", now=START, seconds=60):
    return claim_investigation(session, owner=owner, lease_seconds=seconds, now=now)
