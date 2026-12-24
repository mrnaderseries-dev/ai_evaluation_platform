"""The deterministic sentence splitter that turns an agent answer into claims."""

from __future__ import annotations

import ast
import pathlib

import pytest

from ai_eval_platform.evaluation import claim_extraction as extraction
from ai_eval_platform.evaluation.claim_extraction import (
    CLAUSE_RULE_VERSION,
    EXTRACTOR_VERSION,
    ClaimExtractionError,
    extract_claims,
    has_multiple_clauses,
)
from ai_eval_platform.evaluation.engines.claim_support_judge import (
    MAX_CLAIM_CHARS,
    MAX_CLAIM_ID_CHARS,
    MAX_CLAIMS,
    Claim,
    ClaimSupportJudge,
)
from ai_eval_platform.evaluation.failures import MeasurementFailureKind

EXTRACTOR_PATH = pathlib.Path("src/ai_eval_platform/evaluation/claim_extraction.py")


class FakeModel:
    model = "fake-judge"
    provider_host = "judge.invalid"

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        raise AssertionError("the extractor never calls a model")


def texts(answer, **limits):
    return [claim.text for claim in extract_claims(answer, **limits).claims]


def dense(text):
    return "".join(text.split())


def test_the_versions_are_explicit():
    assert EXTRACTOR_VERSION == "sentence-split/1"
    assert CLAUSE_RULE_VERSION == "clause-markers/1"
    result = extract_claims("The fee is 10 euros.")
    assert result.version == EXTRACTOR_VERSION
    assert result.clause_rule_version == CLAUSE_RULE_VERSION


def test_sentences_become_claims_in_order():
    assert texts("The fee is 10 euros. It is paid yearly! Is it refundable? No.") == [
        "The fee is 10 euros.",
        "It is paid yearly!",
        "Is it refundable?",
        "No.",
    ]


def test_a_line_break_is_a_boundary():
    assert texts("- The fee is 10 euros\n- It is paid yearly\n\nThat is all") == [
        "- The fee is 10 euros",
        "- It is paid yearly",
        "That is all",
    ]


def test_a_decimal_point_is_not_a_boundary():
    assert texts("The rate is 3.5 percent. The cap is 1.25.") == ["The rate is 3.5 percent.", "The cap is 1.25."]


def test_a_closing_quote_or_bracket_stays_with_its_sentence():
    assert texts('He said "it is due." Then it was paid (in May.) Done.') == [
        'He said "it is due."',
        "Then it was paid (in May.)",
        "Done.",
    ]


def test_internal_whitespace_is_collapsed():
    assert texts("The  fee\tis   10 euros.") == ["The fee is 10 euros."]


def test_a_multi_part_sentence_stays_one_claim():
    result = extract_claims("The fee is 10 euros and it is paid yearly, unless the contract ends.")
    assert [claim.text for claim in result.claims] == [
        "The fee is 10 euros and it is paid yearly, unless the contract ends."
    ]
    assert result.multi_clause == (True,)
    assert result.multi_clause_claims == 1


def test_text_without_letters_or_digits_joins_the_previous_claim():
    assert texts("Yes. ... It is.") == ["Yes. ...", "It is."]


def test_leading_text_without_letters_or_digits_joins_the_next_claim():
    assert texts("--\nThe fee is 10 euros.") == ["-- The fee is 10 euros."]


@pytest.mark.parametrize(
    "answer",
    [
        "One. Two! Three? Four",
        "Yes. ... It is.",
        "--\nThe fee is 10 euros.\n\n* and more; here: done",
        'He said "it is due." Then (it was paid.) 3.5 is fine.',
        "a\u2026 b\u2026 c",
    ],
)
def test_every_non_whitespace_character_maps_to_exactly_one_claim(answer):
    result = extract_claims(answer)
    assert "".join(dense(claim.text) for claim in result.claims) == dense(answer)


def test_a_lost_segment_refuses_the_extraction(monkeypatch):
    original = extraction._segments
    monkeypatch.setattr(extraction, "_segments", lambda answer: original(answer)[:-1])
    with pytest.raises(ClaimExtractionError) as excinfo:
        extract_claims("The fee is 10 euros. It is paid yearly.")
    assert excinfo.value.reason == "conservation_violated"
    assert excinfo.value.failure_kind is MeasurementFailureKind.INVALID_OUTPUT


@pytest.mark.parametrize("answer", [None, "", "   \n\t ", 42, b"bytes"])
def test_no_answer_is_refused(answer):
    with pytest.raises(ClaimExtractionError) as excinfo:
        extract_claims(answer)
    assert excinfo.value.reason == "no_answer"
    assert excinfo.value.failure_kind is MeasurementFailureKind.MISSING_INPUT


@pytest.mark.parametrize("answer", ["...", "- * -", "?!"])
def test_an_answer_without_claim_text_gives_zero_claims_and_is_refused(answer):
    with pytest.raises(ClaimExtractionError) as excinfo:
        extract_claims(answer)
    assert excinfo.value.reason == "no_claim_text"
    assert excinfo.value.failure_kind is MeasurementFailureKind.MISSING_INPUT


def test_greetings_and_questions_are_kept_as_claims():
    assert texts("Hello! What do you mean? The fee is 10 euros.") == [
        "Hello!",
        "What do you mean?",
        "The fee is 10 euros.",
    ]


def test_more_claims_than_the_limit_are_refused_not_truncated():
    answer = " ".join(f"Sentence {index}." for index in range(MAX_CLAIMS + 1))
    with pytest.raises(ClaimExtractionError) as excinfo:
        extract_claims(answer)
    assert excinfo.value.reason == "too_many_claims"
    assert str(MAX_CLAIMS + 1) in str(excinfo.value)


def test_exactly_the_limit_is_accepted():
    answer = " ".join(f"Sentence {index}." for index in range(MAX_CLAIMS))
    assert len(extract_claims(answer).claims) == MAX_CLAIMS
    assert len(extract_claims("A. B. C.", max_claims=3).claims) == 3
    with pytest.raises(ClaimExtractionError):
        extract_claims("A. B. C.", max_claims=2)


def test_a_claim_longer_than_the_limit_is_refused_not_truncated():
    with pytest.raises(ClaimExtractionError) as excinfo:
        extract_claims("x" * MAX_CLAIM_CHARS + ".")
    assert excinfo.value.reason == "claim_too_long"
    assert len(extract_claims("x" * (MAX_CLAIM_CHARS - 1) + ".").claims[0].text) == MAX_CLAIM_CHARS
    with pytest.raises(ClaimExtractionError):
        extract_claims("abcde.", max_claim_chars=5)
    assert len(extract_claims("abcd.", max_claim_chars=5).claims) == 1


@pytest.mark.parametrize("limit", [0, -1, True, 2.0, "3", None])
def test_invalid_limits_are_refused(limit):
    with pytest.raises(ValueError):
        extract_claims("A.", max_claims=limit)
    with pytest.raises(ValueError):
        extract_claims("A.", max_claim_chars=limit)


def test_claim_ids_are_unique_unpadded_and_accepted_by_the_judge():
    result = extract_claims("One. Two. Three.")
    ids = [claim.claim_id for claim in result.claims]
    assert ids == ["c1", "c2", "c3"]
    assert all(isinstance(claim, Claim) for claim in result.claims)
    assert all(claim_id == claim_id.strip() and len(claim_id) <= MAX_CLAIM_ID_CHARS for claim_id in ids)
    judge = ClaimSupportJudge(FakeModel())
    assert judge._checked_claims(result.claims) == result.claims


def test_the_extraction_is_deterministic():
    answer = "The fee is 10 euros. It is paid yearly; late payment costs more."
    assert extract_claims(answer) == extract_claims(answer)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The fee is 10 euros.", False),
        ("The fee is 10 euros and it is paid yearly.", True),
        ("The fee is due; it is paid yearly.", True),
        ("Two options: pay now or later.", True),
        ("It applies if the contract ends.", True),
        ("The meeting is at 10:30.", False),
        ("Because it ends, it stops.", True),
        ("The party which signs pays.", True),
        ("Brandon pays.", False),
    ],
)
def test_the_clause_marker_rule(text, expected):
    assert has_multiple_clauses(text) is expected


def test_the_multi_clause_count_is_recorded():
    result = extract_claims("The fee is 10 euros. It is due and it is paid yearly. It ends; it stops.")
    assert result.multi_clause == (False, True, True)
    assert result.multi_clause_claims == 2


def test_the_payload_records_version_claims_and_clause_count():
    result = extract_claims("The fee is 10 euros. It is due and paid.")
    assert result.as_payload() == {
        "version": "sentence-split/1",
        "clause_rule_version": "clause-markers/1",
        "claim_count": 2,
        "multi_clause_claims": 1,
        "claims": [
            {"claim_id": "c1", "text": "The fee is 10 euros.", "multi_clause": False},
            {"claim_id": "c2", "text": "It is due and paid.", "multi_clause": True},
        ],
    }


def test_the_extractor_imports_no_model_network_or_runtime_layer():
    modules = set()
    for node in ast.walk(ast.parse(EXTRACTOR_PATH.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(("." * node.level) + (node.module or ""))
    assert modules <= {"__future__", "re", "dataclasses", ".failures", ".engines.claim_support_judge"}
