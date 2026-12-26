"""Contract 4.1 on the migrated PostgreSQL schema: every column of every table is searched."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.errors import InvalidEvaluationTargetError
from ai_eval_platform.evaluation.service import EvaluationService
from ai_eval_platform.storage.models import EvaluationCase, EvaluationResult, PolicyDecision, Run

from tests.evaluation.test_input_from_the_case import SeesInput
from tests.integration.postgres_support import SessionFactory, apply_migrations, fresh_database, requires_postgres
from tests.release.privacy_support import (
    CASE_PLACE,
    RecordingJudge,
    ToolInvoker,
    places,
    question,
    run_release,
    seed_marked,
)
from tests.release.semantics4_support import Invoker, plan4, rules4

pytestmark = requires_postgres


@pytest.fixture()
def sessions():
    with fresh_database("ai_eval_5c") as url:
        apply_migrations(url)
        factory = SessionFactory(url)
        try:
            yield factory
        finally:
            factory.dispose()


@pytest.mark.parametrize(("data_class", "extra"), [
    (None, set()), ("CONFIDENTIAL", set()),
    ("PUBLIC", {("runs", "input_text"), ("events", "payload", "run_started")}),
])
def test_a_release_on_postgres_keeps_a_private_question_in_its_case(sessions, data_class, extra):
    seed_marked(sessions, data_class)
    judge = RecordingJudge()
    _execution, report = run_release(sessions, plan4(judge=True), rules4(), ToolInvoker(), judge=judge)
    assert report.completed == 1
    assert set(places(sessions.engine)) == {CASE_PLACE} | extra
    with sessions() as session:
        assert session.scalar(select(PolicyDecision)) is not None
        judged = [
            row.metrics["status"] for row in session.scalars(
                select(EvaluationResult).where(EvaluationResult.metric_name == "claim_support")
            )
        ]
    assert judged == ["success"] * 16


def test_an_agent_error_on_postgres_is_stored_without_the_question(sessions):
    class Failing(Invoker):
        def invoke(self, **kwargs):
            raise RuntimeError(f"422 {kwargs['question']}")

    seed_marked(sessions, None)
    run_release(sessions, plan4(), rules4(), Failing())
    assert set(places(sessions.engine)) == {CASE_PLACE}


def test_a_changed_case_on_postgres_is_refused(sessions):
    seed_marked(sessions, None)
    run_release(sessions, plan4(), rules4(), ToolInvoker())
    with sessions() as session:
        row = session.scalars(select(EvaluationResult)).first()
        ids = {"evaluation_run_id": row.evaluation_run_id, "case_id": row.case_id}
        assert session.get(Run, row.run_id).input_text is None
    seen = SeesInput()
    service = EvaluationService(session_factory=sessions, evaluators=(seen,))
    service.evaluate_run(row.run_id, **ids)
    assert seen.seen == [question(int(row.case_id.split("-")[1]))]
    with sessions() as session:
        session.get(EvaluationCase, row.case_id).question += " changed"
    with pytest.raises(InvalidEvaluationTargetError, match="SHA-256"):
        service.evaluate_run(row.run_id, **ids)
    assert len(seen.seen) == 1
