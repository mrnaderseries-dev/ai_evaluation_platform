from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from ai_eval_platform.storage.agent_call_attempts import AttemptCause, open_attempt
from ai_eval_platform.storage.models import (
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
)

from tests.ingestion.gap_support import seed

START = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def later(seconds):
    return START + timedelta(seconds=seconds)


def seed_execution(engine, *runs, tenant_id="t-1", cases=("a", "b")):
    seed(engine, *runs, tenant_id=tenant_id)
    with Session(engine) as session:
        session.add(
            PersistedEvaluationPlan(
                plan_id=f"plan-{tenant_id}",
                agent_id=f"agent-{tenant_id}",
                agent_type="rag",
                from_agent_version_id=f"av-{tenant_id}",
                to_agent_version_id=f"av-{tenant_id}",
                change_id="change",
                strategy_name="s",
                strategy_version="1",
                policy_version="p",
                content_hash="h" * 64,
                plan_payload={},
                tenant_id=tenant_id,
            )
        )
        session.add(Dataset(dataset_id=f"ds-{tenant_id}", name=f"ds-{tenant_id}", tenant_id=tenant_id))
        session.flush()
        session.add(
            PersistedPlanExecution(
                execution_id=f"exec-{tenant_id}",
                plan_id=f"plan-{tenant_id}",
                status="running",
                evaluation_run_ids=[],
                tenant_id=tenant_id,
            )
        )
        session.add(
            DatasetVersion(
                dataset_version_id=f"dv-{tenant_id}",
                dataset_id=f"ds-{tenant_id}",
                version="1",
                case_count=len(cases),
                tenant_id=tenant_id,
            )
        )
        session.flush()
        for case in cases:
            session.add(
                EvaluationCase(
                    case_id=f"case-{case}-{tenant_id}",
                    dataset_version_id=f"dv-{tenant_id}",
                    question="What is 1 + 1?",
                    tenant_id=tenant_id,
                )
            )
        session.commit()


def begin(session, run_id="run-1", case="a", cause=AttemptCause.FIRST, started_at=START, tenant_id="t-1"):
    return open_attempt(
        session,
        run_id=run_id,
        execution_id=f"exec-{tenant_id}",
        case_id=f"case-{case}-{tenant_id}",
        cause=cause,
        started_at=started_at,
    )
