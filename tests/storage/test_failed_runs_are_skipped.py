"""Relationship analysis and event statistics leave out failed runs, and say so."""

from __future__ import annotations

import pytest

from ai_eval_platform.analysis import RelationshipAnalysisService
from ai_eval_platform.statistics import EventTelemetryStatisticsService
from ai_eval_platform.storage.models import Analysis, Run

from tests.storage.test_event_telemetry_statistics import _event
from tests.storage.test_relationship_analysis_service import _evidence, _insert_evidence, _run_service


def _runs(session, **statuses):
    session.add_all(
        Run(run_id=run_id.replace("_", "-"), agent_id="agent-1", status=status)
        for run_id, status in statuses.items()
    )
    session.flush()


def test_evidence_of_a_failed_run_is_skipped_and_counted(session, seeded_run):
    _runs(session, run_ok="completed", run_bad="failed", run_open="running")
    kept = [
        _evidence("a", 1, 10.0, run_id="run-ok"),
        _evidence("b", 2, 12.0, run_id="run-open"),
        _evidence("c", 3, 14.0, run_id=None),
    ]
    _insert_evidence(session, kept)
    before = _run_service(session)
    _insert_evidence(
        session,
        [_evidence("x", 1, 99.0, run_id="run-bad"), _evidence("y", 2, 98.0, run_id="run-bad")],
    )

    after = _run_service(session)

    assert (before.evidence_count, before.failed_run_evidence_skipped, before.limitations) == (3, 0, ())
    assert (after.evidence_count, after.failed_run_evidence_skipped) == (3, 2)
    assert after.limitations == ("Skipped 2 evidence record(s) of runs that ended as failed.",)
    first, second = (session.get(Analysis, item.analysis_id) for item in (before, after))
    assert "failed_run_evidence_skipped" not in first.metrics
    assert second.metrics["failed_run_evidence_skipped"] == 2
    assert second.metrics["evidence_ids"] == first.metrics["evidence_ids"]
    assert second.metrics["evidence_digest"] == first.metrics["evidence_digest"]
    assert second.summary.endswith("Skipped 2 evidence record(s) of runs that ended as failed.")
    assert "Skipped" not in first.summary


def test_the_skip_holds_across_pages(session, seeded_run):
    _runs(session, run_ok="completed", run_bad="failed")
    _insert_evidence(
        session,
        [
            _evidence(f"e{n}", n, float(n), run_id="run-bad" if n % 2 else "run-ok")
            for n in range(9)
        ],
    )
    result = RelationshipAnalysisService(session, page_size=2).analyze_subject(
        domain="monitoring", subject_type="agent", subject_id="agent-1"
    )
    assert (result.evidence_count, result.failed_run_evidence_skipped) == (5, 4)


@pytest.mark.parametrize("status", ["completed", "running", "failed"])
def test_event_statistics_say_that_a_failed_run_is_not_counted(session, seeded_run, status):
    _runs(session, run_x=status)
    session.add_all(
        [
            _event("e1", "run-x", 1, "tool_completed", {"latency_ms": 4}),
            _event("e2", "run-x", 2, "tool_completed", {"latency_ms": 6}),
        ]
    )
    session.flush()

    (summary,) = EventTelemetryStatisticsService(session).summarize_run("run-x")

    note = "The run ended as failed; none of its 2 event(s) are counted."
    if status == "failed":
        assert (summary.observation_count, summary.excluded_count) == (0, 2)
        assert (summary.source_event_ids, summary.statistics) == ((), None)
        assert note in summary.limitations
    else:
        assert (summary.observation_count, summary.excluded_count) == (2, 0)
        assert summary.statistics is not None
        assert note not in summary.limitations
