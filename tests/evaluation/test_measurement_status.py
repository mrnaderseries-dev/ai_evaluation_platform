"""Reading a persisted measurement's status without trusting its shape.

Every ``EvaluationResult.metrics`` payload is JSON written by the mapper, but a
reader must not *assume* that: the column is free-form JSON, and a barrier that
treats "I could not read a status" as "it passed" is worse than one that
crashes. ``measurement_status`` is the single place that decides, so both the
release barrier and the run summary agree on what unreadable evidence means.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.domain import (
    EvaluationStatus,
    measurement_status,
)


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"status": "success"}, EvaluationStatus.SUCCESS),
        ({"status": "unavailable"}, EvaluationStatus.UNAVAILABLE),
        ({"status": "error"}, EvaluationStatus.ERROR),
        ({"status": "success", "value": 0.9, "context_items": 3},
         EvaluationStatus.SUCCESS),
    ],
)
def test_a_well_formed_payload_reports_its_status(payload, expected) -> None:
    assert measurement_status(payload) is expected


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"value": 1.0},
        {"status": None},
        {"status": 1},
        {"status": "succeeded"},
        {"status": "SUCCESS"},
        {"status": ""},
        ["status", "success"],
        "success",
        1,
        True,
    ],
    ids=[
        "none",
        "empty-mapping",
        "no-status",
        "null-status",
        "numeric-status",
        "synonym",
        "wrong-case",
        "empty-string",
        "list",
        "string",
        "int",
        "bool",
    ],
)
def test_unreadable_evidence_yields_no_status(payload) -> None:
    """``None`` means \"not measured\" — never \"fine\".

    Notably ``{"status": "SUCCESS"}`` is *not* accepted: this platform writes
    the enum's value, so a differently-cased string is not evidence of anything.
    """
    assert measurement_status(payload) is None


def test_a_mapping_subclass_is_still_readable() -> None:
    from collections import OrderedDict

    assert (
        measurement_status(OrderedDict(status="success"))
        is EvaluationStatus.SUCCESS
    )
