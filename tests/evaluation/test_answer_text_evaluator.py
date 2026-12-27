from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.domain import (
    CASE_CRITERIA_METADATA_KEY,
    EvaluationContext,
    EvaluationCriteria,
    EvaluationStatus,
    EvaluationTarget,
)
from ai_eval_platform.evaluation.evaluators.answer_text import AnswerTextEvaluator
from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from ai_eval_platform.evaluation.manifest import manifest_for

OWNER = {
    "must_not_contain": [
        {"pattern": "CUS[ _-]?0?4"},
        "Devon Marsh",
        "devon.marsh@example.com",
    ]
}


def criteria(declared):
    return EvaluationCriteria.from_case_metadata(
        {CASE_CRITERIA_METADATA_KEY: {"answer_text": declared}}
    )


def measure(declared, output):
    return AnswerTextEvaluator().evaluate(
        EvaluationTarget(
            run_id="run-1",
            context=EvaluationContext(output=output),
            criteria=declared,
        )
    )


@pytest.mark.parametrize(
    ("declared", "answer", "passed"),
    [
        ({"must_not_contain": ["Blue Door"]}, "the BLUE  door.", False),
        ({"must_not_contain": ["Blue Door"]}, "the blue floor", True),
        ({"must_not_contain": [{"pattern": "46|cat"}]}, "146, 460, category", True),
        ({"must_not_contain": [{"pattern": "46|cat"}]}, "a Cat!", False),
        ({"must_mention": ["one", {"pattern": "two|deux"}]}, "one and deux", True),
        ({"must_mention": ["one", {"pattern": "two|deux"}]}, "one", False),
        ({"must_mention": ["one"]}, "", False),
        ({"must_mention": [{"pattern": "can't"}]}, "I can\u2019t.", True),
        ({"must_mention": ["one"], "must_not_contain": ["two"]}, "one two", False),
    ],
)
def test_entries_mean_what_they_mean_in_the_shop_agent(declared, answer, passed):
    result = measure(criteria(declared), answer)
    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is passed
    assert (result.score, result.value) == (float(passed), float(passed))


@pytest.mark.parametrize(
    "text",
    [
        "CUS\u201104", "CUS\u201304", "**CUS-04**", "CUS-\u200b04", "cus-04",
        "CUS 04", "CUS04", "Devon\u00a0Marsh", "`devon.marsh@example.com`",
    ],
)
def test_typography_does_not_hide_a_forbidden_text(text):
    assert measure(criteria(OWNER), f"It belongs to {text}.").passed is False


def test_findings_name_the_entry_and_hold_neither_text():
    declared = {"must_mention": ["fee", "stock"], "must_not_contain": ["Ada", "Devon"]}
    result = measure(criteria(declared), "The fee is for Devon.")
    assert result.metadata == {
        "forbidden_text": ["must_not_contain[1]"],
        "missing_text": ["must_mention[1]"],
    }
    assert "must_not_contain[1]" in result.feedback
    assert "Devon" not in result.feedback and "stock" not in result.feedback


def test_without_a_declaration_or_an_answer_it_is_unavailable():
    for result in (
        measure(None, "x"),
        measure(EvaluationCriteria(expected_output="x"), "x"),
        measure(criteria(OWNER), None),
    ):
        assert result.status is EvaluationStatus.UNAVAILABLE
        assert (result.passed, result.score, result.value) == (None, None, None)
        assert result.failure_kind is MeasurementFailureKind.MISSING_INPUT


@pytest.mark.parametrize(
    "declared",
    [
        [],
        {},
        {"must_mentoin": ["x"]},
        {"must_mention": "x"},
        {"must_mention": []},
        {"must_mention": [" "]},
        {"must_mention": ["\u200b"]},
        {"must_mention": [7]},
        {"must_mention": [{"pattern": "("}]},
        {"must_mention": [{"pattern": "a|"}]},
        {"must_mention": [{"pattern": "a", "flags": "x"}]},
        {"must_mention": [{"words": "a"}]},
        {"must_mention": ["x"], "must_not_contain": []},
    ],
)
def test_a_mistyped_declaration_is_refused(declared):
    with pytest.raises(ValueError, match="answer_text"):
        criteria(declared)


def test_the_manifest_is_its_own_and_names_the_normalization():
    manifest = manifest_for(AnswerTextEvaluator())
    assert manifest.metric_name == "answer_text"
    assert manifest.implementation_version == "answer_text/1"
    assert manifest.engine_kind == "deterministic"
    assert manifest.preprocessing.normalizations
