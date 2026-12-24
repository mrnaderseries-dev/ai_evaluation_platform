from __future__ import annotations

import pytest

from ai_eval_platform.datasets.status import DatasetNotFinalizedError
from ai_eval_platform.release import ReleaseExecutionError
from ai_eval_platform.storage.models import DatasetVersion

from tests.release.conftest import (
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
    seeded,
    session_factory,
)
from tests.release.test_release_slice import correct_answers, make_service


def test_release_coverage_rejects_a_draft_dataset(
    session_factory, seeded
):
    with session_factory() as session:
        version = session.get(DatasetVersion, DATASET_VERSION_ID)
        version.metadata_json = {
            **version.metadata_json,
            "dataset_lifecycle": "draft",
        }

    service = make_service(session_factory, answers=correct_answers())

    with pytest.raises(ReleaseExecutionError, match="finalized"):
        service.run(build_plan())


def test_release_coverage_rejects_a_tampered_finalized_dataset(
    session_factory, seeded
):
    with session_factory() as session:
        session.get(DatasetVersion, DATASET_VERSION_ID).content_hash = "0" * 64

    service = make_service(session_factory, answers=correct_answers())

    with pytest.raises(ReleaseExecutionError, match="content hash"):
        service.run(build_plan())


@pytest.mark.parametrize(
    "coverage_method",
    ("_dataset_case_coverage", "_case_measurement_coverage"),
)
def test_coverage_methods_reject_a_draft_dataset(
    session_factory, seeded, coverage_method
):
    service = make_service(session_factory, answers=correct_answers())
    result = service.run(build_plan())

    with session_factory() as session:
        version = session.get(DatasetVersion, DATASET_VERSION_ID)
        version.metadata_json = {
            **version.metadata_json,
            "dataset_lifecycle": "draft",
        }

    with session_factory() as session:
        with pytest.raises(DatasetNotFinalizedError, match="finalized"):
            getattr(service, coverage_method)(
                session,
                execution_id=result.execution_id,
                version_id=CANDIDATE_VERSION,
            )
