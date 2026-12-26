from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.domain import EvaluationMeasurement, EvaluationStatus
from ai_eval_platform.evaluation.errors import EvaluationExecutionError, InvalidEvaluationTargetError
from ai_eval_platform.evaluation.refusals import RefusalCode, refusal_code_of
from ai_eval_platform.evaluation.service import EvaluationService
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import EvaluationCase, EvaluationResult, EvaluationRun, Event, Run

from tests.evaluation.test_plan_executor import RecordingInvoker, plan, seeded
from tests.evaluation.test_run_inputs_lifecycle import _declare_data_class, _execute
from tests.evaluation.test_run_lifecycle import engine
from tests.release.conftest import session_factory

QUESTIONS = {"What is 2 + 2?", "What is 3 + 3?"}
CHANGED = "What is the changed secret?"


class SeesInput:
    metric_name = "latency"

    def __init__(self):
        self.seen = []

    def evaluate(self, target):
        self.seen.append(target.context.input)
        return EvaluationMeasurement(metric_name=self.metric_name, status=EvaluationStatus.SUCCESS, score=1.0)


def _change_case(session_factory, case_id=None):
    with session_factory() as session:
        for case in session.scalars(select(EvaluationCase)):
            if case_id in (None, case.case_id):
                case.question = CHANGED


def _first(session_factory):
    with session_factory() as session:
        row = session.scalars(select(EvaluationResult)).first()
        return row.run_id, row.evaluation_run_id, row.case_id


def _evaluate(session_factory, run_id, evaluation_run_id, case_id, **options):
    evaluator = SeesInput()
    EvaluationService(session_factory=session_factory, evaluators=(evaluator,)).evaluate_run(
        run_id, evaluation_run_id=evaluation_run_id, case_id=case_id, **options
    )
    return evaluator.seen


@pytest.mark.parametrize("data_class", [None, "CONFIDENTIAL", "SYNTHETIC", "PUBLIC"])
def test_an_evaluator_gets_the_question_for_every_class(session_factory, plan, data_class):
    _declare_data_class(session_factory, data_class)
    _execute(session_factory, plan, RecordingInvoker())
    (seen,) = _evaluate(session_factory, *_first(session_factory))
    assert seen in QUESTIONS


@pytest.mark.parametrize("data_class", [None, "PUBLIC"])
def test_a_case_that_changed_after_the_run_is_refused_with_the_reason(session_factory, plan, data_class):
    _declare_data_class(session_factory, data_class)
    _execute(session_factory, plan, RecordingInvoker())
    ids = _first(session_factory)
    _change_case(session_factory)
    evaluator = SeesInput()
    service = EvaluationService(session_factory=session_factory, evaluators=(evaluator,))
    with pytest.raises(InvalidEvaluationTargetError, match="SHA-256") as raised:
        service.evaluate_run(ids[0], evaluation_run_id=ids[1], case_id=ids[2])
    assert evaluator.seen == []
    assert refusal_code_of(raised.value) is RefusalCode.CASE_TEXT_CHANGED
    assert CHANGED not in str(raised.value) and "What is" not in str(raised.value)
    assert ids[2] in str(raised.value)


def test_a_case_that_changes_while_the_agent_works_fails_the_evaluation(session_factory, plan):
    class Changing(RecordingInvoker):
        def invoke(self, **kwargs):
            _change_case(session_factory)
            return super().invoke(**kwargs)

    with pytest.raises(InvalidEvaluationTargetError, match="SHA-256"):
        _execute(session_factory, plan, Changing())
    with session_factory() as session:
        assert {row.status for row in session.scalars(select(EvaluationRun))} == {"failed"}
        assert list(session.scalars(select(EvaluationResult))) == []


def test_a_run_without_a_stored_hash_uses_the_text_it_has(session_factory, plan):
    _declare_data_class(session_factory, "PUBLIC")
    _execute(session_factory, plan, RecordingInvoker())
    ids = _first(session_factory)
    with session_factory() as session:
        for event in session.scalars(select(Event).where(Event.event_type == "run_started")):
            session.delete(event)
        session.get(Run, ids[0]).input_text = "legacy text"
    assert _evaluate(session_factory, *ids) == ["legacy text"]


def test_an_agent_error_keeps_its_stop_reason_when_the_question_is_removed(session_factory, plan):
    class Echo(RecordingInvoker):
        def invoke(self, **kwargs):
            raise EvaluationExecutionError(f"bad input: {kwargs['question']}")

    with pytest.raises(EvaluationExecutionError) as raised:
        _execute(session_factory, plan, Echo())
    assert "What is" not in str(raised.value) and "bad input" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


@pytest.mark.parametrize("data_class", [None, "PUBLIC"])
def test_the_fixture_executor_obeys_the_same_rule(session_factory, plan, data_class):
    _declare_data_class(session_factory, data_class)
    FixtureAgentExecutor(answers={}).execute(plan=plan, execution_id="e", session_factory=session_factory)
    with session_factory() as session:
        texts = {run.input_text for run in session.scalars(select(Run))}
    assert texts == ({None} if data_class is None else QUESTIONS)
    (seen,) = _evaluate(session_factory, *_first(session_factory))
    assert seen in QUESTIONS
