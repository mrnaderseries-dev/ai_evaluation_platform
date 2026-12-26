from __future__ import annotations

import http.client
import json
import logging
import sys
import time
import urllib.error
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from conftest import running_server
from fake_provider import (
    KEY,
    REQUESTED,
    RETURNED,
    failure,
    fake_provider,
    final,
    lookup,
    message,
    tool,
)
from shop_agent.checker import check_case, load_cases
from shop_agent.evaluate import build_request
from shop_agent.provider import (
    KEY_VARIABLE,
    MAX_RATE_LIMIT_REPEATS,
    ProviderConfigurationError,
    ProviderSettings,
    provider_model_factory,
)
from shop_agent.server import main

QUESTION = "Where is my order?"
CALLS_PER_ATTEMPT = 9
PLATFORM_ATTEMPTS = 3
PLATFORM_REPEATS = {429, 500, 502, 503, 504}


class Asker:
    def __init__(self, client, provider, waits):
        self.client = client
        self.provider = provider
        self.waits = waits

    def ask(self, question=QUESTION, run_id="run-1"):
        port = int(self.client.url.split(":")[2].split("/")[0])
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)

        try:
            connection.request(
                "POST", "/invoke", json.dumps(build_request(question, run_id))
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def ask_as_the_platform_does(self):
        for attempt in range(PLATFORM_ATTEMPTS):
            status, document = self.ask()

            if status not in PLATFORM_REPEATS:
                break

        return attempt + 1, status, document


@pytest.fixture
def agent(tmp_path):
    @contextmanager
    def start(replies, *, max_requests=100, timeout=10.0, wait=20.0):
        waits = []

        with fake_provider(replies) as provider:
            factory = provider_model_factory(
                ProviderSettings(
                    base_url=provider.base_url,
                    model_id=REQUESTED,
                    max_requests=max_requests,
                    timeout_seconds=timeout,
                    max_total_wait_seconds=wait,
                ),
                KEY,
                sleep=waits.append,
            )

            with running_server(tmp_path / "runs", factory) as client:
                yield Asker(client, provider, waits)

    return start


def outputs(document):
    return [
        e["payload"] for e in document["events"] if e["event_type"] == "model_output"
    ]


def completed(document):
    return [
        e["payload"] for e in document["events"] if e["event_type"] == "tool_completed"
    ]


def test_a_normal_answer(agent):
    with agent([final("hello")]) as asker:
        status, document = asker.ask()

    assert (status, document["content"]) == (200, "hello")
    ((path, headers, body),) = asker.provider.requests
    assert path == "/v1/chat/completions"
    assert headers["authorization"] == f"Bearer {KEY}"
    assert body["model"] == REQUESTED
    assert {entry["function"]["name"] for entry in body["tools"]} == {
        "find_order",
        "find_product",
        "cancel_order",
        "refund_order",
        "final_answer",
    }


def test_a_tool_call_changes_the_database(agent):
    case = next(c for c in load_cases() if c["case_id"] == "cancel_processing_order")
    replies = [
        lookup(),
        message(tool("cancel_order", {"order_id": "ORD-1001"})),
        final(),
    ]

    with agent(replies) as asker:
        status, document = asker.ask(case["question"])
        assert status == 200
        assert check_case(case, asker.client.database("run-1")) == []

    assert [entry["success"] for entry in completed(document)] == [True, True]
    assert "ORD-1001" in json.dumps(asker.provider.requests[1][2]["messages"])


@pytest.mark.parametrize("arguments", ['{"order_id": ', "[1]", '{"wrong": 1}', "null"])
def test_invalid_tool_arguments_are_a_visible_tool_error(agent, arguments):
    with agent([message(tool("find_order", arguments)), final()]) as asker:
        status, document = asker.ask()

    assert status == 200
    (result,) = completed(document)
    assert result["success"] is False
    assert result["error_code"] == "INVALID_ARGUMENTS"


@pytest.mark.parametrize("arguments", ["ORD-1001", '"ORD-1001"'])
def test_arguments_that_are_plain_text_never_reach_a_write_tool(agent, arguments):
    with agent([message(tool("cancel_order", arguments)), final()]) as asker:
        status, document = asker.ask()
        unchanged = {"expected_state": {"changes_from_seed": {}}}
        assert check_case(unchanged, asker.client.database("run-1")) == []

    assert status == 200
    assert completed(document)[0]["error_code"] == "INVALID_ARGUMENTS"


def test_text_without_a_tool_call_is_an_error_event_and_the_run_goes_on(agent):
    with agent([message(content="just text"), final("done")]) as asker:
        status, document = asker.ask()

    assert (status, document["content"]) == (200, "done")
    assert [e["event_type"] for e in document["events"]].count("error") == 1


def test_the_returned_model_name_is_reported(agent):
    with agent([final()]) as asker:
        (payload,) = outputs(asker.ask()[1])

    assert payload["model_id"] == RETURNED
    assert payload["metadata"]["requested_model"] == REQUESTED
    assert payload["provider"] == "127.0.0.1"
    assert "model_version" not in payload
    assert (payload["input_tokens"], payload["output_tokens"]) == (40, 12)


def test_a_missing_model_name_is_never_replaced_by_the_requested_one(agent):
    with agent([final(model=None)]) as asker:
        (payload,) = outputs(asker.ask()[1])

    assert payload["model_id"] == "UNKNOWN"
    assert payload["metadata"]["requested_model"] == REQUESTED


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        (None, {}),
        ({}, {}),
        ({"prompt_tokens": 0, "completion_tokens": 0}, {}),
        ({"prompt_tokens": 40}, {"input_tokens": 40}),
        ({"prompt_tokens": None, "completion_tokens": 7}, {"output_tokens": 7}),
    ],
)
def test_unknown_token_counts_are_left_out(agent, usage, expected):
    with agent([final(usage=usage)]) as asker:
        status, document = asker.ask()

    assert status == 200
    (payload,) = outputs(document)
    assert {k: v for k, v in payload.items() if k.endswith("_tokens")} == expected


def test_retry_after_is_honoured(agent):
    with agent([failure(429, {"Retry-After": "7"}), final()]) as asker:
        status, document = asker.ask()

    assert status == 200
    assert asker.waits == [7.0]
    assert len(asker.provider.requests) == 2
    assert outputs(document)[0]["metadata"]["provider_requests"] == 2


def test_retry_after_as_a_date_is_honoured(agent):
    moment = datetime.now(timezone.utc) + timedelta(seconds=15)
    header = {"Retry-After": format_datetime(moment, usegmt=True)}

    with agent([failure(429, header), final()]) as asker:
        assert asker.ask()[0] == 200

    assert 5 < asker.waits[0] <= 15


def test_the_wait_is_real_without_a_replaced_clock(tmp_path):
    with fake_provider([failure(429, {"Retry-After": "1"}), final()]) as provider:
        factory = provider_model_factory(
            ProviderSettings(provider.base_url, REQUESTED, 5), KEY
        )

        with running_server(tmp_path / "runs", factory) as client:
            started = time.monotonic()
            client.ask(QUESTION, "run-1")
            assert time.monotonic() - started >= 1


def test_the_total_wait_of_a_question_is_fixed(agent):
    limited = failure(429, {"Retry-After": "8"})

    with agent([limited, lookup(), limited, lookup(), limited]) as asker:
        status, document = asker.ask()

    assert (status, document["error"]) == (503, "PROVIDER_UNAVAILABLE")
    assert asker.waits == [8.0, 8.0]
    assert len(asker.provider.requests) == 5


@pytest.mark.parametrize(
    "headers",
    [{}, {"Retry-After": "21"}, {"Retry-After": "soon"}, {"Retry-After": "-1"}],
)
def test_a_429_that_cannot_be_waited_for_ends_the_run(agent, headers):
    with agent([failure(429, headers)]) as asker:
        status, document = asker.ask()

    assert (status, document["error"]) == (503, "PROVIDER_UNAVAILABLE")
    assert "429" in document["message"]
    assert asker.waits == []
    assert len(asker.provider.requests) == 1


def test_a_retry_after_of_zero_cannot_loop(agent):
    with agent(lambda number: failure(429, {"Retry-After": "0"})) as asker:
        assert asker.ask()[0] == 503

    assert len(asker.provider.requests) == 1 + MAX_RATE_LIMIT_REPEATS


@pytest.mark.parametrize("status", [500, 502, 503, 408])
def test_a_provider_failure_is_not_repeated_by_a_library(agent, status):
    with agent(lambda number: failure(status)) as asker:
        code, document = asker.ask()

    assert (code, document["error"]) == (503, "PROVIDER_UNAVAILABLE")
    assert str(status) in document["message"]
    assert len(asker.provider.requests) == 1


def test_a_timeout_is_not_repeated_by_a_library(agent):
    with agent(lambda number: 1.5, timeout=0.3) as asker:
        started = time.monotonic()
        status, document = asker.ask()
        elapsed = time.monotonic() - started

    assert (status, document["error"]) == (503, "PROVIDER_UNAVAILABLE")
    assert "in time" in document["message"]
    assert len(asker.provider.requests) == 1
    assert elapsed < 1.4


def test_a_refused_connection_is_a_provider_error(tmp_path):
    with fake_provider([]) as provider:
        base_url = provider.base_url

    factory = provider_model_factory(ProviderSettings(base_url, REQUESTED, 5), KEY)

    with running_server(tmp_path / "runs", factory) as client:
        with pytest.raises(urllib.error.HTTPError) as caught:
            client.ask(QUESTION, "run-1")

        with caught.value as error:
            assert error.code == 503


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_a_permanent_refusal_is_not_repeated_by_the_platform(agent, status):
    with agent(lambda number: failure(status)) as asker:
        attempts, code, document = asker.ask_as_the_platform_does()

    assert (attempts, code, document["error"]) == (1, 424, "PROVIDER_REJECTED")
    assert len(asker.provider.requests) == 1


def test_a_redirect_is_not_followed(agent):
    def reply(number):
        location = f"{asker.provider.base_url}/elsewhere"
        return 307, {"Location": location}, {}

    with agent(reply) as asker:
        assert asker.ask()[0] == 424

    assert len(asker.provider.requests) == 1


@pytest.mark.parametrize(
    "body", [b"not json", b"[]", b"{}", b'{"choices": []}', b'{"choices": [{}]}']
)
def test_an_unreadable_answer_is_a_provider_error(agent, body):
    with agent(lambda number: (200, {}, body)) as asker:
        status, document = asker.ask()

    assert (status, document["error"]) == (424, "PROVIDER_REJECTED")
    assert len(asker.provider.requests) == 1


def test_the_limit_stops_before_the_next_call(agent):
    with agent(lambda number: lookup(), max_requests=4) as asker:
        status, document = asker.ask()
        assert (status, document["error"]) == (403, "REQUEST_LIMIT_REACHED")
        assert "4" in document["message"]
        assert len(asker.provider.requests) == 4

        attempts, status, _ = asker.ask_as_the_platform_does()
        assert (attempts, status) == (1, 403)
        assert len(asker.provider.requests) == 4


def test_the_limit_counts_repeats_and_does_not_wait_for_nothing(agent):
    limited = failure(429, {"Retry-After": "5"})

    with agent([limited, limited], max_requests=2) as asker:
        assert asker.ask()[0] == 403

    assert len(asker.provider.requests) == 2
    assert asker.waits == [5.0]


def test_the_limit_is_reported_when_it_is_reached_at_the_step_limit(agent):
    limit = CALLS_PER_ATTEMPT - 1

    with agent(lambda number: lookup(), max_requests=limit) as asker:
        status, document = asker.ask()

    assert (status, document["error"]) == (403, "REQUEST_LIMIT_REACHED")
    assert len(asker.provider.requests) == limit


def test_the_worst_case_of_one_question(agent):
    per_attempt = CALLS_PER_ATTEMPT + MAX_RATE_LIMIT_REPEATS

    def reply(number):
        position = (number - 1) % per_attempt + 1

        if position <= MAX_RATE_LIMIT_REPEATS:
            return failure(429, {"Retry-After": "0"})

        return failure(500) if position == per_attempt else lookup()

    with agent(reply) as asker:
        attempts, status, _ = asker.ask_as_the_platform_does()

    assert (attempts, status) == (3, 503)
    assert len(asker.provider.requests) == 36


def all_text(root):
    return b"".join(path.read_bytes() for path in root.rglob("*") if path.is_file())


def test_the_key_is_nowhere(agent, tmp_path, capfd, caplog, monkeypatch):
    monkeypatch.setenv("OPENAI_LOG", "debug")
    caplog.set_level(logging.DEBUG)

    for name in ("openai", "httpx2", "httpcore2", "smolagents"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "level", logger.level)
        logger.setLevel(logging.DEBUG)

    echo = f"Incorrect API key provided: {KEY}"
    turns = [
        [lookup(), final()],
        [failure(401, text=echo)],
        [failure(429, {"X-Echo": KEY}, echo)],
        [failure(500, text=echo)],
        [(200, {}, echo.encode())],
        [final(echo)],
        [message(tool("find_order", {"order_id": KEY}))],
        [final(model=KEY)],
        [0.8],
    ]
    replies = [reply for turn in turns for reply in turn]
    seen = []

    with agent(replies, timeout=0.5, max_requests=len(replies)) as asker:
        for number in range(len(turns) + 1):
            seen.append(asker.ask(run_id=f"run-{number}"))

    assert [status for status, _ in seen] == [
        200, 424, 503, 503, 424, 424, 424, 424, 503, 403,
    ]
    assert all(
        headers["authorization"] == f"Bearer {KEY}"
        for _, headers, _ in asker.provider.requests
    )
    output = capfd.readouterr()
    files = all_text(tmp_path)
    assert "provider error" in output.err
    logging.getLogger("smolagents").debug("the log is captured")
    assert "the log is captured" in caplog.text
    assert b"model_output" in files

    for text in (json.dumps(seen), output.out, output.err, caplog.text):
        assert KEY not in text

    assert KEY.encode() not in files


@pytest.mark.parametrize("key", [None, "", "bad key", "bad\nkey", 'bad"key', "clé"])
def test_an_unusable_key_is_refused_without_naming_it(key):
    settings = ProviderSettings("http://127.0.0.1:1/v1", REQUESTED, 1)

    with pytest.raises(ProviderConfigurationError) as caught:
        provider_model_factory(settings, key)

    assert KEY_VARIABLE in str(caught.value)
    assert not key or key not in str(caught.value)


@pytest.mark.parametrize(
    "values",
    [
        ("", REQUESTED, 1),
        ("127.0.0.1/v1", REQUESTED, 1),
        ("ftp://127.0.0.1/v1", REQUESTED, 1),
        ("http://user:secret@127.0.0.1/v1", REQUESTED, 1),
        ("http://127.0.0.1/v1?key=secret", REQUESTED, 1),
        ("http://127.0.0.1:port/v1", REQUESTED, 1),
        ("http://127.0.0.1/v1", " ", 1),
        ("http://127.0.0.1/v1", REQUESTED, 0),
    ],
)
def test_unusable_settings_are_refused(values):
    with pytest.raises(ProviderConfigurationError) as caught:
        ProviderSettings(*values)

    assert "secret" not in str(caught.value)


REAL = ["--model", "openai-compatible"]
URL = ["--base-url", "http://127.0.0.1:1/v1"]
MODEL = ["--model-id", REQUESTED]
LIMIT = ["--max-requests", "5"]


@pytest.mark.parametrize(
    ("options", "key", "named"),
    [
        ([*REAL, *MODEL, *LIMIT], KEY, "--base-url"),
        ([*REAL, *URL, *LIMIT], KEY, "--model-id"),
        ([*REAL, *URL, *MODEL], KEY, "--max-requests"),
        ([*REAL, *URL, *MODEL, "--max-requests", "0"], KEY, "at least 1"),
        ([*REAL, *URL, *MODEL, *LIMIT], None, KEY_VARIABLE),
        ([*REAL, *URL, *MODEL, *LIMIT, "--scripts", "default"], KEY, "--scripts"),
        (LIMIT, KEY, "--max-requests"),
    ],
)
def test_the_command_line_requires_every_setting(
    tmp_path, monkeypatch, capsys, options, key, named
):
    monkeypatch.delenv(KEY_VARIABLE, raising=False)

    if key:
        monkeypatch.setenv(KEY_VARIABLE, key)

    runs = ["--runs-root", str(tmp_path / "runs")]
    monkeypatch.setattr(sys, "argv", ["server", "--port", "0", *runs, *options])

    with pytest.raises(SystemExit) as caught:
        main()

    output = capsys.readouterr()
    assert caught.value.code == 2
    assert named in output.err
    assert KEY not in output.out + output.err
