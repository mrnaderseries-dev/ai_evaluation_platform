"""Schema rules for what went in (contract section 4.1) and the answering model.

Every new ``run_started`` and ``run_completed`` field is optional, so a stored
3A event stays valid and is stored with exactly the payload it had.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from ai_eval_platform.ingestion.event_validator import (
    EventValidator,
    ValidationFailure,
    ValidationSuccess,
)
from ai_eval_platform.schemas.events.lifecycle_events import (
    INPUT_TEXT_DATA_CLASSES,
    RUN_SETTING_NAMES,
)

QUESTION = "What is 2 + 2?"
DIGEST = hashlib.sha256(QUESTION.encode("utf-8")).hexdigest()


def _document(event_type: str, payload: dict) -> bytes:
    return json.dumps(
        {
            "event_id": "evt-1",
            "schema_version": "1.1",
            "system_id": "ai-eval-platform",
            "system_version": "v1",
            "run_id": "run-1",
            "event_type": event_type,
            "timestamp": "2026-10-04T00:00:00+00:00",
            "sequence_number": 1,
            "producer_id": "worker",
            "evidence_basis": "OBSERVED",
            "payload": payload,
        }
    ).encode("utf-8")


def _validate(event_type: str, payload: dict):
    return EventValidator().validate(_document(event_type, payload))


def _accepted(event_type: str, payload: dict):
    result = _validate(event_type, payload)
    assert isinstance(result, ValidationSuccess), result
    return result.event


def _refused(event_type: str, payload: dict) -> str:
    result = _validate(event_type, payload)
    assert isinstance(result, ValidationFailure), payload
    return result.message


def _full(**overrides) -> dict:
    payload = {
        "agent_id": "agent-1",
        "agent_version_id": "v1",
        "input_sha256": DIGEST,
        "input_text": None,
        "input_data_class": None,
        "evaluation_case_id": "case-1",
        "dataset_version_id": "dv-1",
        "requested_model_name": "model-a",
        "requested_model_version": None,
        "requested_model_provider": "provider-a",
        "prompt_version": "p-3",
        "code_hash": "abc123",
        "run_settings": {"temperature": 0.2, "max_steps": 8},
        "tool_versions": {"search": "2.1"},
        "unknown_fields": ["input_data_class", "requested_model_version"],
    }
    payload.update(overrides)
    return payload


def test_a_3a_run_started_payload_is_still_valid_and_dumps_unchanged():
    event = _accepted("run_started", {"agent_id": "agent-1", "agent_version_id": "v1"})

    assert event.payload.model_dump(mode="json", exclude_none=True) == {
        "agent_id": "agent-1",
        "agent_version_id": "v1",
    }


def test_a_3a_run_completed_payload_is_still_valid_and_dumps_unchanged():
    payload = {"stop_reason": "COMPLETED", "last_sequence": {"worker": 3}}
    event = _accepted("run_completed", payload)

    assert event.payload.model_dump(mode="json", exclude_none=True) == payload


def test_every_input_field_is_accepted_when_unknowns_are_null():
    event = _accepted("run_started", _full())

    assert event.payload.input_sha256 == DIGEST
    assert event.payload.run_settings == {"temperature": 0.2, "max_steps": 8}
    assert event.payload.tool_versions == {"search": "2.1"}


@pytest.mark.parametrize("data_class", sorted(INPUT_TEXT_DATA_CLASSES))
def test_input_text_is_accepted_for_a_synthetic_or_public_input(data_class):
    event = _accepted(
        "run_started",
        _full(
            input_text=QUESTION,
            input_data_class=data_class,
            unknown_fields=["requested_model_version"],
        ),
    )

    assert event.payload.input_text == QUESTION


@pytest.mark.parametrize("data_class", [None, "CONFIDENTIAL", "public"])
def test_input_text_is_refused_unless_the_input_is_synthetic_or_public(data_class):
    unknown = ["requested_model_version"] + (
        ["input_data_class"] if data_class is None else []
    )
    message = _refused(
        "run_started",
        _full(input_text=QUESTION, input_data_class=data_class, unknown_fields=unknown),
    )

    assert "input_text" in message


def test_input_text_must_match_its_hash():
    message = _refused(
        "run_started",
        _full(
            input_text="something else",
            input_data_class="PUBLIC",
            unknown_fields=["requested_model_version"],
        ),
    )

    assert "input_sha256" in message


def test_input_text_needs_a_hash():
    message = _refused(
        "run_started",
        _full(
            input_sha256=None,
            input_text=QUESTION,
            input_data_class="PUBLIC",
            unknown_fields=["requested_model_version"],
        ),
    )

    assert "input_sha256" in message


@pytest.mark.parametrize("value", ["ABC", "a" * 63, "g" * 64, DIGEST.upper()])
def test_the_input_hash_is_64_lowercase_hex_characters(value):
    _refused("run_started", _full(input_sha256=value))


def test_a_setting_outside_the_allowlist_is_refused():
    message = _refused(
        "run_started", _full(run_settings={"temperature": 0.2, "api_key": "x"})
    )

    assert "api_key" not in message
    assert "1 setting name outside" in message


@pytest.mark.parametrize("value", [{"nested": 1}, [1, 2], None])
def test_a_setting_value_must_be_a_scalar(value):
    _refused("run_started", _full(run_settings={"temperature": value}))


def test_the_allowlist_holds_no_credential_name():
    for name in RUN_SETTING_NAMES:
        assert not any(
            word in name
            for word in ("key", "secret", "password", "auth", "credential", "bearer")
        )
        assert not name.endswith("token")


@pytest.mark.parametrize(
    "tool_versions", [{"search": 2}, {"": "1"}, {"search": ""}, ["search"]]
)
def test_tool_versions_map_a_tool_name_to_a_version_string(tool_versions):
    _refused("run_started", _full(tool_versions=tool_versions))


def test_an_unknown_field_must_be_null():
    message = _refused(
        "run_started",
        _full(unknown_fields=["input_data_class", "requested_model_name"]),
    )

    assert "unknown_fields may list only fields that are null" in message
    assert "1 listed field has a value" in message


def test_an_unknown_field_must_name_an_input_field():
    _refused(
        "run_started",
        _full(unknown_fields=["input_data_class", "requested_model_version", "secret"]),
    )


def test_a_null_input_field_need_not_be_listed_for_older_producers():
    _accepted("run_started", {"agent_id": "agent-1", "requested_model_name": None})


def test_an_unknown_answering_model_is_recorded_on_run_completed():
    event = _accepted(
        "run_completed",
        {
            "stop_reason": "COMPLETED",
            "answering_models": None,
            "unknown_fields": ["answering_models"],
        },
    )

    assert event.payload.unknown_fields == ["answering_models"]


def test_run_completed_unknown_fields_must_be_null():
    _refused(
        "run_completed",
        {
            "stop_reason": "COMPLETED",
            "answering_models": ["model-a"],
            "unknown_fields": ["answering_models"],
        },
    )


def test_run_completed_may_name_only_answering_models_as_unknown():
    _refused(
        "run_completed",
        {"stop_reason": "COMPLETED", "unknown_fields": ["stop_reason"]},
    )


def test_a_refusal_is_a_completed_result_and_a_step_limit_a_failure():
    _accepted("run_completed", {"stop_reason": "AGENT_REFUSED"})
    _accepted("run_failed", {"stop_reason": "STEP_LIMIT"})
    _refused("run_completed", {"stop_reason": "STEP_LIMIT"})
    _refused("run_failed", {"stop_reason": "AGENT_REFUSED"})
