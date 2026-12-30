"""Text that the platform cannot store is the agent's fault, and text that it can store is never refused."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from tests.worker.answer_storage_support import TENANT, database_like_postgres, played, reply, shape

NUL = "a\x00b"
SURROGATE = "a\ud800b"
NORMAL = "مرحبا 👩‍💻\n\tline two \\u0000 \\ud800"
GOOD = {"content": "4"}
COMPLETED = (None, None, None, "YES", "completed", "COMPLETED")


def refused(field):
    return ("INVALID_RESPONSE", "OUT_OF_RANGE", field, "YES", "failed", "INVALID_OUTPUT")


def step(value, **payload):
    return {
        "event_id": "step-1", "event_type": "tool_called", "sequence_number": 1,
        "payload": {
            "call_id": "c", "tool_id": "t", "tool_name": "t", "arguments": {"a": [value]}, "time_basis": "UNKNOWN", **payload,
        },
    }


def tool(**values):
    return {**GOOD, "tool_calls": [{"name": "t", **values}]}


def model(**values):
    return {**GOOD, "model_calls": [{"model": "m", **values}]}


IN_TYPED_FIELDS = [
    (lambda value: {**GOOD, "context_resources": [value]}, "context_resources"),
    (lambda value: model(model=value), "model_calls.model"),
    (lambda value: model(version=value), "model_calls.version"),
    (lambda value: model(provider=value), "model_calls.provider"),
    (lambda value: tool(name=value), "tool_calls.name"),
    (lambda value: tool(error_code=value), "tool_calls.error_code"),
]
IN_FREE_FIELDS = [
    (lambda value: {**GOOD, "context_resources": ["d"], "citations": [value]}, "citations"),
    (lambda value: {**GOOD, "context_resources": ["d"], "context_contents": [value]}, "context_contents"),
    (lambda value: tool(arguments={"a": [value]}), "tool_calls"),
    (lambda value: tool(arguments={value: 1}), "tool_calls"),
    (lambda value: tool(result={"r": value}), "tool_calls"),
    (lambda value: tool(error=value), "tool_calls"),
    (lambda value: {**GOOD, "events": [step(value)]}, "events"),
]
NEVER_STORED = [
    lambda value: {**GOOD, "citations": [value]},
    lambda value: {**GOOD, "context_contents": [value]},
    lambda value: {**GOOD, "context_resources": ["d"], "context_contents": ["x", value]},
    lambda value: {**GOOD, "another": value},
    lambda value: {**tool(error=value), "events": [step("x")]},
]


def result_of(document, tenant_id):
    with database_like_postgres(tenant_id) as factory:
        return played(factory, reply(document), tenant_id=tenant_id)


@pytest.mark.parametrize("tenant_id", [None, TENANT])
@pytest.mark.parametrize("value", [NUL, SURROGATE, "\udc00"], ids=["nul", "high", "low"])
def test_an_answer_text_that_cannot_be_stored_is_a_refused_answer(value, tenant_id):
    found = result_of({"content": value}, tenant_id)
    assert shape(found) == refused("content")
    assert "content" in found.job.error_message


@pytest.mark.parametrize("value", [NUL, SURROGATE], ids=["nul", "surrogate"])
@pytest.mark.parametrize(("document", "field"), IN_TYPED_FIELDS + IN_FREE_FIELDS)
def test_an_event_of_a_tenant_cannot_hold_such_a_text(document, field, value):
    assert shape(result_of(document(value), TENANT)) == refused(field)


@pytest.mark.parametrize(("document", "field"), IN_TYPED_FIELDS)
def test_the_event_contract_takes_no_broken_text_in_its_own_fields(document, field):
    assert shape(result_of(document(SURROGATE), None)) == refused(field)


@pytest.mark.parametrize(("document", "value"), [
    *((document, NUL) for document, _field in IN_TYPED_FIELDS + IN_FREE_FIELDS),
    *((document, SURROGATE) for document, _field in IN_FREE_FIELDS),
])
def test_an_escaped_text_that_is_stored_today_is_still_stored(document, value):
    found = result_of(document(value), None)
    assert shape(found) == COMPLETED
    assert repr(value)[1:-1] in repr(found.events)


@pytest.mark.parametrize("value", [NUL, SURROGATE], ids=["nul", "surrogate"])
@pytest.mark.parametrize("document", NEVER_STORED)
def test_a_text_that_is_never_stored_is_not_a_reason_to_refuse(document, value):
    assert shape(result_of(document(value), TENANT)) == COMPLETED


@pytest.mark.parametrize("document", [
    lambda value: {"content": value}, *(document for document, _field in IN_TYPED_FIELDS + IN_FREE_FIELDS),
])
def test_normal_text_in_every_language_passes_unchanged(document):
    found = result_of(document(NORMAL), TENANT)
    assert shape(found) == COMPLETED
    assert NORMAL in found.run.final_answer or repr(NORMAL)[1:-1] in repr(found.events)


@pytest.mark.parametrize("number", ["1e999", "-1e999", "NaN"])
@pytest.mark.parametrize("name", ["arguments", "result"])
def test_a_number_that_json_cannot_hold_is_a_refused_answer(name, number):
    body = '{"content": "4", "tool_calls": [{"name": "t", "%s": {"a": %s}}]}' % (name, number)
    assert shape(result_of(body.encode(), None)) == refused("tool_calls")


@pytest.mark.parametrize("more", [{}, {"events": [step(NUL)]}])
def test_a_reached_step_limit_stays_a_step_limit(more, caplog):
    found = result_of({"content": NUL, "stop_reason": "STEP_LIMIT", **more}, TENANT)
    assert shape(found) == (None, None, None, "YES", "failed", "STEP_LIMIT")
    assert ("reported steps could not be kept" in caplog.text) is bool(more)


def test_a_good_answer_that_the_platform_fails_to_store_is_still_a_lost_worker():
    with database_like_postgres() as factory:
        with factory() as session:
            session.execute(text(
                "CREATE TRIGGER refuse BEFORE UPDATE OF final_answer ON runs WHEN NEW.final_answer IS NOT NULL "
                "BEGIN SELECT RAISE(ABORT, 'disk'); END"
            ))
        found = played(factory, reply(GOOD))
    assert shape(found) == ("WORKER_LOST", None, None, "YES", "failed", "WORKER_LOST")
