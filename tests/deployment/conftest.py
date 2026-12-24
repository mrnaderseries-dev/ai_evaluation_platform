"""Fixtures for deployment tests.

The deployment layer consumes a real persisted policy decision, so the
release-slice fixtures are reused rather than reimplemented.
"""

from __future__ import annotations

import pytest

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    AGENT_ID,
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
    engine,
    seeded,
    session_factory,
)
from tests.release.test_release_slice import correct_answers, make_service


@pytest.fixture()
def allowed_decision(session_factory, seeded):
    service = make_service(session_factory, answers=correct_answers())
    return service.run(build_plan(), idempotency_key="deploy-allowed")


@pytest.fixture()
def blocked_decision(session_factory, seeded):
    answers = {
        BASELINE_VERSION: {"q1": "4", "q2": "6"},
        CANDIDATE_VERSION: {"q1": "4", "q2": "wrong"},
    }
    service = make_service(session_factory, answers=answers)
    return service.run(build_plan(), idempotency_key="deploy-blocked")


@pytest.fixture()
def review_decision(session_factory, seeded):
    answers = {
        BASELINE_VERSION: {"q1": "4", "q2": "wrong"},
        CANDIDATE_VERSION: {"q1": "4", "q2": "wrong"},
    }
    service = make_service(session_factory, answers=answers)
    return service.run(build_plan(), idempotency_key="deploy-review")
