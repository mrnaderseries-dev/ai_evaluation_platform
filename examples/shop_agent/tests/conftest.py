from __future__ import annotations

import threading
from contextlib import contextmanager

import pytest

from shop_agent.checker import load_cases
from shop_agent.evaluate import build_request, post
from shop_agent.models import scripted_model_factory
from shop_agent.runs import last_finished_attempt
from shop_agent.server import AgentServer


class Client:
    def __init__(self, server, runs_root):
        self.url = server.url
        self.runs_root = runs_root

    def ask(self, question, run_id):
        return post(self.url, build_request(question, run_id))

    def database(self, run_id):
        return last_finished_attempt(self.runs_root, run_id).database


@contextmanager
def running_server(root, model_factory=None, **options):
    with AgentServer(
        port=0, runs_root=root, model_factory=model_factory, **options
    ) as server:
        thread = threading.Thread(
            target=server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()

        try:
            yield Client(server, root)
        finally:
            server.shutdown()
            thread.join(timeout=10)


@pytest.fixture
def serve(tmp_path):
    def start(model_factory=None):
        return running_server(tmp_path / "runs", model_factory)

    return start


@pytest.fixture
def cases():
    return {case["case_id"]: case for case in load_cases()}


def call(tool, **arguments):
    return {"tool": tool, "arguments": arguments}


def answer(text="done"):
    return [call("final_answer", answer=text)]


def script(question, *turns):
    return scripted_model_factory({question: list(turns)})
