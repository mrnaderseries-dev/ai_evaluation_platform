"""The full-run command: its cases, its faults and the check that must catch an unearned ALLOWED."""

from __future__ import annotations

import json
import sys
import threading
import urllib.request
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from contextlib import contextmanager
from types import SimpleNamespace

from tools.full_run import run, setup
from tools.full_run.faults import FaultProxy, HoldOnce, broken_second_event, without_second_event
from tools.full_run.scenarios import SCENARIOS, Prepared, allowed_without_data, expected_decision

EVENTS = [{"sequence_number": number, "payload": {"n": number}} for number in (1, 2, 3)]


@pytest.fixture()
def agent():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return None

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({"content": "a", "events": EVENTS}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/invoke"
    server.shutdown()
    server.server_close()


def _ask(url, question):
    request = urllib.request.Request(url, data=json.dumps({"question": question}).encode(), method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def test_the_dataset_is_the_ten_default_cases_with_the_scripted_answers():
    cases = setup.shop_cases()
    assert len(cases) == len({case["question"] for case in cases}) == 10
    assert cases[0]["case_id"] == "cancel_processing_order"
    assert cases[0]["expected_answer"] == "Order ORD-1001 is cancelled."


def test_the_faults_change_only_the_chosen_question(agent):
    with FaultProxy(agent, without_second_event("q")) as proxy:
        assert [item["sequence_number"] for item in _ask(proxy.url, "q")["events"]] == [1, 3]
        assert _ask(proxy.url, "other")["events"] == EVENTS
        assert proxy.requests == 2
    with FaultProxy(agent, broken_second_event("q")) as proxy:
        assert [item["payload"] for item in _ask(proxy.url, "q")["events"]] == [{"n": 1}, {}, {"n": 3}]


def test_a_request_is_held_once_until_it_is_released(agent):
    hold = HoldOnce(1)
    with FaultProxy(agent, hold) as proxy:
        answers = []
        thread = threading.Thread(target=lambda: answers.append(_ask(proxy.url, "q")))
        thread.start()
        assert hold.reached.wait(30) and answers == []
        hold.release.set()
        thread.join(30)
        assert len(answers) == 1


@pytest.mark.parametrize(
    ("outcomes", "status", "measured", "bad", "caught"),
    [
        (["allowed"], "allowed", 20, 0, False),
        (["allowed"], "allowed", 19, 0, True),
        (["allowed"], "allowed", 20, 1, True),
        ([], "allowed", 0, 0, True),
        ([], "failed", 0, 0, False),
        (["review"], "review", 3, 2, False),
    ],
)
def test_an_unearned_allowed_is_caught(outcomes, status, measured, bad, caught):
    state = {
        "decisions": [{"outcome": item} for item in outcomes], "api_status": status,
        "measured_cases_behind_the_job": measured, "bad_runs_behind_the_job": bad,
    }
    assert allowed_without_data(state, 20) is caught


def test_children_get_no_platform_setting_and_no_provider_key_of_the_caller(monkeypatch):
    names = ("AI_EVAL_LLM_API_KEY", "DATABASE_URL", "SHOP_AGENT_API_KEY", "EVAL_API_KEY", "PYTHONSAFEPATH")
    for name in names:
        monkeypatch.setenv(name, "x")
    assert not set(names) & set(setup.child_environment())


def test_an_output_folder_inside_the_repository_or_with_content_is_refused(tmp_path):
    with pytest.raises(setup.FullRunError):
        run._output(setup.REPOSITORY / "out")
    (tmp_path / "file").write_text("x")
    with pytest.raises(setup.FullRunError):
        run._output(tmp_path)


def test_the_container_name_cannot_be_one_of_the_owners():
    assert setup.CONTAINER_PREFIX.startswith("aep-5f-") and setup.OWNER_PORT == 8765


def test_the_exported_file_is_used_as_the_exporter_wrote_it(tmp_path):
    path = setup.export_cases(sys.executable, tmp_path / "cases.json")
    document = json.loads(path.read_text(encoding="utf-8"))
    assert len(document["cases"]) == 22
    assert all(case["expected_answer"] is None for case in document["cases"])
    sources = setup.exported_sources()
    assert Counter(source.script_set for source in sources.values()) == {"default": 10, "hard": 12}
    assert {question: source.case_id for question, source in sources.items()} == {
        case["question"]: case["external_case_id"] for case in document["cases"]
    }


def test_the_second_file_differs_only_in_the_scripted_answers(tmp_path):
    path = setup.export_cases(sys.executable, tmp_path / "cases.json")
    before = json.loads(path.read_text(encoding="utf-8"))
    after = json.loads(setup.with_scripted_answers(path, tmp_path / "answers.json").read_text(encoding="utf-8"))
    answers = [case.pop("expected_answer") for case in after["cases"]]
    assert all(isinstance(answer, str) and answer for answer in answers)
    for case in before["cases"]:
        del case["expected_answer"]
    assert after == before


def test_a_question_goes_to_the_agent_of_its_set(agent):
    with FaultProxy(agent) as other:
        with FaultProxy({"q": agent, "r": other.url}) as proxy:
            assert _ask(proxy.url, "q")["events"] == EVENTS
            assert other.requests == 0
            assert _ask(proxy.url, "r")["events"] == EVENTS
            assert other.requests == 1


def test_the_exported_scenarios_are_part_of_the_command():
    assert {
        "exported_cases", "exported_cases_with_answers", "exported_cases_listed_metrics",
        "exported_cases_all_declared", "exported_cases_one_undeclared",
    } <= set(SCENARIOS)


def test_the_6a_fault_scenarios_are_part_of_the_command():
    assert {
        "http_401_every_call", "http_500_once", "connection_closes_mid_answer",
        "body_not_json", "step_limit_then_answer",
        "claimed_model_unavailable_without_support", "unknown_claimed_stop_code",
    } <= set(SCENARIOS)


def test_a_job_failed_before_its_last_attempt_is_still_ended():
    class Session:
        def get(self, *_args):
            return SimpleNamespace(status="failed", attempt_count=1, max_attempts=3, error_type=None)

    class Stack:
        @contextmanager
        def session(self):
            yield Session()

    prepared = Prepared.__new__(Prepared)
    prepared.stack = Stack()
    assert prepared.ended("execution") is True


def exported_file(path, *criteria):
    path.write_text(json.dumps({"cases": [
        {"external_case_id": str(number), "question": str(number), "expected_answer": None,
         "metadata": {"evaluation_criteria": names}}
        for number, names in enumerate(criteria)
    ]}), encoding="utf-8")
    return path


ANSWER, NOTHING = {"answer_text": {"must_mention": ["x"]}}, {}


@pytest.mark.parametrize(("criteria", "missing", "decision"), [
    ((ANSWER, ANSWER), [], ("allowed", "all_requirements_satisfied")),
    ((ANSWER, NOTHING), ["1"], ("inconclusive", "measurement_success_ratio_insufficient")),
    ((NOTHING, NOTHING), ["0", "1"], None),
])
def test_the_expected_result_comes_from_the_declarations_in_the_file(tmp_path, criteria, missing, decision):
    path = exported_file(tmp_path / "cases.json", *criteria)
    assert setup.cases_without_answer_text(path) == missing
    assert expected_decision(path) == decision


def test_a_file_can_be_completed_or_lose_one_declaration(tmp_path):
    path = setup.export_cases(sys.executable, tmp_path / "cases.json")
    complete = setup.with_every_answer_text(path, tmp_path / "complete.json")
    assert setup.cases_without_answer_text(complete) == []
    before, after = (
        {case["external_case_id"]: case for case in json.loads(item.read_text(encoding="utf-8"))["cases"]}
        for item in (path, complete)
    )
    missing = setup.cases_without_answer_text(path)
    assert all(after[name] == before[name] for name in before if name not in missing)
    reduced = setup.without_one_answer_text(complete, tmp_path / "reduced.json")
    assert len(setup.cases_without_answer_text(reduced)) == 1
