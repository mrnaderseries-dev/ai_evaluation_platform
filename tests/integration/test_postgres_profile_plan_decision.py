"""On PostgreSQL: a type without a strategy, its gaps in the ledger, and a 5.0.0 decision with and without a hole."""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from ai_eval_platform.storage.models import PolicyDecision, Run

from tests.integration.test_postgres_input_privacy import requires_postgres, sessions
from tests.release.test_evaluation_refusal_gaps import _gaps
from tests.release.test_profile_plans_trigger import decided, prepared, trigger

pytestmark = requires_postgres


def test_a_profile_plan_reaches_a_decision_and_records_its_gaps(sessions):
    prepared(sessions, retrieval="UNKNOWN", memory="YES")
    decision, _result, _start = decided(sessions)
    assert (decision.outcome, decision.decision_semantics_version) == ("allowed", "5.0.0")
    assert {item["metric_name"] for item in decision.details["run_evidence"]["claimed_metrics"]} == {"expected_actions"}
    assert {row.code for row in _gaps(sessions, "NOT_OBSERVABLE")} == {
        "CAPABILITY_UNKNOWN.retrieval", "CAPABILITY_NOT_MEASURED.memory",
    }


@pytest.mark.parametrize(("mark", "outcome"), [("INCOMPLETE", "inconclusive"), ("UNKNOWN", "review"), (None, "review")])
def test_a_run_that_is_not_complete_is_not_allowed(sessions, mark, outcome):
    prepared(sessions)
    service = trigger(sessions)
    start = service.begin(service.plan_for("shop-2"))
    release = service._release
    snapshot = release.snapshot_evidence

    def marked(execution_id):
        with sessions() as session:
            run_id = session.scalar(select(Run.run_id).where(Run.agent_version_id == "shop-2").limit(1))
            session.execute(update(Run).where(Run.run_id == run_id).values(completeness=mark))
        return snapshot(execution_id)

    release.snapshot_evidence = marked
    service.execute(start.execution_id)
    with sessions() as session:
        assert session.scalar(select(PolicyDecision.outcome)) == outcome
