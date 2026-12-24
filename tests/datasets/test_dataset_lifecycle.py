from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.datasets.lifecycle import (
    DatasetFinalization,
    DatasetLifecycleService,
    compute_content_hash,
    finalize_dataset_version,
    validate_cases_for_finalization,
    verify_finalized,
)
from ai_eval_platform.datasets.status import (
    DRAFT,
    FINALIZED,
    LIFECYCLE_METADATA_KEY,
    DatasetAlreadyFinalizedError,
    DatasetImmutableError,
    DatasetNotFinalizedError,
    DatasetValidationError,
    lifecycle_status,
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


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)

    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture()
def session(engine):
    with Session(engine, expire_on_commit=False, autoflush=False) as db:
        yield db


@pytest.fixture()
def session_factory(engine):
    @contextmanager
    def factory():
        db = Session(engine, expire_on_commit=False, autoflush=False)
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    return factory


def _case(
    case_id: str,
    dataset_version_id: str,
    *,
    external: str | None = "q1",
    question: str = "What is 2 + 2?",
    answer: str | None = "4",
    metadata: dict | None = None,
) -> EvaluationCase:
    return EvaluationCase(
        case_id=case_id,
        dataset_version_id=dataset_version_id,
        external_case_id=external,
        question=question,
        expected_answer=answer,
        metadata_json=metadata or {},
    )


def _seed(
    session: Session,
    *,
    dataset_id: str = "ds-1",
    version_id: str = "dsv-1",
    cases: list[EvaluationCase] | None = None,
    metadata: dict | None = None,
    case_count: int = 0,
) -> DatasetVersion:
    session.add(Dataset(dataset_id=dataset_id, name=f"{dataset_id} dataset"))
    version = DatasetVersionRepository(session).create(
        DatasetVersion(
            dataset_version_id=version_id,
            dataset_id=dataset_id,
            version="1",
            case_count=case_count,
            metadata_json=metadata or {},
        )
    )
    rows = (
        cases
        if cases is not None
        else [
            _case("case-1", version_id, external="q1", question="What is 2 + 2?"),
            _case("case-2", version_id, external="q2", question="What is 3 + 3?"),
        ]
    )
    EvaluationCaseRepository(session).create_many(rows)
    return version


def test_repository_creation_starts_in_draft(session):
    version = _seed(session)

    assert lifecycle_status(version) == DRAFT
    assert version.metadata_json[LIFECYCLE_METADATA_KEY] == DRAFT


def test_a_legacy_version_without_a_marker_is_treated_as_draft(session):
    session.add(Dataset(dataset_id="legacy", name="Legacy"))
    version = DatasetVersion(
        dataset_version_id="legacy-v1",
        dataset_id="legacy",
        version="1",
    )
    session.add(version)
    session.add(_case("legacy-case", "legacy-v1", external="q1"))
    session.flush()

    assert lifecycle_status(version) == DRAFT

    with pytest.raises(DatasetNotFinalizedError, match="finalized"):
        verify_finalized(session, "legacy-v1")


def test_an_unrecognised_lifecycle_state_is_refused(session):
    session.add(Dataset(dataset_id="corrupt", name="Corrupt"))
    version = DatasetVersion(
        dataset_version_id="corrupt-v1",
        dataset_id="corrupt",
        version="1",
        metadata_json={LIFECYCLE_METADATA_KEY: "published"},
    )
    session.add(version)
    session.add(_case("corrupt-case", "corrupt-v1", external="q1"))
    session.flush()

    with pytest.raises(DatasetValidationError, match="unrecognised"):
        lifecycle_status(version)

    with pytest.raises(DatasetValidationError, match="unrecognised"):
        finalize_dataset_version(session, version.dataset_version_id)


def test_repository_creation_refuses_an_unrecognised_state(session):
    session.add(Dataset(dataset_id="corrupt", name="Corrupt"))

    with pytest.raises(DatasetValidationError, match="unrecognised"):
        DatasetVersionRepository(session).create(
            DatasetVersion(
                dataset_version_id="corrupt-v1",
                dataset_id="corrupt",
                version="1",
                metadata_json={LIFECYCLE_METADATA_KEY: "published"},
            )
        )


def test_finalization_computes_case_count_and_content_hash(session):
    version = _seed(session, case_count=99)

    finalized = finalize_dataset_version(session, version.dataset_version_id)

    assert lifecycle_status(finalized) == FINALIZED
    assert finalized.case_count == 2
    assert len(finalized.content_hash) == 64
    assert finalized.metadata_json[LIFECYCLE_METADATA_KEY] == FINALIZED
    assert finalized.metadata_json["finalized_at"]
    verify_finalized(session, version.dataset_version_id)


def test_finalization_preserves_other_metadata(session):
    version = _seed(session, metadata={"quality_status": "validated"})

    finalized = finalize_dataset_version(session, version.dataset_version_id)

    assert finalized.metadata_json["quality_status"] == "validated"


def test_an_empty_dataset_cannot_be_finalized(session):
    version = _seed(session, cases=[])

    with pytest.raises(DatasetValidationError, match="at least one case"):
        finalize_dataset_version(session, version.dataset_version_id)

    assert lifecycle_status(version) == DRAFT


def test_a_blank_question_blocks_finalization(session):
    version = _seed(
        session,
        cases=[_case("case-1", "dsv-1", question="   ")],
    )

    with pytest.raises(DatasetValidationError, match="question"):
        finalize_dataset_version(session, version.dataset_version_id)

    assert lifecycle_status(version) == DRAFT


def test_invalid_evaluation_criteria_block_finalization(session):
    version = _seed(
        session,
        cases=[
            _case(
                "case-1",
                "dsv-1",
                metadata={
                    "evaluation_criteria": {"max_latency_ms": 0},
                },
            )
        ],
    )

    with pytest.raises(DatasetValidationError, match="criteria"):
        finalize_dataset_version(session, version.dataset_version_id)

    assert lifecycle_status(version) == DRAFT


def test_duplicate_case_identifiers_are_refused():
    rows = [
        SimpleNamespace(
            case_id="case-1",
            external_case_id="q1",
            question="Question one?",
            expected_answer="1",
            task_type=None,
            difficulty=None,
            metadata_json={},
        ),
        SimpleNamespace(
            case_id="case-2",
            external_case_id="q1",
            question="Question two?",
            expected_answer="2",
            task_type=None,
            difficulty=None,
            metadata_json={},
        ),
    ]

    with pytest.raises(DatasetValidationError, match="unique"):
        validate_cases_for_finalization(rows)


def test_a_failed_finalization_leaves_the_version_untouched():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    try:
        with Session(engine, expire_on_commit=False, autoflush=False) as session:
            version = _seed(
                session,
                case_count=77,
                cases=[_case("case-1", "dsv-1", question="")],
            )

            with pytest.raises(DatasetValidationError):
                finalize_dataset_version(session, version.dataset_version_id)

            assert lifecycle_status(version) == DRAFT
            assert version.case_count == 77
            assert version.content_hash is None
    finally:
        engine.dispose()


def test_repeated_finalization_is_refused_without_changes(session):
    version = _seed(session)
    finalize_dataset_version(session, version.dataset_version_id)
    count = version.case_count
    digest = version.content_hash
    metadata = dict(version.metadata_json)

    with pytest.raises(DatasetAlreadyFinalizedError, match="already finalized"):
        finalize_dataset_version(session, version.dataset_version_id)

    assert version.case_count == count
    assert version.content_hash == digest
    assert version.metadata_json == metadata


def test_finalized_cases_cannot_be_created_updated_or_deleted(session):
    version = _seed(session)
    finalize_dataset_version(session, version.dataset_version_id)
    cases = EvaluationCaseRepository(session)

    with pytest.raises(DatasetImmutableError, match="immutable"):
        cases.create(_case("case-3", "dsv-1", external="q3"))

    with pytest.raises(DatasetImmutableError, match="immutable"):
        cases.update("case-1", question="Changed?")

    with pytest.raises(DatasetImmutableError, match="immutable"):
        cases.delete("case-1")

    with pytest.raises(DatasetImmutableError, match="immutable"):
        cases.create_many([_case("case-3", "dsv-1", external="q3")])

    assert session.get(EvaluationCase, "case-1").question == "What is 2 + 2?"


def test_finalized_metadata_cannot_be_updated(session):
    version = _seed(session)
    finalize_dataset_version(session, version.dataset_version_id)
    repository = DatasetVersionRepository(session)

    with pytest.raises(DatasetImmutableError, match="metadata"):
        repository.update_metadata(
            version.dataset_version_id,
            {"quality_status": "changed"},
        )

    with pytest.raises(DatasetImmutableError, match="metadata"):
        repository.update_metadata(
            version.dataset_version_id,
            {LIFECYCLE_METADATA_KEY: DRAFT},
        )

    assert lifecycle_status(version) == FINALIZED


def test_metadata_update_cannot_bypass_finalization(session):
    version = _seed(session)

    with pytest.raises(DatasetImmutableError, match="lifecycle service"):
        DatasetVersionRepository(session).update_metadata(
            version.dataset_version_id,
            {LIFECYCLE_METADATA_KEY: FINALIZED},
        )

    assert lifecycle_status(version) == DRAFT
    assert version.content_hash is None


def test_draft_cases_can_still_be_edited(session):
    _seed(session)
    cases = EvaluationCaseRepository(session)

    cases.update("case-1", question="Updated question?")
    cases.delete("case-2")
    cases.create(_case("case-3", "dsv-1", external="q3"))

    assert session.get(EvaluationCase, "case-1").question == "Updated question?"
    assert session.get(EvaluationCase, "case-2") is None
    assert cases.count_for_dataset("dsv-1") == 2


def test_content_hash_is_deterministic_and_changes_with_content(session):
    _seed(session)
    cases = EvaluationCaseRepository(session).list_for_dataset("dsv-1")

    first = compute_content_hash(cases)
    second = compute_content_hash(cases)

    assert first == second

    EvaluationCaseRepository(session).update("case-1", question="Changed?")
    changed = compute_content_hash(
        EvaluationCaseRepository(session).list_for_dataset("dsv-1")
    )

    assert changed != first


def test_content_hash_excludes_database_generated_case_ids(session):
    _seed(
        session,
        dataset_id="ds-a",
        version_id="dsv-a",
        cases=[_case("case-a", "dsv-a", external="q1", question="Same?")],
    )
    _seed(
        session,
        dataset_id="ds-b",
        version_id="dsv-b",
        cases=[_case("case-b", "dsv-b", external="q1", question="Same?")],
    )

    first = finalize_dataset_version(session, "dsv-a")
    second = finalize_dataset_version(session, "dsv-b")

    assert first.content_hash == second.content_hash


def test_verification_rejects_a_tampered_hash(session):
    version = _seed(session)
    finalize_dataset_version(session, version.dataset_version_id)
    version.content_hash = "0" * 64

    with pytest.raises(DatasetValidationError, match="content hash"):
        verify_finalized(session, version.dataset_version_id)


def test_the_service_finalizes_and_commits(session_factory):
    with session_factory() as session:
        _seed(session)

    result = DatasetLifecycleService(
        session_factory=session_factory
    ).finalize("dsv-1")

    assert isinstance(result, DatasetFinalization)
    assert result.case_count == 2

    with session_factory() as session:
        version = session.get(DatasetVersion, "dsv-1")
        assert lifecycle_status(version) == FINALIZED
        assert version.content_hash == result.content_hash


def test_finalized_versions_are_visible_to_count_queries(session):
    version = _seed(session)
    finalize_dataset_version(session, version.dataset_version_id)

    assert (
        EvaluationCaseRepository(session).count_for_dataset("dsv-1")
        == version.case_count
    )
