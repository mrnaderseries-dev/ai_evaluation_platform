"""The model identity of a run, from its stored events alone (phase 3B item 6)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from ai_eval_platform.evaluation.run_models import (
    ModelRef,
    ModelRelation,
    run_model_identity,
)


@dataclass
class Row:
    event_id: str
    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    producer_id: str | None = "agent:a"
    sequence_number: int | None = None
    parent_event_id: str | None = None
    occurred_at: Any = None


def started(name=None, version=None, provider=None) -> Row:
    payload: dict[str, Any] = {"agent_id": "a"}
    if name is not None:
        payload["requested_model_name"] = name
    if version is not None:
        payload["requested_model_version"] = version
    if provider is not None:
        payload["requested_model_provider"] = provider
    return Row("start", "run_started", payload, producer_id="worker", sequence_number=1)


def output(number: int, name: str, version=None, provider=None) -> Row:
    payload: dict[str, Any] = {"model_id": name, "output_id": f"o{number}"}
    if version is not None:
        payload["model_version"] = version
    if provider is not None:
        payload["provider"] = provider
    return Row(f"out-{number}", "model_output", payload, sequence_number=number)


def test_the_same_model_answered_as_requested():
    identity = run_model_identity(
        [started("m-a", "1", "p"), output(1, "m-a", "1", "p"), output(2, "m-a", "1", "p")]
    )

    assert identity.requested == ModelRef("m-a", "1", "p")
    assert identity.answered == (ModelRef("m-a", "1", "p"),)
    assert identity.relation is ModelRelation.SAME


def test_a_detail_only_one_side_knows_does_not_make_models_different():
    identity = run_model_identity([started("m-a"), output(1, "m-a", "1", "p")])

    assert identity.relation is ModelRelation.SAME


def test_another_model_answered():
    identity = run_model_identity([started("m-a"), output(1, "m-b")])

    assert identity.answered == (ModelRef("m-b", None, None),)
    assert identity.relation is ModelRelation.DIFFERENT


@pytest.mark.parametrize(
    "requested, answered",
    [(("m-a", "1", None), ("m-a", "2", None)), (("m-a", None, "p"), ("m-a", None, "q"))],
)
def test_a_known_version_or_provider_that_differs_is_a_different_model(
    requested, answered
):
    identity = run_model_identity([started(*requested), output(1, *answered)])

    assert identity.relation is ModelRelation.DIFFERENT


def test_several_answering_models_are_mixed_in_reported_order():
    identity = run_model_identity(
        [started("m-a"), output(1, "m-a"), output(2, "m-b"), output(3, "m-a")]
    )

    assert identity.answered == (ModelRef("m-a", None, None), ModelRef("m-b", None, None))
    assert identity.relation is ModelRelation.MIXED


def test_mixed_does_not_need_the_requested_model():
    identity = run_model_identity([started(), output(1, "m-a"), output(2, "m-b")])

    assert identity.requested is None
    assert identity.relation is ModelRelation.MIXED


def test_no_reported_call_leaves_the_answering_model_unknown():
    identity = run_model_identity([started("m-a")])

    assert identity.requested == ModelRef("m-a", None, None)
    assert identity.answered == ()
    assert identity.relation is ModelRelation.UNKNOWN


def test_an_unknown_requested_model_leaves_the_relation_unknown():
    identity = run_model_identity([started(), output(1, "m-a")])

    assert identity.answered == (ModelRef("m-a", None, None),)
    assert identity.relation is ModelRelation.UNKNOWN


def test_a_run_without_run_started_has_no_requested_model():
    identity = run_model_identity([output(1, "m-a")])

    assert identity.requested is None
    assert identity.relation is ModelRelation.UNKNOWN


def test_the_requested_model_is_never_copied_into_the_answer():
    identity = run_model_identity([started("m-a", "1", "p")])

    assert identity.answered == ()


def test_the_result_does_not_depend_on_the_input_order():
    events = [started("m-a"), output(1, "m-b"), output(2, "m-a")]

    assert run_model_identity(events) == run_model_identity(list(reversed(events)))
    assert run_model_identity(events).answered[0].name == "m-b"


def test_an_output_without_a_model_name_is_not_an_answering_model():
    blank = Row("out-x", "model_output", {"output_id": "o"}, sequence_number=1)

    assert run_model_identity([started("m-a"), blank]).answered == ()


def test_the_function_is_pure():
    events = [started("m-a"), output(1, "m-a")]
    snapshot = [dict(row.payload) for row in events]

    run_model_identity(events)

    assert [row.payload for row in events] == snapshot
