"""compare shows how often each version was reached, beside performance and without touching the decision."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ai_eval_platform.storage.agent_call_numbers import CallNumbers, RepeatCount
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker
from tools.full_run import compare
from tools.full_run.scenarios import snapshot

from tests.evaluation.repeat_support import declare
from tests.evaluation.test_agent_failure_codes import answer, serving
from tests.evaluation.test_http_invoker import invoker
from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION
from tests.tools.test_compare_shop_versions import result
from tests.worker.dying_worker import trigger
from tests.worker.test_failed_call_ledger_of_jobs import good, new_factory  # noqa: F401
from tests.worker.test_stuck_failed_jobs import _begin

NAMES = {"baseline": "old", "candidate": "new"}
VERSIONS = {"baseline": "av-1", "candidate": "av-2"}


def shown(numbers):
    calls = compare.agent_calls(numbers, VERSIONS, NAMES, {f"id-{at}": f"case-{at}" for at in range(100)})
    lines = compare.result_lines(result(agent_calls=json.loads(json.dumps(calls))))
    start = lines.index("REACHING THE AGENT: a wrong answer counts as a success here")
    return lines[start:start + lines[start:].index("")]


def test_the_numbers_are_shown_with_their_denominator():
    troubled = CallNumbers(
        asked=100, first_success=95, final_success=99,
        repeats=(RepeatCount("HTTP", "SERVICE_UNAVAILABLE", 4), RepeatCount("JOB", None, 1)),
        asked_again_after_an_answer=("id-1",), not_finished=("id-2",),
    )
    clean = CallNumbers(100, 100, 100, (), (), ())
    assert shown({"av-1": clean, "av-2": troubled}) == [
        "REACHING THE AGENT: a wrong answer counts as a success here",
        "  This part does not change the decision.",
        "  baseline old: asked 100 of 100 planned cases, reached at the first attempt 100 of 100, at the last attempt 100 of 100",
        "    repeats: none",
        "  candidate new: asked 100 of 100 planned cases, reached at the first attempt 95 of 100, at the last attempt 99 of 100",
        "    repeats: 4 HTTP after SERVICE_UNAVAILABLE, 1 JOB after no failure",
        "    asked again although already answered: 1 (case-1)",
        "    not finished, counted as neither: 1 (case-2)",
    ]


def test_an_execution_without_any_row_is_not_recorded():
    assert shown(None)[-2:] == ["  baseline old: not recorded", "  candidate new: not recorded"]


def test_a_version_without_rows_beside_one_with_rows_was_not_asked():
    assert shown({"av-1": CallNumbers(1, 1, 1, (), (), ())})[-1] == "  candidate new: not asked, 100 planned cases"


def test_a_job_that_stopped_early_shows_how_many_cases_were_planned():
    lines = shown({"av-1": CallNumbers(5, 4, 4, (), (), ())})
    assert lines[2] == (
        "  baseline old: asked 5 of 100 planned cases, reached at the first attempt 4 of 5, at the last attempt 4 of 5"
    )
    assert "%" not in "".join(lines)


def test_the_numbers_change_neither_the_decision_nor_the_exit_code():
    calls = compare.agent_calls(None, VERSIONS, NAMES, {})
    assert compare.exit_code(result(agent_calls=calls)) == compare.exit_code(result())
    with_numbers = compare.result_lines(result(agent_calls=calls))
    assert all(line in with_numbers for line in compare.result_lines(result()))


def test_collect_reads_the_numbers_of_a_real_job(new_factory):  # noqa: F811
    factory = new_factory()
    declare(factory)
    execution_id = _begin(factory)
    with serving(answer(503), good) as (url, _seen):
        worker = EvaluationWorker(session_factory=factory, service=trigger(factory, invoker(url), "w"))
        assert worker.run_once().completed == 1
    stack = SimpleNamespace(session=factory)
    prepared = SimpleNamespace(
        stack=stack, baseline=BASELINE_VERSION, candidate=CANDIDATE_VERSION,
        snapshot=lambda wanted: snapshot(stack, None, wanted),
    )
    found = compare.collect(prepared, execution_id, NAMES)
    calls = found["agent_calls"]["versions"]
    assert sorted((item["asked"], item["first_success"], item["final_success"]) for item in calls.values()) == [
        (10, 9, 10), (10, 10, 10),
    ]
    text = "\n".join(compare.result_lines(json.loads(json.dumps(found))))
    assert "asked 10 of 10 planned cases, reached at the first attempt 9 of 10, at the last attempt 10 of 10" in text and "1 HTTP after SERVICE_UNAVAILABLE" in text


def test_collect_shows_a_real_job_that_stopped_at_its_first_case(new_factory):  # noqa: F811
    factory = new_factory()
    execution_id = _begin(factory)
    with serving(answer(401)) as (url, _seen):
        EvaluationWorker(session_factory=factory, service=trigger(factory, invoker(url), "w")).run_once()
    stack = SimpleNamespace(session=factory)
    prepared = SimpleNamespace(
        stack=stack, baseline=BASELINE_VERSION, candidate=CANDIDATE_VERSION,
        snapshot=lambda wanted: snapshot(stack, None, wanted),
    )
    text = "\n".join(compare.result_lines(compare.collect(prepared, execution_id, NAMES)))
    assert "asked 1 of 10 planned cases, reached at the first attempt 0 of 1, at the last attempt 0 of 1" in text
    assert "not asked, 10 planned cases" in text and "not recorded" not in text


def test_a_job_that_was_repeated_shows_its_own_results_and_no_case_asked_after_its_answer(new_factory):  # noqa: F811
    factory = new_factory()
    declare(factory)
    execution_id = _begin(factory)
    with serving(good, good, answer(503), good) as (url, seen):
        worker = EvaluationWorker(
            session_factory=factory, service=trigger(factory, invoker(url, max_attempts=1), "w"), clock=lambda: now[0]
        )
        now = [datetime.now(timezone.utc)]
        assert worker.run_once().retried == 1
        now[0] += timedelta(hours=1)
        assert worker.run_once().completed == 1
    assert len(seen) == 21
    stack = SimpleNamespace(session=factory)
    prepared = SimpleNamespace(
        stack=stack, baseline=BASELINE_VERSION, candidate=CANDIDATE_VERSION,
        snapshot=lambda wanted: snapshot(stack, None, wanted),
    )
    text = "\n".join(compare.result_lines(compare.collect(prepared, execution_id, NAMES)))
    assert "1 JOB after SERVICE_UNAVAILABLE" in text and "asked again although already answered" not in text
    assert "reached at the first attempt 9 of 10, at the last attempt 10 of 10" in text


@pytest.mark.parametrize("order", [1, -1])
def test_a_run_that_was_measured_twice_shows_the_result_of_the_job(order):
    failed, used = (
        SimpleNamespace(run_id="run", metric_name="citation", evaluation_run_id=name) for name in ("failed", "used")
    )
    assert compare._results_of_job([failed, used][::order], ["used"]) == {("run", "citation"): used}
