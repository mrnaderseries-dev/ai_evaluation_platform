"""Barrier diagnostics — why an execution cannot support a decision, as data.

``run()`` refuses to build a decision before the barrier is met, and the
refusal used to exist only as the text of a raised exception: nothing persisted
it, so after a restart the reason was gone. The barrier is a deterministic
function of persisted state, so the honest fix is a *report* that can be asked
for again at any time, not a copied message.

``CompletionBarrierError`` remains the enforcement mechanism; these tests pin
that the report and the error can never disagree.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from ai_eval_platform.evaluation.domain import EvaluationMeasurement, EvaluationStatus
from ai_eval_platform.evaluation.plan_executor import default_evaluators
from ai_eval_platform.release import (
    CompletionBarrierError,
    CompletionBarrierReport,
    ReleaseEvaluationService,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import EvaluationResult

from tests.release.conftest import (
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
)
from tests.release.test_release_slice import correct_answers

CANDIDATE_COMPONENT = f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}"
BASELINE_COMPONENT = f"evaluation:{BASELINE_VERSION}:{DATASET_VERSION_ID}"


class _FixedMetric:
    def __init__(self, metric_name: str, status: EvaluationStatus) -> None:
        self.metric_name = metric_name
        self._status = status

    def evaluate(self, target):
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=self._status,
            score=1.0 if self._status is EvaluationStatus.SUCCESS else None,
            feedback=f"fixed {self._status.value}",
        )


def _groundedness_ok():
    return _FixedMetric("groundedness", EvaluationStatus.SUCCESS)


def _service(session_factory, *, evaluators) -> ReleaseEvaluationService:
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(
            answers=correct_answers(),
            evaluators=evaluators,
        ),
    )


def _passing_service(session_factory) -> ReleaseEvaluationService:
    return _service(
        session_factory,
        evaluators=(*default_evaluators(), _groundedness_ok()),
    )


# -- a satisfied barrier -------------------------------------------------


def test_a_satisfied_execution_reports_no_reasons(session_factory, seeded):
    service = _passing_service(session_factory)
    result = service.run(build_plan(), idempotency_key="diag-ok")

    report = service.completion_barrier_report(result.execution_id)

    assert isinstance(report, CompletionBarrierReport)
    assert report.execution_id == result.execution_id
    assert report.unmet_requirements == ()
    assert report.satisfied is True
    # The enforcement path agrees, i.e. it does not raise.
    assert report.raise_if_unmet() is report


# -- a blocked barrier ---------------------------------------------------


def _blocked_service(session_factory) -> ReleaseEvaluationService:
    """``retrieval`` is declared by the plan but never configured."""
    return _service(
        session_factory,
        evaluators=(
            *(
                evaluator
                for evaluator in default_evaluators()
                if evaluator.metric_name != "retrieval"
            ),
            _groundedness_ok(),
        ),
    )


def test_a_blocked_execution_can_be_interrogated_without_raising(
    session_factory, seeded
):
    service = _blocked_service(session_factory)

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(build_plan(), idempotency_key="diag-blocked")

    execution_id = excinfo.value.execution_id
    assert execution_id is not None

    report = service.completion_barrier_report(execution_id)

    assert report.satisfied is False
    assert f"{CANDIDATE_COMPONENT}.metric:retrieval" in report.unmet_requirements
    # The report reproduces the raised reasons exactly.
    assert report.unmet_requirements == excinfo.value.unmet_requirements


def test_the_report_survives_a_restart(session_factory, seeded):
    """A fresh service instance derives the same reasons from storage."""
    first = _blocked_service(session_factory)

    with pytest.raises(CompletionBarrierError) as excinfo:
        first.run(build_plan(), idempotency_key="diag-restart")

    execution_id = excinfo.value.execution_id

    # A new process: nothing is shared but the database.
    second = _blocked_service(session_factory)
    report = second.completion_barrier_report(execution_id)

    assert report.unmet_requirements == excinfo.value.unmet_requirements
    assert report.satisfied is False


def test_the_report_is_deterministic(session_factory, seeded):
    service = _blocked_service(session_factory)

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(build_plan(), idempotency_key="diag-stable")

    execution_id = excinfo.value.execution_id

    reports = [
        service.completion_barrier_report(execution_id) for _ in range(3)
    ]

    assert len({report.unmet_requirements for report in reports}) == 1


def test_raise_if_unmet_preserves_the_machine_readable_reasons(
    session_factory, seeded
):
    service = _blocked_service(session_factory)

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(build_plan(), idempotency_key="diag-raise")

    report = service.completion_barrier_report(excinfo.value.execution_id)

    with pytest.raises(CompletionBarrierError) as raised:
        report.raise_if_unmet()

    assert raised.value.unmet_requirements == report.unmet_requirements
    assert raised.value.execution_id == report.execution_id


def test_an_execution_without_a_matrix_reports_that_fact(
    session_factory, seeded
):
    """A missing expectation set is the whole story; nothing else is knowable."""
    service = _passing_service(session_factory)
    result = service.run(build_plan(), idempotency_key="diag-matrix")

    # Delete the matrix, as a corrupted store would.
    from ai_eval_platform.storage.models import PersistedEvaluationMatrix

    with session_factory() as session:
        for row in session.scalars(select(PersistedEvaluationMatrix)):
            session.delete(row)

    report = service.completion_barrier_report(result.execution_id)

    assert report.unmet_requirements == ("matrix.present",)
    assert report.satisfied is False


# -- malformed evidence cannot read as measured (Phase 4) ----------------


def _overwrite_metric_payload(session_factory, *, metric: str, payload) -> None:
    with session_factory() as session:
        session.execute(
            update(EvaluationResult)
            .where(EvaluationResult.metric_name == metric)
            .values(metrics=payload)
        )


@pytest.mark.parametrize(
    "payload",
    [
        None,  # no payload at all
        {},  # mapping without a status
        {"status": None},  # status present but not a value
        {"status": "succeeded"},  # a status this platform never writes
        ["status", "success"],  # not a mapping at all
        "success",  # a bare string
    ],
    ids=["none", "empty", "null-status", "unknown", "list", "string"],
)
def test_unreadable_evidence_is_unmeasured_not_missing(
    session_factory, seeded, payload
):
    """The row exists, so this is ``unmeasured`` — and it must still block.

    ``.metric:<name>`` would be wrong: the metric *was* produced. The point is
    that producing a row is not measuring, and an unreadable payload is never a
    success.
    """
    service = _passing_service(session_factory)
    result = service.run(build_plan(), idempotency_key=f"diag-bad-{id(payload)}")

    assert service.completion_barrier_report(result.execution_id).satisfied

    _overwrite_metric_payload(session_factory, metric="retrieval", payload=payload)

    report = service.completion_barrier_report(result.execution_id)

    assert report.satisfied is False
    assert (
        f"{CANDIDATE_COMPONENT}.unmeasured:retrieval"
        in report.unmet_requirements
    )
    assert (
        f"{BASELINE_COMPONENT}.unmeasured:retrieval" in report.unmet_requirements
    )
    # The metric was produced, so this is emphatically not the missing case.
    assert (
        f"{CANDIDATE_COMPONENT}.metric:retrieval"
        not in report.unmet_requirements
    )


def test_a_refused_execution_records_why_without_rewriting_the_report(
    session_factory, seeded
):
    """A completed execution that produced no decision must not look clean.

    The barrier refusal happens after the executor marked the execution
    completed, so the row must carry the reason. Its status stays ``completed``
    on purpose: the barrier report is derived from that status, and rewriting
    it would make the report disagree with the refusal that was just raised.
    """

    from ai_eval_platform.storage.models import PersistedPlanExecution

    service = _blocked_service(session_factory)

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(build_plan(), idempotency_key="diag-recorded")

    execution_id = excinfo.value.execution_id

    with session_factory() as session:
        row = session.get(PersistedPlanExecution, execution_id)

        assert row is not None
        assert row.status == "completed"
        assert row.error_type == "CompletionBarrierError"
        assert "retrieval" in (row.error_message or "")

    report = service.completion_barrier_report(execution_id)

    assert report.unmet_requirements == excinfo.value.unmet_requirements
