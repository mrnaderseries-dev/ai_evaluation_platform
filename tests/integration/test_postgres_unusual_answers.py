"""On real PostgreSQL: unstorable text is a refused answer, and a database error never shows the answer."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import text

from ai_eval_platform.infrastructure.postgres import create_engine_for_postgres

from tests.ingestion.test_ingestion_db import make_session_scope
from tests.integration.postgres_support import apply_migrations, fresh_database, requires_postgres
from tests.release.semantics4_support import TENANT, seed
from tests.worker.answer_storage_support import played, reply, shape
from tests.worker.test_database_errors_hide_the_answer import ANSWER, no_trace_of_the_answer
from tests.worker.test_unstorable_answers import COMPLETED, IN_FREE_FIELDS, IN_TYPED_FIELDS, NORMAL, NUL, SURROGATE, refused

pytestmark = requires_postgres

FIELDS = IN_TYPED_FIELDS + IN_FREE_FIELDS


@pytest.fixture(params=[None, TENANT], ids=["unowned", "tenant"])
def database(request):
    with fresh_database("ai_eval_unusual") as url:
        apply_migrations(url)
        engine = create_engine_for_postgres(url)
        factory = make_session_scope(engine)
        seed(factory, n=10, tenant_id=request.param)
        try:
            yield factory, request.param
        finally:
            engine.dispose()


@pytest.mark.parametrize("value", [NUL, SURROGATE], ids=["nul", "surrogate"])
def test_an_answer_text_that_cannot_be_stored_is_refused(database, value):
    factory, tenant_id = database
    assert shape(played(factory, reply({"content": value}), tenant_id=tenant_id)) == refused("content")


@pytest.mark.parametrize(("document", "field"), FIELDS)
def test_an_escaped_nul_is_stored_only_without_a_tenant(database, document, field):
    factory, tenant_id = database
    found = played(factory, reply(document(NUL)), tenant_id=tenant_id)
    assert shape(found) == (COMPLETED if tenant_id is None else refused(field))


@pytest.mark.parametrize(("document", "field"), IN_FREE_FIELDS)
def test_an_escaped_surrogate_is_stored_only_without_a_tenant(database, document, field):
    factory, tenant_id = database
    found = played(factory, reply(document(SURROGATE)), tenant_id=tenant_id)
    assert shape(found) == (COMPLETED if tenant_id is None else refused(field))


def test_normal_text_is_stored_unchanged(database):
    factory, tenant_id = database
    found = played(factory, reply({"content": NORMAL}), tenant_id=tenant_id)
    assert shape(found) == COMPLETED and found.run.final_answer == NORMAL


def test_the_detail_of_a_refused_row_shows_no_answer(database, caplog):
    factory, tenant_id = database
    with factory() as session:
        session.execute(text(
            "ALTER TABLE runs ADD CONSTRAINT ck_runs_of_a_test CHECK (final_answer IS NULL OR final_answer NOT LIKE 'ZEBRA%')"
        ))
    with caplog.at_level(logging.DEBUG):
        found = played(factory, reply({"content": ANSWER}), tenant_id=tenant_id)
    assert shape(found)[0] == "WORKER_LOST"
    assert "ck_runs_of_a_test" in found.job.error_message
    no_trace_of_the_answer(factory, caplog)
