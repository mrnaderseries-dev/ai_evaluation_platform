"""One answer through the whole worker, with the text rules of PostgreSQL applied to SQLite."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from types import SimpleNamespace

from sqlalchemy import create_engine, event, select
from sqlalchemy.pool import StaticPool

from ai_eval_platform.storage.models import AgentCallAttempt, Base, Event, PersistedPlanExecution, Run
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.test_agent_failure_codes import answer, serving
from tests.evaluation.test_http_invoker import invoker
from tests.ingestion.test_ingestion_db import make_session_scope
from tests.release.conftest import build_plan
from tests.release.semantics4_support import TENANT, seed
from tests.worker.dying_worker import trigger

BAD_ESCAPE = re.compile(r"\\u0000|\\ud[89ab][0-9a-f]{2}(?!\\ud[c-f])|(?<!\\ud[89ab][0-9a-f]{2})\\ud[c-f]")


def _refuse_like_postgres(tenant_owned):
    def check(_connection, _cursor, statement, parameters, _context, many):
        for row in parameters if many else [parameters]:
            for value in row:
                if not isinstance(value, str):
                    continue
                if "\x00" in value:
                    raise ValueError("PostgreSQL text fields cannot contain NUL")
                if tenant_owned and statement.startswith("INSERT INTO events") and BAD_ESCAPE.search(value.replace("\\\\", "")):
                    raise ValueError("unsupported Unicode escape sequence in to_jsonb(NEW)")
                if tenant_owned and statement.startswith("INSERT INTO events") and re.search(r"[:\[ ](NaN|-?Infinity)[,\]}]", value):
                    raise ValueError("invalid input syntax for type json")
    return check


@contextmanager
def database_like_postgres(tenant_id=None):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", future=True,
        connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = make_session_scope(engine)
    seed(factory, n=10, tenant_id=tenant_id)
    event.listen(engine, "before_cursor_execute", _refuse_like_postgres(tenant_id is not None))
    try:
        yield factory
    finally:
        engine.dispose()


def reply(document):
    return answer(200, document if isinstance(document, bytes) else json.dumps(document).encode())


def played(factory, *replies, tenant_id=None):
    started = trigger(factory, SimpleNamespace(), "api").begin(build_plan(), tenant_id=tenant_id)
    with serving(*replies) as (url, _seen):
        EvaluationWorker(session_factory=factory, service=trigger(factory, invoker(url), "w")).run_once()
    with factory() as session:
        row = session.scalars(select(AgentCallAttempt).order_by(AgentCallAttempt.started_at, AgentCallAttempt.attempt_id)).first()
        events = [(item.event_type, item.payload) for item in session.scalars(select(Event).where(Event.run_id == row.run_id))]
        return SimpleNamespace(
            row=row, run=session.get(Run, row.run_id), events=events,
            job=session.get(PersistedPlanExecution, started.execution_id),
            stop=next((payload["stop_reason"] for name, payload in events if name in ("run_completed", "run_failed")), None),
        )


def shape(found):
    row = found.row
    return row.failure_code, row.detail_code, row.detail_field, row.reached_agent, found.run.status, found.stop


__all__ = ["TENANT", "database_like_postgres", "played", "reply", "shape"]
