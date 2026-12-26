from __future__ import annotations

import pytest

from ai_eval_platform.ingestion.dlq import DeadLetterQueue, FailureStage
from ai_eval_platform.ingestion.event_validator import EventValidator, ValidationFailure
from ai_eval_platform.schemas.events.lifecycle_events import (
    RUN_INPUT_FIELDS,
    RUN_SETTING_NAMES,
)

from tests.ingestion.conftest import RecordingProducer, make_record
from tests.ingestion.test_run_inputs_schema import _document, _full

SECRET = "sk-live-0123456789abcdef"
OTHER_SECRET = "Bearer eyJhbGciOiJIUzI1NiJ9"


def _failure(event_type: str, payload: dict) -> ValidationFailure:
    result = EventValidator().validate(_document(event_type, payload))
    assert isinstance(result, ValidationFailure), payload
    return result


def _dlq_message(failure: ValidationFailure) -> str:
    dlq = DeadLetterQueue(RecordingProducer(), "events.dlq")
    record = dlq.build_record(
        record=make_record(failure.raw_payload),
        failure=dlq.build_failure_info(
            stage=FailureStage.VALIDATION,
            code=failure.code.value,
            error=ValueError(failure.message),
            attempt=0,
        ),
        validation_failure=failure,
    )
    return record.failure.message


def _assert_hidden(message: str) -> None:
    for secret in (SECRET, OTHER_SECRET):
        assert secret not in message
        assert secret.lower() not in message.lower()


REFUSED_STARTED = {
    "a setting name outside the allowlist": _full(
        run_settings={SECRET: 1, "temperature": 0.2}
    ),
    "two setting names outside the allowlist": _full(
        run_settings={SECRET: 1, OTHER_SECRET: "x"}
    ),
    "a setting name outside the allowlist with a bad value": _full(
        run_settings={SECRET: [1, 2]}
    ),
    "an unknown field that is not an input field": _full(
        unknown_fields=[SECRET]
    ),
    "a tool name with a value that is not a string": _full(
        tool_versions={SECRET: 5}
    ),
    "a tool name with an empty version": _full(tool_versions={SECRET: ""}),
}


@pytest.mark.parametrize("payload", REFUSED_STARTED.values(), ids=REFUSED_STARTED)
def test_a_refused_run_started_never_prints_the_received_name(payload):
    failure = _failure("run_started", payload)

    _assert_hidden(failure.message)
    _assert_hidden(_dlq_message(failure))


def test_a_refused_run_completed_never_prints_the_received_name():
    failure = _failure(
        "run_completed",
        {
            "stop_reason": "COMPLETED",
            "last_sequence": {"worker": 2},
            "unknown_fields": [SECRET],
        },
    )

    _assert_hidden(failure.message)
    _assert_hidden(_dlq_message(failure))
    assert "answering_models" in failure.message
    assert "1 name" in failure.message


def test_a_settings_error_names_the_allowlist_and_a_count():
    message = _failure(
        "run_started", _full(run_settings={SECRET: 1, OTHER_SECRET: 2})
    ).message

    for name in RUN_SETTING_NAMES:
        assert name in message
    assert "2 setting names" in message


def test_an_unknown_fields_error_names_the_input_fields_and_a_count():
    message = _failure(
        "run_started", _full(unknown_fields=[SECRET, "input_data_class"])
    ).message

    for name in RUN_INPUT_FIELDS:
        assert name in message
    assert "1 name" in message


def test_a_listed_field_with_a_value_is_counted_not_named():
    message = _failure(
        "run_started",
        _full(unknown_fields=["requested_model_name", "input_data_class"]),
    ).message

    assert "1 listed field" in message
