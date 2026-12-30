"""On real PostgreSQL: a killed worker's answers are kept, and a repeated job decides like an undisturbed one."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from tests.evaluation.repeat_support import declare
from tests.integration.postgres_support import SessionFactory, apply_migrations, fresh_database, requires_postgres
from tests.release.semantics4_support import TENANT, seed
from tests.worker.kept_answer_support import (
    CASES,
    a_repeated_job_decides_like_an_undisturbed_one,
    result_of,
    the_killed_worker_keeps_its_two_answers,
)

pytestmark = requires_postgres


@contextmanager
def _database(tenant_id=None):
    with fresh_database("ai_eval_h3c") as url:
        apply_migrations(url)
        factory = SessionFactory(url)
        try:
            seed(factory, n=CASES, tenant_id=tenant_id)
            declare(factory)
            yield url, factory
        finally:
            factory.dispose()


def test_the_next_worker_keeps_the_answers_of_a_killed_one():
    with _database() as (url, factory):
        execution_id = the_killed_worker_keeps_its_two_answers(url, factory)
        assert len(result_of(factory, execution_id).decisions) == 1


@pytest.mark.parametrize("tenant_id", [None, TENANT])
def test_the_complete_decision_is_the_one_of_an_undisturbed_job(tenant_id):
    with _database(tenant_id) as (_url, repeated), _database(tenant_id) as (_other_url, calm):
        a_repeated_job_decides_like_an_undisturbed_one(repeated, calm, tenant_id)
