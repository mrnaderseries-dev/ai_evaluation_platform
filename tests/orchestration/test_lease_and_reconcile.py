"""Phase 9 — execution leases and the reconciliation sweep.

Two questions this module answers with facts, not assumptions:

1. *Is this attempt still being worked on?* A ``running`` execution whose lease
   has lapsed belongs to a worker that is gone; one with a live lease does not,
   and taking it over would race a writer that is still writing.
2. *What does an operator do with the abandoned ones?* ``reconcile`` walks that
   set and resumes each execution through the same executor, barrier and policy
   as a first run — and reports the ones it declined to touch instead of
   pretending the backlog is empty.

The clock is injected, so "the worker died ten minutes ago" is a fact about the
test rather than a ``sleep``.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ai_eval_platform.orchestration import (
    DetectorStage,
    MemoryGateStage,
    OrchestrationRequirements,
    RelationshipStage,
    SignalDrivenOrchestrator,
    StatisticalStage,
    detector_component_id,
)
from ai_eval_platform.orchestration.requirements import RCA_COMPONENT_ID
from ai_eval_platform.orchestration.stages import RcaStage
from ai_eval_platform.release import (
    ReconciliationReport,
    ReleaseEvaluationService,
    ReleaseExecutionError,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import PersistedPlanExecution
from ai_eval_platform.storage.repositories import PersistedPlanExecutionRepository

from tests.orchestration.conftest import binding
from tests.release.test_release_slice import correct_answers

TTL = timedelta(minutes=5)


class Clock:
    """An injected clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, delta: timedelta) -> None:
        self.now += delta


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def row_of(session_factory, execution_id: str) -> dict:
    with session_factory() as session:
        row = session.get(PersistedPlanExecution, execution_id)
        assert row is not None
        return {
            "status": row.status,
            "lease_owner": row.lease_owner,
            "lease_expires_at": as_utc(row.lease_expires_at),
            "error_type": row.error_type,
        }


def force_lease(
    session_factory,
    execution_id: str,
    *,
    status: str,
    owner: str | None,
    expires_at: datetime | None,
) -> None:
    """Put the row in the state a crashed (or a live) worker would leave."""
    with session_factory() as session:
        row = session.get(PersistedPlanExecution, execution_id)
        assert row is not None
        row.status = status
        row.lease_owner = owner
        row.lease_expires_at = expires_at
        if status == "running":
            row.completed_at = None


class InspectingExecutor:
    """A real executor that records the attempt row *while it is live*."""

    def __init__(self, inner, session_factory) -> None:
        self._inner = inner
        self._session_factory = session_factory
        self.observed: dict | None = None
        self.calls = 0

    def execute(self, *, plan, execution_id, session_factory):
        self.calls += 1
        self.observed = row_of(self._session_factory, execution_id)
        return self._inner.execute(
            plan=plan, execution_id=execution_id, session_factory=session_factory
        )

    def resume(
        self,
        *,
        plan,
        execution_id,
        session_factory,
        evaluation_run_ids=(),
    ):
        self.calls += 1
        self.observed = row_of(self._session_factory, execution_id)
        return self._inner.execute(
            plan=plan, execution_id=execution_id, session_factory=session_factory
        )


class CrashOnceStage:
    """A stage that dies on its first run, then behaves.

    A crash is not a failed component: nothing is recorded for it, and the
    execution is left ``failed`` exactly as a killed process would leave it.
    """

    def __init__(self, inner) -> None:
        self._inner = inner
        self.kind = inner.kind
        self.component_id = inner.component_id
        self.calls = 0

    def run(self, context, outcomes):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("worker died during Stage B")
        return self._inner.run(context, outcomes)


class FailingOnceExecutor:
    """Runs for real the second time, dies on the first."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.calls = 0

    def execute(self, *, plan, execution_id, session_factory):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("worker died")
        return self._inner.execute(
            plan=plan, execution_id=execution_id, session_factory=session_factory
        )

    def resume(self, *, plan, execution_id, session_factory, evaluation_run_ids=()):
        self.calls += 1
        return self._inner.execute(
            plan=plan, execution_id=execution_id, session_factory=session_factory
        )


def build_orchestrator(
    session_factory,
    plan_obj,
    *,
    clock,
    lease_owner: str | None = None,
    lease_ttl: timedelta = TTL,
    detector_bindings=None,
    require_rca: bool = False,
    stages=None,
):
    bindings = (
        tuple(detector_bindings)
        if detector_bindings is not None
        else (binding("drift"),)
    )

    return SignalDrivenOrchestrator(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=correct_answers()),
        requirements=OrchestrationRequirements.for_plan(
            plan_obj,
            detector_names=tuple(item.name for item in bindings),
            require_rca=require_rca,
        ),
        detectors=bindings,
        stages=stages,
        clock=clock,
        lease_owner=lease_owner,
        lease_ttl=lease_ttl,
    )


# ---------------------------------------------------------------------------
# The claim itself
# ---------------------------------------------------------------------------


def test_an_attempt_holds_a_lease_and_gives_it_back_when_it_finishes(
    session_factory, seeded, plan
):
    """The claim exists from the first statement to the last of a successful run.

    Read from inside the executor — i.e. while the attempt is genuinely live —
    rather than from the row after it was finalised, which would prove nothing
    about the window that matters.
    """
    clock = Clock()
    executor = InspectingExecutor(
        FixtureAgentExecutor(answers=correct_answers()), session_factory
    )
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=executor,
        clock=clock,
        lease_owner="worker-a",
        lease_ttl=TTL,
    )
    service.persist_plan(plan)

    execution = service.execute_plan(plan.plan_id, idempotency_key="lease-ok")

    assert executor.observed is not None
    assert executor.observed["status"] == "running"
    assert executor.observed["lease_owner"] == "worker-a"
    assert executor.observed["lease_expires_at"] == clock.now + TTL

    finished = row_of(session_factory, execution.execution_id)
    assert finished["status"] == "completed"
    # Terminal work holds no claim: a leftover lease would keep a finished
    # execution looking alive to the reconciler.
    assert finished["lease_owner"] is None
    assert finished["lease_expires_at"] is None


def test_a_failed_attempt_releases_its_lease(session_factory, seeded, plan):
    """A crash must not leave the plan locked behind a dead worker's claim."""
    clock = Clock()
    executor = FailingOnceExecutor(
        FixtureAgentExecutor(answers=correct_answers())
    )
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=executor,
        clock=clock,
        lease_owner="worker-a",
        lease_ttl=TTL,
    )
    service.persist_plan(plan)

    with pytest.raises(ReleaseExecutionError, match="worker died"):
        service.execute_plan(plan.plan_id, idempotency_key="lease-fail")

    with session_factory() as session:
        row = session.query(PersistedPlanExecution).one()
        execution_id = row.execution_id

    failed = row_of(session_factory, execution_id)
    assert failed["status"] == "failed"
    assert failed["error_type"] == "RuntimeError"
    assert failed["lease_owner"] is None
    assert failed["lease_expires_at"] is None


def test_renewal_extends_only_the_claim_the_worker_holds(
    session_factory, seeded, plan
):
    """Ownership is enforced: a superseded worker cannot talk its way back in."""
    clock = Clock()
    observed: dict = {}

    class RenewingExecutor(InspectingExecutor):
        def execute(self, *, plan, execution_id, session_factory, **_kwargs):
            observed["first"] = self.service.renew_lease(execution_id)

            outsider = ReleaseEvaluationService(
                session_factory=session_factory,
                executor=FixtureAgentExecutor(answers=correct_answers()),
                clock=clock,
                lease_owner="worker-b",
                lease_ttl=TTL,
            )
            with pytest.raises(ReleaseExecutionError, match="cannot renew"):
                outsider.renew_lease(execution_id)

            clock.advance(TTL)
            observed["second"] = self.service.renew_lease(execution_id)

            return self._inner.execute(
                plan=plan,
                execution_id=execution_id,
                session_factory=session_factory,
            )

    executor = RenewingExecutor(
        FixtureAgentExecutor(answers=correct_answers()), session_factory
    )
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=executor,
        clock=clock,
        lease_owner="worker-a",
        lease_ttl=TTL,
    )
    executor.service = service
    service.persist_plan(plan)

    service.execute_plan(plan.plan_id, idempotency_key="lease-renew")

    assert observed["second"] - observed["first"] == TTL


# ---------------------------------------------------------------------------
# Take-over rules
# ---------------------------------------------------------------------------


def only_execution_id(session_factory) -> str:
    with session_factory() as session:
        row = session.query(PersistedPlanExecution).one()
        return str(row.execution_id)


def _failed_execution(session_factory, plan_obj, *, name: str):
    """An attempt a worker started and then died inside of.

    Built with a crash, not a failed component: a failed component still lets
    the execution finish, whereas a crash leaves the record ``failed`` for a
    later attempt to continue — which is the state a sweep exists for.
    """
    clock = Clock()
    detector = binding("drift")
    crash = CrashOnceStage(RcaStage(session_factory))

    stages = (
        DetectorStage(detector, session_factory),
        RelationshipStage(session_factory),
        StatisticalStage(session_factory),
        MemoryGateStage(session_factory),
        crash,
    )

    orchestrator = build_orchestrator(
        session_factory,
        plan_obj,
        clock=clock,
        detector_bindings=(detector,),
        require_rca=True,
        stages=stages,
    )
    service = orchestrator.service
    service.persist_plan(plan_obj)

    with pytest.raises(ReleaseExecutionError, match="worker died during Stage B"):
        service.execute_plan(plan_obj.plan_id, idempotency_key=name)

    execution_id = only_execution_id(session_factory)

    row = row_of(session_factory, execution_id)
    assert row["status"] == "failed"
    # The dead worker's claim is gone, which is what makes it reconcilable.
    assert row["lease_owner"] is None
    assert crash.calls == 1

    return orchestrator, execution_id, clock


def test_a_live_lease_is_never_taken_over(session_factory, seeded, plan):
    """Two writers on one attempt would corrupt the evidence, not repair it."""
    orchestrator, execution_id, clock = _failed_execution(
        session_factory, plan, name="lease-live"
    )
    live_until = clock.now + timedelta(minutes=30)

    force_lease(
        session_factory,
        execution_id,
        status="running",
        owner="live-worker",
        expires_at=live_until,
    )

    with pytest.raises(ReleaseExecutionError, match="live attempt is not taken"):
        orchestrator.resume(execution_id)

    untouched = row_of(session_factory, execution_id)
    assert untouched["status"] == "running"
    assert untouched["lease_owner"] == "live-worker"

    # And the sweep does not even consider it: a live attempt is not a
    # candidate, so "reconcile everything" cannot race a live worker.
    report = orchestrator.reconcile()

    assert report.scanned == 0
    assert report.results == ()


def test_a_superseded_worker_cannot_write_into_the_attempt(
    session_factory, seeded, plan
):
    """Holding the claim is what entitles a worker to write into the attempt.

    Reclaiming without this gate would let the old worker's next write land in
    an attempt it no longer owns — the evidence set would then mix two writers
    behind one decision.
    """
    orchestrator, execution_id, clock = _failed_execution(
        session_factory, plan, name="lease-write"
    )
    service = orchestrator.service

    force_lease(
        session_factory,
        execution_id,
        status="running",
        owner="other-worker",
        expires_at=clock.now + timedelta(minutes=30),
    )

    with pytest.raises(ReleaseExecutionError, match="cannot record component"):
        service.record_component_result(
            execution_id=execution_id,
            component_id=detector_component_id("drift"),
            status="succeeded",
            result_ref="detector-run:drift:stale",
        )

    with pytest.raises(
        ReleaseExecutionError, match="cannot record evaluation runs"
    ):
        service.record_evaluation_run_ids(
            execution_id=execution_id, run_ids=("run-1",)
        )


def test_an_expired_lease_is_reclaimed(session_factory, seeded, plan):
    """The worker is gone, so the attempt is continued rather than duplicated."""
    orchestrator, execution_id, clock = _failed_execution(
        session_factory, plan, name="lease-expired"
    )

    force_lease(
        session_factory,
        execution_id,
        status="running",
        owner="dead-worker",
        expires_at=clock.now - timedelta(minutes=1),
    )

    result = orchestrator.resume(execution_id)

    assert result.release.decision_id
    reclaimed = row_of(session_factory, execution_id)
    assert reclaimed["status"] == "completed"
    assert reclaimed["lease_owner"] is None
    assert reclaimed["lease_expires_at"] is None
    assert reclaimed["error_type"] is None

    # Reclaimed, not repeated: still one execution for the plan.
    with session_factory() as session:
        assert session.query(PersistedPlanExecution).count() == 1


# ---------------------------------------------------------------------------
# The sweep
# ---------------------------------------------------------------------------


def test_the_sweep_resumes_what_it_can_and_reports_what_it_cannot(
    session_factory, seeded, plan
):
    """One un-resumable execution must not starve the rest of the backlog."""
    orchestrator, execution_id, _clock = _failed_execution(
        session_factory, plan, name="sweep-resumable"
    )

    # A failed attempt with no matrix: nothing to reconcile against. Written
    # directly because the release service cannot produce this state.
    with session_factory() as session:
        PersistedPlanExecutionRepository(session).create(
            PersistedPlanExecution(
                execution_id="orphan-failed",
                plan_id=plan.plan_id,
                status="failed",
                evaluation_run_ids=[],
            )
        )

    report = orchestrator.reconcile(limit=10)

    assert isinstance(report, ReconciliationReport)
    assert report.scanned == 2

    resumed = {item.execution_id: item for item in report.resumed}
    assert execution_id in resumed
    assert resumed[execution_id].decision_id
    assert resumed[execution_id].outcome

    skipped = {item.execution_id: item for item in report.skipped}
    assert "orphan-failed" in skipped
    assert "No expected-evaluation matrix" in (skipped["orphan-failed"].reason or "")
    assert report.complete is False

    assert row_of(session_factory, execution_id)["status"] == "completed"

    # Idempotent: a resumed execution is no longer a candidate, and the orphan
    # is still the only thing the sweep can find.
    again = orchestrator.reconcile(limit=10)

    assert again.scanned == 1
    assert [item.execution_id for item in again.skipped] == ["orphan-failed"]

    # The sweep reported, it did not mutate the state it declined to trust.
    assert row_of(session_factory, "orphan-failed")["status"] == "failed"


def test_the_sweep_respects_its_limit_and_never_aborts(
    session_factory, seeded, plan
):
    """A bounded sweep drains a backlog instead of trying to fix the world."""
    with session_factory() as session:
        repository = PersistedPlanExecutionRepository(session)
        for index in range(3):
            repository.create(
                PersistedPlanExecution(
                    execution_id=f"orphan-{index}",
                    plan_id=plan.plan_id,
                    status="failed",
                    evaluation_run_ids=[],
                )
            )

    orchestrator = build_orchestrator(session_factory, plan, clock=Clock())

    report = orchestrator.reconcile(limit=2)

    assert report.scanned == 2
    assert len(report.skipped) == 2
    assert all("No expected-evaluation matrix" in (item.reason or "") for item in report.skipped)
    assert report.complete is False

    with pytest.raises(ValueError):
        orchestrator.reconcile(limit=0)


# ---------------------------------------------------------------------------
# Renewal keeps a long run from being mistaken for a dead one
# ---------------------------------------------------------------------------


class ProbeStage:
    """Wraps a stage and records what the lease looks like at each boundary."""

    def __init__(self, inner, *, clock, session_factory, advance, records) -> None:
        self._inner = inner
        self._clock = clock
        self._session_factory = session_factory
        self._advance = advance
        self._records = records
        self.component_id = inner.component_id
        self.kind = inner.kind

    def run(self, context, outcomes):
        with self._session_factory() as session:
            row = session.get(PersistedPlanExecution, context.execution_id)
            assert row is not None
            self._records.append(
                (
                    self.component_id,
                    as_utc(row.lease_expires_at),
                    self._clock(),
                    [
                        item.execution_id
                        for item in PersistedPlanExecutionRepository(
                            session
                        ).list_reconcilable(now=self._clock())
                    ],
                )
            )

        if self._advance:
            self._clock.advance(self._advance)

        return self._inner.run(context, outcomes)


def test_stage_boundaries_renew_the_claim_on_a_long_run(
    session_factory, seeded, plan
):
    """Without renewal a slow stage bounds the TTL, and the sweep would steal it.

    The first stage jumps the clock well past the lease, so every later stage
    enters with the *original* expiry already in the past — unless the boundary
    renewal did its job.
    """
    clock = Clock()
    detector = binding("drift")
    records: list = []

    stages = (
        DetectorStage(detector, session_factory),
        RelationshipStage(session_factory),
        StatisticalStage(session_factory),
        MemoryGateStage(session_factory),
        RcaStage(session_factory),
    )

    wrapped = (
        ProbeStage(
            stages[0],
            clock=clock,
            session_factory=session_factory,
            advance=TTL * 3,
            records=records,
        ),
        *(
            ProbeStage(
                stage,
                clock=clock,
                session_factory=session_factory,
                advance=None,
                records=records,
            )
            for stage in stages[1:]
        ),
    )

    orchestrator = build_orchestrator(
        session_factory,
        plan,
        clock=clock,
        detector_bindings=(detector,),
        require_rca=True,
        stages=wrapped,
    )
    service = orchestrator.service
    service.persist_plan(plan)

    service.execute_plan(plan.plan_id, idempotency_key="lease-long")

    assert len(records) == len(stages)
    first_expiry = records[0][1]
    assert first_expiry is not None

    for component_id, expires_at, now, candidates in records[1:]:
        assert expires_at is not None, component_id
        # The original stamp is now hours in the past; the claim was renewed.
        assert expires_at > now, component_id
        assert expires_at > first_expiry, component_id
        # And at no point did the execution look abandoned.
        assert candidates == [], component_id

    assert RCA_COMPONENT_ID in {record[0] for record in records}
