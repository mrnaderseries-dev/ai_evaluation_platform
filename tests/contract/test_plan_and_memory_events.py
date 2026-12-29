"""Plan and memory events: strict payloads, declared unknowns, never memory content."""

from __future__ import annotations

import hashlib
import json

import pytest

from ai_eval_platform.ingestion.event_router import EXPECTED_ROUTES, RouteKind
from ai_eval_platform.ingestion.event_validator import (
    EVENT_MODELS,
    EventValidator,
    ValidationCode,
    ValidationFailure,
    ValidationSuccess,
)
from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.storage.coverage_gaps import declared_unknown_fields

from tests.ingestion.gap_support import document, encoded

SECRET = "never-in-an-error"
STEP = {"step_id": "s1", "description": "look it up"}
VALID = {
    "plan_created": {"plan_id": "p", "steps": [STEP, {"step_id": "s2", "description": "answer"}]},
    "plan_changed": {
        "plan_id": "p", "added_steps": [{"step_id": "s3", "description": "check"}],
        "removed_step_ids": ["s1"], "reordered_step_ids": ["s2"], "reason": "no result",
    },
    "memory_read": {"memory_key": "user.city", "source": "chat", "age_seconds": 12.5, "found": True},
    "memory_written": {"memory_key": "user.city", "source": "chat", "replaced": False},
}
NULLABLE = [
    ("plan_created", "steps"),
    ("plan_changed", "added_steps"),
    ("plan_changed", "removed_step_ids"),
    ("plan_changed", "reordered_step_ids"),
    ("plan_changed", "reason"),
    ("memory_read", "memory_key"),
    ("memory_read", "source"),
    ("memory_read", "age_seconds"),
    ("memory_read", "found"),
    ("memory_written", "memory_key"),
    ("memory_written", "source"),
    ("memory_written", "replaced"),
]


def check(name, payload, **overrides):
    return EventValidator().validate(encoded(document("e-1", name, payload, **overrides)))


@pytest.mark.parametrize("name", sorted(VALID))
def test_a_full_payload_is_accepted_and_routed(name):
    result = check(name, VALID[name])
    assert isinstance(result, ValidationSuccess), result
    assert type(result.event) is EVENT_MODELS[EventType(name)]
    expected = RouteKind.BEHAVIOR if name.startswith("plan") else RouteKind.CONTEXT
    assert EXPECTED_ROUTES[EventType(name)] is expected


@pytest.mark.parametrize("name", sorted(VALID))
def test_schema_1_0_does_not_carry_them(name):
    result = check(
        name, VALID[name], schema_version="1.0", producer_id=None, evidence_basis=None
    )
    assert isinstance(result, ValidationFailure)


@pytest.mark.parametrize(("name", "field"), NULLABLE)
def test_an_unknown_value_is_null_and_declared(name, field):
    unknown = {**VALID[name], field: None, "unknown_fields": [field]}
    result = check(name, unknown)
    assert isinstance(result, ValidationSuccess), result
    stored = result.event.payload.model_dump(mode="json", exclude_none=True)
    assert declared_unknown_fields(name, stored) == (f"{name}.{field}",)

    undeclared = {**VALID[name], field: None}
    absent = {key: value for key, value in VALID[name].items() if key != field}
    contradicting = {**VALID[name], "unknown_fields": [field]}
    for broken in (undeclared, absent, contradicting):
        result = check(name, broken)
        assert isinstance(result, ValidationFailure)
        assert result.code is ValidationCode.SCHEMA_VALIDATION_ERROR


def test_a_step_without_a_description_is_declared_too():
    step = {"step_id": "s1", "description": None, "unknown_fields": ["description"]}
    result = check("plan_created", {"plan_id": "p", "steps": [step]})
    assert isinstance(result, ValidationSuccess), result
    stored = result.event.payload.model_dump(mode="json", exclude_none=True)
    assert declared_unknown_fields("plan_created", stored) == ("plan_created.steps.description",)
    assert isinstance(
        check("plan_created", {"plan_id": "p", "steps": [{"step_id": "s1", "description": None}]}),
        ValidationFailure,
    )


def test_a_memory_that_was_not_found_has_no_age_or_source_to_declare():
    payload = {"memory_key": "k", "source": None, "age_seconds": None, "found": False}
    assert isinstance(check("memory_read", payload), ValidationSuccess)
    assert isinstance(check("memory_read", {**payload, "found": True}), ValidationFailure)


@pytest.mark.parametrize("name", ["memory_read", "memory_written"])
@pytest.mark.parametrize("field", ["content", "value", "metadata", "entry"])
def test_memory_content_is_refused_and_never_printed(name, field):
    result = check(name, {**VALID[name], field: SECRET})
    assert isinstance(result, ValidationFailure)
    assert SECRET not in result.message


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("plan_created", {"plan_id": ""}),
        ("plan_created", {"plan_id": None, "unknown_fields": ["plan_id"]}),
        ("plan_created", {"steps": [STEP, STEP]}),
        ("plan_created", {"steps": [{**STEP, "note": 1}]}),
        ("plan_created", {"extra": 1}),
        ("plan_changed", {"removed_step_ids": ["s1", "s1"]}),
        ("plan_changed", {"reordered_step_ids": [""]}),
        ("plan_changed", {"added_steps": [STEP, STEP]}),
        ("memory_read", {"found": "yes"}),
        ("memory_read", {"found": 1}),
        ("memory_read", {"age_seconds": -1}),
        ("memory_read", {"age_seconds": "5"}),
        ("memory_read", {"source": "x" * 256}),
        ("memory_written", {"memory_key": "x" * 256}),
        ("memory_written", {"replaced": 0}),
        ("memory_written", {"unknown_fields": ["other"]}),
    ],
)
def test_a_payload_that_is_not_exact_is_refused(name, change):
    result = check(name, {**VALID[name], **change})
    assert isinstance(result, ValidationFailure)
    assert result.code is ValidationCode.SCHEMA_VALIDATION_ERROR


def test_order_of_the_steps_is_kept():
    steps = [{"step_id": name, "description": name} for name in ("b", "a", "c")]
    result = check("plan_created", {"plan_id": "p", "steps": steps})
    assert [step.step_id for step in result.event.payload.steps] == ["b", "a", "c"]


def test_the_29_earlier_payloads_are_those_recorded_before_this_phase():
    schemas = {
        kind.value: model.model_fields["payload"].annotation.model_json_schema()
        for kind, model in EVENT_MODELS.items()
        if kind.value not in VALID
    }
    assert len(schemas) == 29
    failed = schemas["run_failed"]
    assert failed["properties"].pop("claimed_stop_code") == {
        "anyOf": [{"$ref": "#/$defs/ClaimedStopCode"}, {"type": "null"}],
        "default": None,
    }
    assert failed["$defs"].pop("ClaimedStopCode") == {
        "enum": ["CONTEXT_LIMIT", "INVALID_STEPS", "MODEL_UNAVAILABLE", "TOOL_UNAVAILABLE"],
        "title": "ClaimedStopCode",
        "type": "string",
    }
    digest = hashlib.sha256(json.dumps(schemas, sort_keys=True).encode()).hexdigest()
    assert digest == "f274850fccd24febae5485223895b9343c76222710799624438c24ea8ab43401"
