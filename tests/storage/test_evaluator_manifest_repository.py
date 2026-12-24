from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.evaluators.exact_match import ExactMatchEvaluator
from ai_eval_platform.evaluation.manifest import (
    EvaluatorManifestIntegrityError,
    content_hash,
)
from ai_eval_platform.storage.models import EvaluatorManifestRecord
from ai_eval_platform.storage.repositories import EvaluatorManifestRepository


def _manifest_payload():
    manifest = ExactMatchEvaluator().manifest
    return manifest.manifest_hash, manifest.canonical_payload()


def _count(session) -> int:
    return session.scalar(select(func.count()).select_from(EvaluatorManifestRecord))


def test_a_new_manifest_is_inserted(session):
    manifest_hash, payload = _manifest_payload()

    record = EvaluatorManifestRepository(session).ensure(manifest_hash, payload)

    assert record.manifest_hash == manifest_hash
    assert record.metric_name == "exact_match"
    assert record.implementation_version == "exact_match/1"
    assert record.payload == payload
    assert _count(session) == 1


def test_inserting_the_same_manifest_again_is_idempotent(session):
    manifest_hash, payload = _manifest_payload()
    repository = EvaluatorManifestRepository(session)

    repository.ensure(manifest_hash, payload)
    again = repository.ensure(manifest_hash, dict(payload))

    assert again.manifest_hash == manifest_hash
    assert _count(session) == 1


def test_a_payload_that_does_not_match_its_hash_is_refused(session):
    manifest_hash, payload = _manifest_payload()
    altered = {**payload, "implementation_version": "exact_match/2"}

    with pytest.raises(EvaluatorManifestIntegrityError):
        EvaluatorManifestRepository(session).ensure(manifest_hash, altered)

    assert _count(session) == 0


def test_a_stored_row_with_a_different_payload_fails_closed(session):
    manifest_hash, payload = _manifest_payload()
    tampered = {**payload, "output_schema_version": "tampered/1"}
    session.add(
        EvaluatorManifestRecord(
            manifest_hash=manifest_hash,
            metric_name="exact_match",
            implementation_version="exact_match/1",
            payload=tampered,
        )
    )
    session.flush()

    with pytest.raises(EvaluatorManifestIntegrityError):
        EvaluatorManifestRepository(session).ensure(manifest_hash, payload)


def test_the_hash_is_the_content_hash_of_the_stored_payload(session):
    manifest_hash, payload = _manifest_payload()

    record = EvaluatorManifestRepository(session).ensure(manifest_hash, payload)
    session.expire_all()
    stored = session.get(EvaluatorManifestRecord, record.manifest_hash)

    assert content_hash(stored.payload) == stored.manifest_hash
