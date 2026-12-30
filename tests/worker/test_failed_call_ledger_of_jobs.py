"""Through the whole worker: the ledger changes no decision, and nothing the agent sent is kept beside a refusal."""

from __future__ import annotations

import json
import logging

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.storage.models import AgentCallAttempt, Base, CoverageGapOccurrence, EvaluationResult, PolicyDecision, Run
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.repeat_support import declare
from tests.evaluation.test_agent_failure_codes import answer, serving
from tests.evaluation.test_http_invoker import invoker
from tests.evaluation.test_run_attempts import _refuse_inserts
from tests.ingestion.test_ingestion_db import make_session_scope
from tests.integration.postgres_support import seed_release_data
from tests.worker.dying_worker import trigger
from tests.worker.test_stuck_failed_jobs import _begin, _job

FIELD = "sk_live_FIELD_77"
VALUE = "sk_live_VALUE_77"


@pytest.fixture()
def new_factory():
    engines = []

    def create():
        engine = create_engine(
            "sqlite+pysqlite:///:memory:", future=True,
            connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        engines.append(engine)
        Base.metadata.create_all(engine)
        factory = make_session_scope(engine)
        seed_release_data(factory)
        return factory

    yield create
    for engine in engines:
        engine.dispose()


def good(request):
    content = str(2 * int(json.loads(request)["question"].split()[2]))
    return answer(200, json.dumps({
        "content": content, "citations": ["doc-1"], "context_resources": ["doc-1", "doc-2"],
        "context_contents": [f"The answer is {content}.", "Unrelated text."],
    }).encode())


def outcome(factory):
    with factory() as session:
        runs = {row.run_id: row for row in session.scalars(select(Run))}
        (decision,) = session.scalars(select(PolicyDecision))
        measured = sorted(
            (runs[row.run_id].agent_version_id, row.case_id, row.metric_name, str(row.score), str(row.passed))
            for row in session.scalars(select(EvaluationResult)) if row.metric_name != "latency"
        )
        answers = sorted((run.agent_version_id, run.status, run.final_answer, run.completeness) for run in runs.values())
        return (decision.outcome, decision.rule_id, (decision.details or {}).get("reasons"), content_hash([measured, answers]))


def test_a_failure_and_a_broken_ledger_leave_answers_and_decision_the_same(new_factory):
    outcomes, entries = [], []
    for replies, broken in (((good,), False), ((answer(503), good), False), ((answer(503), good), True)):
        factory = new_factory()
        declare(factory)
        execution_id = _begin(factory)
        if broken:
            _refuse_inserts(factory, "coverage_gap_occurrences", "NEW.kind = 'AGENT_CALL_FAILED'")
        with serving(*replies) as (url, _seen):
            worker = EvaluationWorker(session_factory=factory, service=trigger(factory, invoker(url), "w"))
            assert worker.run_once().completed == 1
        assert _job(factory, execution_id)[:2] == ("completed", 0)
        outcomes.append(outcome(factory))
        with factory() as session:
            entries.append([
                row.code for row in session.scalars(select(CoverageGapOccurrence)) if row.kind == "AGENT_CALL_FAILED"
            ])
    assert outcomes[0] == outcomes[1] == outcomes[2]
    assert entries == [[], ["SERVICE_UNAVAILABLE"], []]


@pytest.mark.parametrize("document", [
    {FIELD: VALUE, "citations": [VALUE, 7]},
    {"model_calls": [{"model": VALUE, FIELD: VALUE, "provider": [VALUE]}]},
    {"tool_calls": [{"name": VALUE, FIELD: VALUE, "success": VALUE}]},
    {FIELD: VALUE, "stop_reason": VALUE},
])
def test_a_secret_in_a_refused_answer_is_in_no_table_and_no_log(new_factory, caplog, document):
    factory = new_factory()
    _begin(factory)
    with caplog.at_level(logging.DEBUG), serving(answer(200, json.dumps(document).encode())) as (url, seen):
        worker = EvaluationWorker(session_factory=factory, service=trigger(factory, invoker(url), "w"))
        worker.run_once()
    assert len(seen) == 1
    with factory() as session:
        assert session.scalar(select(AgentCallAttempt.detail_code)) is not None
        stored = "".join(repr(session.execute(select(table)).all()) for table in Base.metadata.tables.values())
    logged = "".join(record.getMessage() + repr(record.__dict__) for record in caplog.records)
    assert "INVALID_RESPONSE" in stored and "INVALID_RESPONSE" in logged
    assert not [secret for secret in (FIELD, VALUE) if secret in stored or secret in logged]
