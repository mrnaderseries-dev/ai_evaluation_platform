from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.datasets.comparison import (
    DatasetVersionComparisonService,
    compare_dataset_versions,
)
from ai_eval_platform.datasets.lifecycle import compute_content_hash
from ai_eval_platform.datasets.quality import QualityStatus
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


def _version(
    version_id: str,
    *,
    dataset_id: str = "ds1",
    version: str = "1",
    content_hash: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        dataset_version_id=version_id,
        dataset_id=dataset_id,
        version=version,
        content_hash=content_hash,
        metadata_json={"dataset_lifecycle": "finalized"},
    )


def _case(
    case_id: str,
    external: str,
    *,
    question: str,
    answer: str,
    task_type: str = "qa",
    difficulty: str = "easy",
) -> SimpleNamespace:
    return SimpleNamespace(
        case_id=case_id,
        external_case_id=external,
        question=question,
        expected_answer=answer,
        task_type=task_type,
        difficulty=difficulty,
        metadata_json={},
    )


def test_comparison_identifies_added_removed_and_modified_cases():
    baseline_cases = [
        _case("c1", "q1", question="What is 2 + 2?", answer="4"),
        _case("c2", "q2", question="What is 3 + 3?", answer="6"),
    ]
    candidate_cases = [
        _case("c1b", "q1", question="What is 2 + 2?", answer="four"),
        _case("c3", "q3", question="What is 4 + 4?", answer="8"),
    ]

    comparison = compare_dataset_versions(
        _version("v1"),
        baseline_cases,
        _version("v2", version="2"),
        candidate_cases,
    )

    assert comparison.baseline_case_count == 2
    assert comparison.candidate_case_count == 2
    assert comparison.added_case_count == 1
    assert comparison.removed_case_count == 1
    assert comparison.modified_case_count == 1
    assert comparison.unchanged_case_count == 0
    changes = {change.change_type for change in comparison.changes}
    assert changes == {"added", "removed", "modified"}
    modified = next(
        change for change in comparison.changes if change.change_type == "modified"
    )
    assert modified.case_key == "external:q1"


def test_comparison_rejects_different_datasets_and_same_version():
    case = _case("c1", "q1", question="A question", answer="An answer")

    with pytest.raises(ValueError, match="same dataset"):
        compare_dataset_versions(
            _version("v1", dataset_id="ds1"),
            [case],
            _version("v2", dataset_id="ds2"),
            [case],
        )

    with pytest.raises(ValueError, match="must differ"):
        compare_dataset_versions(
            _version("v1"),
            [case],
            _version("v1"),
            [case],
        )


def test_comparison_reports_content_hashes_and_stored_hash_mismatch():
    baseline_cases = [
        _case("c1", "q1", question="What is 2 + 2?", answer="4"),
    ]
    candidate_cases = [
        _case("c1", "q1", question="What is 2 + 2?", answer="four"),
    ]
    baseline_hash = compute_content_hash(baseline_cases)
    candidate_hash = compute_content_hash(candidate_cases)

    comparison = compare_dataset_versions(
        _version("v1", content_hash=baseline_hash),
        baseline_cases,
        _version("v2", version="2", content_hash="0" * 64),
        candidate_cases,
    )

    assert comparison.baseline_computed_content_hash == baseline_hash
    assert comparison.candidate_computed_content_hash == candidate_hash
    assert comparison.baseline_stored_hash_matches is True
    assert comparison.candidate_stored_hash_matches is False


def test_comparison_reports_distribution_and_completeness_changes():
    baseline_cases = [
        _case("c1", "q1", question="Q one", answer="A", task_type="qa"),
        _case("c2", "q2", question="Q two", answer="B", task_type="qa"),
    ]
    candidate_cases = [
        _case("c1", "q1", question="Q one", answer="A", task_type="qa"),
        _case("c2", "q2", question="Q two", answer="B", task_type="tool_use"),
        _case("c3", "q3", question="Q three", answer=None, task_type="tool_use"),
    ]

    comparison = compare_dataset_versions(
        _version("v1"),
        baseline_cases,
        _version("v2", version="2"),
        candidate_cases,
    )

    task_change = comparison.distribution_changes["task_type"]
    assert task_change["count_deltas"] == {"qa": -1, "tool_use": 2}
    completeness = comparison.completeness_changes
    assert completeness["case_count"]["delta"] == 1
    assert completeness["missing_expected_answer_count"]["delta"] == 1


def test_comparison_reports_quality_status_changes():
    baseline_cases = [
        _case(
            "c1",
            "q1",
            question="Duplicate question",
            answer="A",
        ),
        _case(
            "c2",
            "q2",
            question="Duplicate question",
            answer="B",
        ),
    ]
    candidate_cases = [
        _case("c1", "q1", question="Unique one", answer="A"),
        _case("c2", "q2", question="Unique two", answer="B"),
    ]

    comparison = compare_dataset_versions(
        _version("v1"),
        baseline_cases,
        _version("v2", version="2"),
        candidate_cases,
    )

    duplicate_change = next(
        change
        for change in comparison.quality_finding_changes
        if change.check_id == "duplicates.exact_question"
    )
    assert duplicate_change.baseline_status is QualityStatus.WARNING
    assert duplicate_change.candidate_status is QualityStatus.PASS


def test_comparison_service_reads_two_persisted_versions():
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
        session.add(Dataset(dataset_id="ds1", name="comparison dataset"))
        versions = DatasetVersionRepository(session)
        cases = EvaluationCaseRepository(session)
        baseline = versions.create(
            DatasetVersion(
                dataset_version_id="v1",
                dataset_id="ds1",
                version="1",
            )
        )
        candidate = versions.create(
            DatasetVersion(
                dataset_version_id="v2",
                dataset_id="ds1",
                version="2",
            )
        )
        cases.create_many(
            [
                EvaluationCase(
                    case_id="c1",
                    dataset_version_id=baseline.dataset_version_id,
                    external_case_id="q1",
                    question="What is 2 + 2?",
                    expected_answer="4",
                    task_type="qa",
                    difficulty="easy",
                    metadata_json={},
                ),
                EvaluationCase(
                    case_id="c2",
                    dataset_version_id=candidate.dataset_version_id,
                    external_case_id="q1",
                    question="What is 2 + 2?",
                    expected_answer="four",
                    task_type="qa",
                    difficulty="easy",
                    metadata_json={},
                ),
            ]
        )

    comparison = DatasetVersionComparisonService(
        session_factory=session_factory
    ).compare("v1", "v2")

    assert comparison.dataset_id == "ds1"
    assert comparison.modified_case_count == 1
    assert comparison.baseline_lifecycle_state == "draft"
    engine.dispose()


def test_cases_without_external_ids_are_content_matched():
    baseline = [
        SimpleNamespace(
            case_id="c1",
            external_case_id=None,
            question="What is 2 + 2?",
            expected_answer="4",
            task_type="qa",
            difficulty="easy",
            metadata_json={},
        )
    ]
    candidate = [
        SimpleNamespace(
            case_id="c2",
            external_case_id=None,
            question="What is 2 + 2?",
            expected_answer="four",
            task_type="qa",
            difficulty="easy",
            metadata_json={},
        )
    ]

    comparison = compare_dataset_versions(
        _version("v1"),
        baseline,
        _version("v2", version="2"),
        candidate,
    )

    assert comparison.added_case_count == 1
    assert comparison.removed_case_count == 1
    assert comparison.modified_case_count == 0
