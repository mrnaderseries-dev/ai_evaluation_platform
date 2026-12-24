from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.datasets.quality import (
    GENERAL_PROFILE,
    QUESTION_ANSWER_PROFILE,
    TOOL_USE_PROFILE,
    DatasetQualityProfile,
    DatasetQualityService,
    QualityStatus,
    evaluate_dataset_quality,
    resolve_profile,
)
from ai_eval_platform.storage.models import (
    Base,
    Dataset,
    DatasetVersion,
    EvaluationCase,
)
from ai_eval_platform.storage.repositories import (
    DatasetVersionRepository,
    EvaluationCaseRepository,
)


def _case(
    case_id: str,
    *,
    external: str | None = None,
    question: str = "What is 2 + 2?",
    answer: str | None = "4",
    task_type: str | None = "qa",
    difficulty: str | None = "easy",
    metadata: dict | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        case_id=case_id,
        external_case_id=external if external is not None else case_id,
        question=question,
        expected_answer=answer,
        task_type=task_type,
        difficulty=difficulty,
        metadata_json=metadata or {},
    )


def _clean_cases() -> list[SimpleNamespace]:
    return [
        _case(
            "c1",
            external="q1",
            question="What is the capital of France?",
            answer="Paris",
            task_type="qa",
            difficulty="easy",
        ),
        _case(
            "c2",
            external="q2",
            question="Explain gradient descent in one paragraph",
            answer="It follows the negative gradient of a loss function",
            task_type="reasoning",
            difficulty="hard",
        ),
        _case(
            "c3",
            external="q3",
            question="Which tool finds the current weather?",
            answer="weather_lookup",
            task_type="tool_use",
            difficulty="medium",
        ),
        _case(
            "c4",
            external="q4",
            question="Summarize the retrieved policy document",
            answer="A concise policy summary",
            task_type="rag",
            difficulty="medium",
        ),
        _case(
            "c5",
            external="q5",
            question="Classify the sentiment of this review",
            answer="positive",
            task_type="classification",
            difficulty="easy",
        ),
        _case(
            "c6",
            external="q6",
            question="List two causes of database deadlocks",
            answer="Lock ordering conflicts and long transactions",
            task_type="reasoning",
            difficulty="hard",
        ),
    ]


def _finding(report, check_id: str):
    return next(
        finding for finding in report.findings if finding.check_id == check_id
    )


def test_clean_dataset_passes_the_general_profile():
    report = evaluate_dataset_quality(
        _clean_cases(),
        dataset_version_id="v1",
        dataset_id="ds1",
        profile=GENERAL_PROFILE,
    )

    assert report.overall_status is QualityStatus.PASS
    assert report.case_count == 6
    assert _finding(report, "distribution.task_type").status is QualityStatus.PASS
    assert _finding(report, "distribution.difficulty").status is QualityStatus.PASS
    assert _finding(report, "duplicates.exact_question").status is QualityStatus.PASS
    assert _finding(report, "completeness.expected_answer").status is QualityStatus.PASS


def test_missing_answer_is_a_warning_or_a_failure_by_profile():
    cases = [_case("c1", answer=None)]
    general = evaluate_dataset_quality(
        cases, dataset_version_id="v1", profile=GENERAL_PROFILE
    )
    required = evaluate_dataset_quality(
        cases, dataset_version_id="v1", profile=QUESTION_ANSWER_PROFILE
    )

    assert _finding(general, "completeness.expected_answer").status is QualityStatus.WARNING
    assert _finding(required, "completeness.expected_answer").status is QualityStatus.FAIL
    assert required.overall_status is QualityStatus.FAIL


def test_blank_present_answer_fails_even_when_optional():
    report = evaluate_dataset_quality(
        [_case("c1", answer="   ")],
        dataset_version_id="v1",
        profile="agent_task",
    )

    finding = _finding(report, "completeness.expected_answer")
    assert finding.status is QualityStatus.FAIL
    assert finding.affected_case_count == 1


def test_exact_duplicate_questions_are_reported_without_mutation():
    cases = [
        _case("c1", external="q1", question="What is 2 + 2?"),
        _case("c2", external="q2", question="what is 2 + 2"),
    ]
    report = evaluate_dataset_quality(
        cases, dataset_version_id="v1", profile=GENERAL_PROFILE
    )

    finding = _finding(report, "duplicates.exact_question")
    assert finding.status is QualityStatus.WARNING
    assert finding.affected_case_count == 2
    assert set(finding.affected_case_ids) == {"q1", "q2"}
    assert len(cases) == 2


def test_duplicate_external_identifiers_fail_structural_quality():
    report = evaluate_dataset_quality(
        [
            _case("c1", external="same"),
            _case("c2", external="same", question="A different question"),
        ],
        dataset_version_id="v1",
        profile=GENERAL_PROFILE,
    )

    finding = _finding(report, "duplicates.external_identifier")
    assert finding.status is QualityStatus.FAIL
    assert report.overall_status is QualityStatus.FAIL


def test_near_duplicate_questions_are_reported_as_suspected_duplicates():
    profile = DatasetQualityProfile(
        name="near_duplicate_test",
        version="1",
        description="test profile",
        near_duplicate_threshold=0.8,
    )
    report = evaluate_dataset_quality(
        [
            _case(
                "c1",
                external="q1",
                question="What is the capital city of France?",
            ),
            _case(
                "c2",
                external="q2",
                question="What is the capital of France?",
            ),
        ],
        dataset_version_id="v1",
        profile=profile,
    )

    finding = _finding(report, "duplicates.near_question")
    assert finding.status is QualityStatus.WARNING
    assert finding.evidence["pair_count"] == 1
    assert finding.metric_value == pytest.approx(0.8)


def test_small_dataset_is_a_warning_not_a_structural_failure():
    report = evaluate_dataset_quality(
        [_case("c1", external="q1", question="A unique question about testing")],
        dataset_version_id="v1",
        profile=GENERAL_PROFILE,
    )

    finding = _finding(report, "distribution.dataset_size")
    assert finding.status is QualityStatus.WARNING
    assert finding.metric_value == 1.0
    assert finding.threshold == 5.0


def test_tool_use_profile_reports_missing_tool_expectations():
    report = evaluate_dataset_quality(
        [_case("c1", external="q1", question="Call the search tool")],
        dataset_version_id="v1",
        profile=TOOL_USE_PROFILE,
    )

    finding = _finding(report, "completeness.criteria.required_tools")
    assert finding.status is QualityStatus.WARNING
    assert finding.affected_case_ids == ("q1",)


def test_invalid_criteria_fail_structural_quality():
    report = evaluate_dataset_quality(
        [
            _case(
                "c1",
                metadata={"evaluation_criteria": {"required_tools": "search"}},
            )
        ],
        dataset_version_id="v1",
        profile=GENERAL_PROFILE,
    )

    finding = _finding(report, "structural.invalid_evaluation_criteria")
    assert finding.status is QualityStatus.FAIL
    assert report.overall_status is QualityStatus.FAIL


def test_empty_dataset_fails_with_explicit_evidence():
    report = evaluate_dataset_quality(
        [], dataset_version_id="v1", profile=GENERAL_PROFILE
    )

    assert report.case_count == 0
    assert report.overall_status is QualityStatus.FAIL
    assert _finding(report, "distribution.dataset_size").status is QualityStatus.FAIL
    assert _finding(report, "semantic.paraphrase_duplicates").status is QualityStatus.NOT_APPLICABLE


def test_profile_resolution_and_unknown_profile_rejection():
    assert resolve_profile("general@1") is GENERAL_PROFILE
    with pytest.raises(ValueError, match="unknown dataset quality profile"):
        resolve_profile("does_not_exist")


def test_quality_service_reads_a_real_persisted_version():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    @contextmanager
    def session_factory():
        with Session(engine, expire_on_commit=False, autoflush=False) as db:
            yield db
            db.commit()

    with session_factory() as session:
        session.add(Dataset(dataset_id="ds1", name="quality dataset"))
        version = DatasetVersionRepository(session).create(
            DatasetVersion(
                dataset_version_id="v1",
                dataset_id="ds1",
                version="1",
            )
        )
        EvaluationCaseRepository(session).create(
            EvaluationCase(
                case_id="c1",
                dataset_version_id=version.dataset_version_id,
                external_case_id="q1",
                question="What is the capital of France?",
                expected_answer="Paris",
                task_type="qa",
                difficulty="easy",
                metadata_json={},
            )
        )

    report = DatasetQualityService(session_factory=session_factory).evaluate("v1")

    assert report.dataset_id == "ds1"
    assert report.lifecycle_state == "draft"
    assert report.case_count == 1
    assert report.profile_name == "general"
    engine.dispose()
