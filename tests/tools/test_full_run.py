"""The full-run command: its cases, its faults and the check that must catch an unearned ALLOWED."""

from __future__ import annotations

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tools.full_run import run, setup
from tools.full_run.faults import FaultProxy, HoldOnce, broken_second_event, without_second_event
from tools.full_run.scenarios import allowed_without_data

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
    assert setup.CONTAINER_PREFIX.startswith("aep-5d-") and setup.OWNER_PORT == 8765
