"""Static case classification: strict parsing, finalization and the dataset hash."""

from __future__ import annotations

import dataclasses
import inspect
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.cases.classification import (
    CASE_CLASSIFICATION_METADATA_KEY,
    CaseClassification,
    CaseClassificationError,
    ReviewRequirement,
    Risk,
    parse_case_classification,
)
from ai_eval_platform.datasets.lifecycle import (
    compute_content_hash,
    finalize_dataset_version,
    verify_finalized,
)
from ai_eval_platform.datasets.status import (
    DRAFT,
    DatasetImmutableError,
    DatasetValidationError,
    lifecycle_status,
)
from ai_eval_platform.storage.models import Base, Dataset, DatasetVersion, EvaluationCase
from ai_eval_platform.storage.repositories import EvaluationCaseRepository

LEGACY_CONTENT_HASH = "1a13ffe17cb059285483c3cf16be76e61110af337e5fda735b5e07fa66fbe56d"

VALID = {
    "risk": "MEDIUM",
    "reference_available": True,
    "derivable": False,
    "review_requirement": "NONE",
}


def _classified(**overrides):
    return {CASE_CLASSIFICATION_METADATA_KEY: {**VALID, **overrides}}


def _legacy_rows():
    return [
        SimpleNamespace(
            case_id="case-1",
            external_case_id="q1",
            question="What is 2 + 2?",
            expected_answer="4",
            task_type=None,
            difficulty=None,
            metadata_json={
                "evaluation_criteria": {"expected_context_sources": ["doc-1"]},
                "topic": "arithmetic",
            },
        ),
        SimpleNamespace(
            case_id="case-2",
            external_case_id="q2",
            question="What is 3 + 3?",
            expected_answer="6",
            task_type="qa",
            difficulty="easy",
            metadata_json={},
        ),
    ]


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False, autoflush=False) as db:
        yield db
    engine.dispose()


def _seed(session, version_id, metadata_by_case, dataset_id="ds-1"):
    if session.get(Dataset, dataset_id) is None:
        session.add(Dataset(dataset_id=dataset_id, name="Golden"))
    session.add(
        DatasetVersion(
            dataset_version_id=version_id,
            dataset_id=dataset_id,
            version=version_id,
            case_count=0,
        )
    )
    for index, metadata in enumerate(metadata_by_case, start=1):
        session.add(
            EvaluationCase(
                case_id=f"{version_id}-case-{index}",
                dataset_version_id=version_id,
                external_case_id=f"q{index}",
                question=f"What is {index} + {index}?",
                expected_answer=str(2 * index),
                metadata_json=metadata,
            )
        )
    session.flush()


def test_the_metadata_key_is_case_classification():
    assert CASE_CLASSIFICATION_METADATA_KEY == "case_classification"


@pytest.mark.parametrize(
    "metadata",
    [None, {}, {"topic": "arithmetic"}, {"evaluation_criteria": {"max_latency_ms": 10}}],
)
def test_an_absent_key_leaves_the_case_unclassified(metadata):
    assert parse_case_classification(metadata) is None


def test_a_complete_object_is_parsed_into_typed_values():
    parsed = parse_case_classification(
        _classified(risk="HIGH", reference_available=False, derivable=True, review_requirement="EXPERT")
    )

    assert parsed == CaseClassification(
        risk=Risk.HIGH,
        reference_available=False,
        derivable=True,
        review_requirement=ReviewRequirement.EXPERT,
    )


@pytest.mark.parametrize("risk", ["LOW", "MEDIUM", "HIGH"])
@pytest.mark.parametrize("requirement", ["NONE", "GENERAL", "EXPERT"])
def test_every_vocabulary_value_is_accepted(risk, requirement):
    parsed = parse_case_classification(_classified(risk=risk, review_requirement=requirement))

    assert parsed.risk is Risk(risk)
    assert parsed.review_requirement is ReviewRequirement(requirement)


def test_the_vocabularies_are_closed():
    assert {item.value for item in Risk} == {"LOW", "MEDIUM", "HIGH"}
    assert {item.value for item in ReviewRequirement} == {"NONE", "GENERAL", "EXPERT"}


def _without(field):
    payload = dict(VALID)
    del payload[field]
    return {CASE_CLASSIFICATION_METADATA_KEY: payload}


MALFORMED = {
    "null object": {CASE_CLASSIFICATION_METADATA_KEY: None},
    "list instead of object": {CASE_CLASSIFICATION_METADATA_KEY: ["HIGH"]},
    "string instead of object": {CASE_CLASSIFICATION_METADATA_KEY: "HIGH"},
    "empty object": {CASE_CLASSIFICATION_METADATA_KEY: {}},
    "risk only": {CASE_CLASSIFICATION_METADATA_KEY: {"risk": "HIGH"}},
    "missing risk": _without("risk"),
    "missing reference_available": _without("reference_available"),
    "missing derivable": _without("derivable"),
    "missing review_requirement": _without("review_requirement"),
    "unknown field": _classified(confidence=0.9),
    "lowercase risk": _classified(risk="high"),
    "padded risk": _classified(risk="HIGH "),
    "unknown risk": _classified(risk="CRITICAL"),
    "numeric risk": _classified(risk=3),
    "null risk": _classified(risk=None),
    "string boolean": _classified(reference_available="true"),
    "integer boolean": _classified(reference_available=1),
    "null boolean": _classified(derivable=None),
    "zero boolean": _classified(derivable=0),
    "lowercase requirement": _classified(review_requirement="general"),
    "unknown requirement": _classified(review_requirement="SENIOR"),
    "boolean requirement": _classified(review_requirement=False),
}


@pytest.mark.parametrize("metadata", MALFORMED.values(), ids=MALFORMED.keys())
def test_a_partial_or_malformed_object_is_rejected(metadata):
    with pytest.raises(CaseClassificationError):
        parse_case_classification(metadata)


def test_the_error_is_a_value_error_for_existing_handlers():
    assert issubclass(CaseClassificationError, ValueError)


@pytest.mark.parametrize(
    ("metadata", "secret"),
    [
        (_classified(risk="SECRET-RISK-VALUE"), "SECRET-RISK-VALUE"),
        (_classified(review_requirement="SECRET-LEVEL"), "SECRET-LEVEL"),
        (_classified(reference_available="SECRET-BOOL"), "SECRET-BOOL"),
        (_classified(**{"SECRET-FIELD-VALUE": 1}), None),
    ],
)
def test_errors_name_the_field_and_not_the_value(metadata, secret):
    with pytest.raises(CaseClassificationError) as caught:
        parse_case_classification(metadata)

    message = str(caught.value)
    assert CASE_CLASSIFICATION_METADATA_KEY in message
    if secret is not None:
        assert secret not in message


def test_a_metadata_value_that_is_not_a_mapping_is_rejected():
    with pytest.raises(CaseClassificationError):
        parse_case_classification(["case_classification"])


def test_the_parsed_classification_is_immutable_and_the_input_is_untouched():
    metadata = _classified()
    snapshot = {key: dict(value) for key, value in metadata.items()}

    parsed = parse_case_classification(metadata)

    with pytest.raises(dataclasses.FrozenInstanceError):
        parsed.risk = Risk.LOW
    assert metadata == snapshot


def test_the_parser_accepts_only_static_metadata():
    assert list(inspect.signature(parse_case_classification).parameters) == ["metadata"]


@pytest.mark.parametrize(
    ("risk", "declared", "effective"),
    [
        ("HIGH", "NONE", "GENERAL"),
        ("HIGH", "GENERAL", "GENERAL"),
        ("HIGH", "EXPERT", "EXPERT"),
        ("MEDIUM", "NONE", "NONE"),
        ("MEDIUM", "EXPERT", "EXPERT"),
        ("LOW", "NONE", "NONE"),
        ("LOW", "GENERAL", "GENERAL"),
    ],
)
def test_high_risk_always_requires_at_least_general_review(risk, declared, effective):
    parsed = parse_case_classification(_classified(risk=risk, review_requirement=declared))

    assert parsed.review_requirement is ReviewRequirement(declared)
    assert parsed.effective_review_requirement is ReviewRequirement(effective)
    assert parsed.review_required is (effective != "NONE")


@pytest.mark.parametrize(
    ("reference", "derivable", "possible"),
    [(True, True, True), (True, False, True), (False, True, True), (False, False, False)],
)
def test_verification_is_possible_with_a_reference_or_a_derivation(reference, derivable, possible):
    parsed = parse_case_classification(_classified(reference_available=reference, derivable=derivable))

    assert parsed.verification_possible is possible


def test_an_absent_key_keeps_the_legacy_content_hash():
    assert compute_content_hash(_legacy_rows()) == LEGACY_CONTENT_HASH


def test_a_legacy_dataset_finalizes_with_the_legacy_hash(session):
    rows = _legacy_rows()
    session.add(Dataset(dataset_id="ds-legacy", name="Legacy"))
    session.add(DatasetVersion(dataset_version_id="dsv-legacy", dataset_id="ds-legacy", version="1", case_count=0))
    for row in rows:
        session.add(
            EvaluationCase(
                case_id=row.case_id,
                dataset_version_id="dsv-legacy",
                external_case_id=row.external_case_id,
                question=row.question,
                expected_answer=row.expected_answer,
                task_type=row.task_type,
                difficulty=row.difficulty,
                metadata_json=row.metadata_json,
            )
        )
    session.flush()

    assert finalize_dataset_version(session, "dsv-legacy").content_hash == LEGACY_CONTENT_HASH


def test_adding_a_classification_changes_the_hash():
    rows = _legacy_rows()
    rows[1].metadata_json = _classified()

    assert compute_content_hash(rows) != LEGACY_CONTENT_HASH


@pytest.mark.parametrize(
    ("field", "other"),
    [
        ("risk", "HIGH"),
        ("reference_available", False),
        ("derivable", True),
        ("review_requirement", "GENERAL"),
    ],
)
def test_every_static_field_is_part_of_the_hash(field, other):
    base = _legacy_rows()
    base[0].metadata_json = _classified()
    changed = _legacy_rows()
    changed[0].metadata_json = _classified(**{field: other})

    assert compute_content_hash(base) != compute_content_hash(changed)


def test_a_valid_classification_finalizes(session):
    _seed(session, "dsv-1", [_classified(), _classified(risk="HIGH", review_requirement="EXPERT")])

    version = finalize_dataset_version(session, "dsv-1")

    assert version.case_count == 2
    assert version.content_hash


@pytest.mark.parametrize(
    "metadata",
    [MALFORMED["risk only"], MALFORMED["null object"], MALFORMED["unknown field"], MALFORMED["string boolean"]],
    ids=["partial", "null", "unknown-field", "string-boolean"],
)
def test_a_malformed_classification_blocks_finalization(session, metadata):
    _seed(session, "dsv-1", [_classified(), metadata])

    with pytest.raises(DatasetValidationError, match="dsv-1-case-2.*case classification"):
        finalize_dataset_version(session, "dsv-1")

    version = session.get(DatasetVersion, "dsv-1")
    assert lifecycle_status(version) == DRAFT
    assert version.content_hash is None


def test_changing_a_risk_label_requires_a_new_dataset_version(session):
    _seed(session, "dsv-1", [_classified(risk="LOW")])
    first = finalize_dataset_version(session, "dsv-1")
    first_hash = first.content_hash

    with pytest.raises(DatasetImmutableError, match="immutable"):
        EvaluationCaseRepository(session).update("dsv-1-case-1", metadata_json=_classified(risk="HIGH"))

    case = session.get(EvaluationCase, "dsv-1-case-1")
    case.metadata_json = _classified(risk="HIGH")
    session.flush()

    with pytest.raises(DatasetValidationError, match="content hash"):
        verify_finalized(session, "dsv-1")

    case.metadata_json = _classified(risk="LOW")
    session.flush()
    verify_finalized(session, "dsv-1")

    _seed(session, "dsv-2", [_classified(risk="HIGH")])
    second = finalize_dataset_version(session, "dsv-2")

    assert second.content_hash != first_hash
    assert session.get(DatasetVersion, "dsv-1").content_hash == first_hash
