from __future__ import annotations

from ai_eval_platform.evaluation.domain import (
    Citation,
    ContextSource,
    EvaluationContext,
    EvaluationCriteria,
    EvaluationStatus,
    EvaluationTarget,
)
from ai_eval_platform.evaluation.evaluators.citation import CitationEvaluator
from ai_eval_platform.evaluation.evaluators.exact_match import ExactMatchEvaluator
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.storage.models import Event, Run


def _target(
    output: str = "Paris",
    expected: str = "Paris",
    *,
    citations: tuple[Citation, ...] = (),
    context_source: ContextSource | None = None,
) -> EvaluationTarget:
    return EvaluationTarget(
        run_id="run-1",
        context=EvaluationContext(
            output=output,
            citations=citations,
            context_source=context_source,
        ),
        criteria=EvaluationCriteria(expected_output=expected),
    )


def _persisted_target(
    *,
    answer: str = "Paris",
    expected: str = "Paris",
    resources: list[dict] | None = None,
    citations: list | None = None,
) -> EvaluationTarget:
    run = Run(
        run_id="run-builder-1",
        agent_id="agent-1",
        input_text="What is the capital of France?",
        final_answer=answer,
        duration_ms=100,
    )
    events = [
        Event(
            run_id=run.run_id,
            sequence_number=1,
            event_type=EventType.CONTEXT_ASSEMBLED.value,
            payload={
                "context_id": "ctx-1",
                "resources": resources or [],
                "citations": citations or [],
            },
        )
    ]
    return EvaluationTargetBuilder().build(
        run,
        events,
        EvaluationCriteria(expected_output=expected),
    )


def test_exact_match_normalizes_case_spacing_and_edge_punctuation():
    evaluator = ExactMatchEvaluator()

    assert evaluator.evaluate(_target()).passed is True
    assert evaluator.evaluate(_target(output="paris")).passed is True
    assert evaluator.evaluate(_target(output="Paris.")).passed is True
    assert evaluator.evaluate(_target(output="  Paris   ")).passed is True
    assert evaluator.evaluate(_target(output="PARIS!")).passed is True
    assert evaluator.evaluate(_target(output="", expected="")).passed is True


def test_exact_match_preserves_internal_punctuation_and_order():
    evaluator = ExactMatchEvaluator()

    assert evaluator.evaluate(
        _target(output="don't", expected="dont")
    ).passed is False
    assert evaluator.evaluate(
        _target(output="capital France Paris is the of.", expected="Paris is the capital of France.")
    ).passed is False


def test_exact_match_rejects_reordered_words():
    result = ExactMatchEvaluator().evaluate(
        _target(
            output="capital France Paris is the of.",
            expected="Paris is the capital of France.",
        )
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.score == 0.0
    assert result.passed is False


def test_exact_match_rejects_negation_difference():
    result = ExactMatchEvaluator().evaluate(
        _target(
            output="Paris is not the capital of France.",
            expected="Paris is the capital of France.",
        )
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.score == 0.0
    assert result.passed is False


def test_exact_match_through_target_builder_from_persisted_events():
    target = _persisted_target(answer="  PARIS.  ", expected="paris")

    result = ExactMatchEvaluator().evaluate(target)

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is True
    assert result.score == 1.0


def test_exact_match_reordered_through_target_builder_from_persisted_events():
    target = _persisted_target(
        answer="B bit A",
        expected="A bit B",
    )

    result = ExactMatchEvaluator().evaluate(target)

    assert result.passed is False
    assert result.score == 0.0


def test_citation_accepts_only_retrieved_sources():
    result = CitationEvaluator().evaluate(
        _target(
            context_source=ContextSource(
                source="ctx-1",
                items=("doc-1", "doc-2"),
            ),
            citations=(
                Citation(source="doc-1"),
                Citation(source="doc-2"),
            ),
        )
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.score == 1.0
    assert result.value == 2.0
    assert result.metadata["valid_count"] == 2
    assert result.metadata["invalid_count"] == 0
    assert result.metadata["unmatched_sources"] == []
    assert result.metadata["retrieved_source_count"] == 2


def test_citation_rejects_non_retrieved_and_blank_sources():
    result = CitationEvaluator().evaluate(
        _target(
            context_source=ContextSource(
                source="ctx-1",
                items=("doc-1",),
            ),
            citations=(
                Citation(source="doc-1"),
                Citation(source="doc-not-retrieved"),
                Citation(source=""),
            ),
        )
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.score == 1.0 / 3.0
    assert result.value == 3.0
    assert result.metadata["valid_count"] == 1
    assert result.metadata["invalid_count"] == 2
    assert result.metadata["unmatched_sources"] == ["doc-not-retrieved", ""]


def test_citation_without_retrieved_sources_is_unavailable():
    result = CitationEvaluator().evaluate(
        _target(
            context_source=ContextSource(source="ctx-1", items=()),
            citations=(Citation(source="doc-1"),),
        )
    )

    assert result.status is EvaluationStatus.UNAVAILABLE
    assert result.score is None
    assert result.passed is None


def test_citation_through_target_builder_from_persisted_events():
    target = _persisted_target(
        resources=[
            {"resource_id": "doc-1"},
            {"resource_id": "doc-2"},
        ],
        citations=["doc-1", "fabricated-source"],
    )

    result = CitationEvaluator().evaluate(target)

    assert result.status is EvaluationStatus.SUCCESS
    assert result.score == 0.5
    assert result.value == 2.0
    assert result.metadata["valid_count"] == 1
    assert result.metadata["invalid_count"] == 1
    assert result.metadata["unmatched_sources"] == ["fabricated-source"]


def test_citation_without_retrieved_resources_through_target_builder_is_unavailable():
    target = _persisted_target(
        resources=[],
        citations=["doc-1"],
    )

    result = CitationEvaluator().evaluate(target)

    assert result.status is EvaluationStatus.UNAVAILABLE
    assert result.score is None
    assert result.passed is None
