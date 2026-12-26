"""Contract 4.1: old input text is removed on request, its SHA-256 stays."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor
from ai_eval_platform.evaluation.service import EvaluationService
from ai_eval_platform.release.case_outcome_evidence import verify_case_outcome_evidence
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.schemas.events.lifecycle_events import input_sha256
from ai_eval_platform.storage.models import (
    DatasetVersion,
    EvaluationCase,
    EvaluationResult,
    Event,
    PersistedCaseOutcome,
    PersistedEvidenceBundle,
    PolicyDecision,
    Run,
)

from tests.evaluation.test_input_from_the_case import SeesInput
from tests.release.conftest import engine, session_factory
from tests.release.privacy_support import CASE_PLACE, MARKER, ToolInvoker, places, question, run_release, seed_marked
from tests.release.semantics4_support import evaluators, plan4, rules4

NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)
UNTOUCHED = (EvaluationCase, DatasetVersion, EvaluationResult, PersistedCaseOutcome, PersistedEvidenceBundle, PolicyDecision)


def retention(session_factory, **options):
    from ai_eval_platform.storage.input_retention import InputRetention

    return InputRetention(session_factory, clock=lambda: NOW, **options)


def age(session_factory, days, *run_ids):
    moment = NOW - timedelta(days=days)
    with session_factory() as session:
        runs = select(Run.run_id) if not run_ids else run_ids
        session.execute(update(Run).where(Run.run_id.in_(runs)).values(created_at=moment))
        session.execute(update(Event).where(Event.run_id.in_(runs)).values(recorded_at=moment))


def rows(session_factory, *models):
    with session_factory() as session:
        return content_hash([
            sorted(
                [[column.key, str(getattr(row, column.key, None))] for column in model.__mapper__.column_attrs]
                for row in session.scalars(select(model))
            )
            for model in models
        ])


def released(session_factory, data_class="PUBLIC", days=40):
    seed_marked(session_factory, data_class)
    run_release(session_factory, plan4(), rules4(), ToolInvoker())
    age(session_factory, days)


def test_a_dry_run_counts_and_changes_nothing(session_factory):
    released(session_factory)
    before = rows(session_factory, Run, Event)
    found = retention(session_factory).count(30)
    assert (found.runs, found.run_started_events) == (16, 16)
    assert rows(session_factory, Run, Event) == before


@pytest.mark.parametrize("batch", [1, 5, 500])
def test_apply_removes_the_text_and_keeps_the_hash_and_everything_else(session_factory, engine, batch):
    released(session_factory)
    before = rows(session_factory, *UNTOUCHED)
    with session_factory() as session:
        others = {
            event.event_id: event.payload
            for event in session.scalars(select(Event).where(Event.event_type != "run_started"))
        }
        started = {
            event.event_id: event.payload
            for event in session.scalars(select(Event).where(Event.event_type == "run_started"))
        }
    done = retention(session_factory, batch_size=batch).remove(30)
    assert (done.runs, done.run_started_events) == (16, 16)
    assert set(places(engine)) == {CASE_PLACE}
    assert rows(session_factory, *UNTOUCHED) == before
    with session_factory() as session:
        for event in session.scalars(select(Event)):
            if event.event_type == "run_started":
                assert event.payload == {**started[event.event_id], "input_text": None}
                assert event.payload["input_sha256"] == started[event.event_id]["input_sha256"]
            else:
                assert event.payload == others[event.event_id]
    again = retention(session_factory).remove(30)
    assert (again.runs, again.run_started_events) == (0, 0)


def test_only_text_older_than_the_limit_is_removed(session_factory):
    released(session_factory, days=30)
    with session_factory() as session:
        old = session.scalars(select(Run.run_id).order_by(Run.run_id)).first()
    age(session_factory, 31, old)
    done = retention(session_factory).remove(30)
    assert (done.runs, done.run_started_events) == (1, 1)
    with session_factory() as session:
        assert [run.run_id for run in session.scalars(select(Run)) if run.input_text is None] == [old]


def test_a_run_without_a_stored_hash_gets_it_before_its_text_goes(session_factory):
    released(session_factory)
    with session_factory() as session:
        run = session.scalars(select(Run)).first()
        run_id, text, metadata = run.run_id, run.input_text, dict(run.metadata_json)
        session.delete(session.get(Event, f"{run_id}:started"))
    retention(session_factory).remove(30)
    with session_factory() as session:
        run = session.get(Run, run_id)
        assert run.input_text is None
        assert run.metadata_json == {**metadata, "input_sha256": input_sha256(text)}
        assert all(
            "input_sha256" not in other.metadata_json
            for other in session.scalars(select(Run)) if other.run_id != run_id
        )


def test_the_evidence_verifies_and_a_run_can_be_judged_after_the_removal(session_factory):
    released(session_factory)
    retention(session_factory).remove(30)
    with session_factory() as session:
        bundle = session.scalars(select(PersistedEvidenceBundle)).one()
        result = session.scalars(select(EvaluationResult)).first()
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(invoker=ToolInvoker(), evaluators=evaluators()), rules=rules4(),
    )
    snapshot = service.snapshot_from_bundle(bundle.bundle_id)
    with session_factory() as session:
        assert verify_case_outcome_evidence(
            session, snapshot=snapshot, evidence_bundle_id=bundle.bundle_id, bundle_tenant_id=bundle.tenant_id
        ).records
    seen = SeesInput()
    EvaluationService(session_factory=session_factory, evaluators=(seen,)).evaluate_run(
        result.run_id, evaluation_run_id=result.evaluation_run_id, case_id=result.case_id
    )
    assert seen.seen == [question(int(result.case_id.split("-")[1]))]


@pytest.mark.parametrize("days", [0, -1, 1.5, True, None, 36_501])
def test_a_limit_that_is_not_a_whole_number_of_days_is_refused(session_factory, days):
    with pytest.raises(ValueError, match="days"):
        retention(session_factory).count(days)


@pytest.fixture()
def command(session_factory, monkeypatch, capsys):
    from ai_eval_platform.entrypoints import input_retention

    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setattr(input_retention, "session_scope", session_factory)

    def run(*arguments):
        try:
            code = input_retention.main(list(arguments))
        except SystemExit as stop:
            code = stop.code
        return code, capsys.readouterr()

    return run


def test_the_command_is_a_dry_run_unless_apply_is_given(command, session_factory, engine):
    released(session_factory)
    with session_factory() as session:
        session.execute(update(Run).values(created_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
        session.execute(update(Event).values(recorded_at=datetime(2020, 1, 1, tzinfo=timezone.utc)))
    code, printed = command("--older-than-days", "30")
    assert code == 0 and "dry run" in printed.out and "runs=16" in printed.out and "run_started_events=16" in printed.out
    assert len(places(engine)) == 3
    code, printed = command("--older-than-days", "30", "--apply")
    assert code == 0 and "removed" in printed.out and "runs=16" in printed.out
    assert set(places(engine)) == {CASE_PLACE}
    assert MARKER not in printed.out + printed.err


@pytest.mark.parametrize("arguments", [(), ("--apply",), ("--older-than-days", "0"), ("--older-than-days", "x"),
                                       ("--older-than-days", "-3", "--apply")])
def test_the_command_refuses_without_a_usable_number_of_days(command, session_factory, arguments):
    released(session_factory)
    before = rows(session_factory, Run, Event)
    code, printed = command(*arguments)
    assert code == 2 and printed.err
    assert rows(session_factory, Run, Event) == before


def test_a_failure_prints_its_type_and_no_text(command, monkeypatch):
    from ai_eval_platform.entrypoints import input_retention

    def broken():
        raise RuntimeError(MARKER)

    monkeypatch.setattr(input_retention, "session_scope", broken)
    code, printed = command("--older-than-days", "30")
    assert code == 1 and "RuntimeError" in printed.err and MARKER not in printed.out + printed.err


def test_no_runtime_starts_the_removal():
    code = (
        "import sys\n"
        "import ai_eval_platform.entrypoints.evaluation_worker, ai_eval_platform.entrypoints.outbox_relay\n"
        "import ai_eval_platform.entrypoints.kafka_consumer, ai_eval_platform.entrypoints.migrate\n"
        "import ai_eval_platform.api.main\n"
        "print(any('input_retention' in name for name in sys.modules))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.stdout.strip() == "False", done.stderr[-500:]
