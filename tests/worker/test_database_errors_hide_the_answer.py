"""A database error in the middle of a run puts the answer in no log and not in the job."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import select, text

from ai_eval_platform.infrastructure.sqlite import create_engine_for_sqlite
from ai_eval_platform.storage.models import Base, PersistedPlanExecution

from tests.ingestion.test_ingestion_db import make_session_scope
from tests.release.semantics4_support import seed
from tests.worker.answer_storage_support import played, reply, shape

ANSWER = "ZEBRA-ANSWER 42"
REFUSE = {
    "runs": "BEFORE UPDATE OF final_answer ON runs WHEN NEW.final_answer IS NOT NULL",
    "events": "BEFORE INSERT ON events WHEN NEW.event_type = 'answer_generated'",
    "results": "BEFORE INSERT ON evaluation_results",
}


def no_trace_of_the_answer(factory, caplog):
    with factory() as session:
        jobs = [
            {column.key: getattr(job, column.key) for column in PersistedPlanExecution.__table__.columns}
            for job in session.scalars(select(PersistedPlanExecution))
        ]
    logged = "".join(f"{item.getMessage()} {item.__dict__} {item.exc_text}" for item in caplog.records)
    assert jobs and all(job["error_message"] for job in jobs) and logged
    assert "ZEBRA" not in repr(jobs) and "ZEBRA" not in logged


@pytest.mark.parametrize("place", REFUSE)
def test_the_answer_is_in_no_log_and_not_in_the_job(tmp_path, caplog, place):
    engine = create_engine_for_sqlite(f"sqlite+pysqlite:///{(tmp_path / 'x.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = make_session_scope(engine)
    seed(factory, n=10)
    with factory() as session:
        session.execute(text(f"CREATE TRIGGER refuse {REFUSE[place]} BEGIN SELECT RAISE(ABORT, 'refused by a test'); END"))
    with caplog.at_level(logging.DEBUG):
        found = played(factory, reply({"content": ANSWER}))
    if place != "results":
        assert shape(found)[0] == "WORKER_LOST"
    assert "refused by a test" in found.job.error_message
    no_trace_of_the_answer(factory, caplog)
    engine.dispose()
