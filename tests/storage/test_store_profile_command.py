"""The profile command: one checked file, one agent version of one tenant, never an overwrite."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import event as sql_event
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import profile_content_hash
from ai_eval_platform.storage.models import AgentProfileRecord

from tests.ingestion.gap_support import gap_engine, seed
from tests.ingestion.test_ingestion_db import make_session_scope

DOCUMENT = {
    "profile_version": "1", "visibility_level": "V3", "limits": {"max_steps": 8}, "write_handling": "ISOLATED_COPY",
    "tools": [{"name": "find_order", "effect": "READ"}, {"name": "cancel_order", "effect": "WRITE"}],
}


@pytest.fixture()
def command(gap_engine, monkeypatch, capsys, tmp_path):
    from ai_eval_platform.entrypoints import store_profile

    seed(gap_engine)
    seed(gap_engine, tenant_id="t-2")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setattr(store_profile, "session_scope", make_session_scope(gap_engine))

    def run(document, *, tenant="t-1", version="av-t-1"):
        path = tmp_path / "profile.json"
        path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
        try:
            code = store_profile.main(["--tenant-id", tenant, "--agent-version-id", version, "--file", str(path)])
        except SystemExit as stop:
            code = stop.code
        return code, capsys.readouterr()

    return run


def rows(engine):
    with Session(engine) as session:
        return [
            (row.tenant_id, row.agent_version_id, row.profile_version, row.content_hash)
            for row in session.scalars(select(AgentProfileRecord).order_by(AgentProfileRecord.profile_version))
        ]


def test_the_stored_profile_is_the_file(command, gap_engine):
    code, printed = command(DOCUMENT)
    digest = profile_content_hash(AgentProfile.model_validate(DOCUMENT))
    assert code == 0, printed.err
    assert rows(gap_engine) == [("t-1", "av-t-1", "1", digest)]
    assert digest in printed.out


@pytest.mark.parametrize(("document", "named"), [
    ("{", "JSON"),
    ('{"profile_version": "1", "profile_version": "2"}', "profile_version"),
    ([], "object"),
    ({**DOCUMENT, "colour": "x"}, "colour"),
    ({key: value for key, value in DOCUMENT.items() if key != "visibility_level"}, "visibility_level"),
    ({**DOCUMENT, "write_handling": "TRUST_ME"}, "write_handling"),
    ({**DOCUMENT, "tools": [{"name": "a"}, {"name": "a"}]}, "tools"),
    ({**DOCUMENT, "limits": {"max_steps": 0}}, "limits.max_steps"),
    ({**DOCUMENT, "adapter_version": "a\x00b"}, "adapter_version"),
])
def test_a_wrong_file_is_refused_before_the_database_is_used(command, gap_engine, document, named):
    statements = []
    sql_event.listen(gap_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    code, printed = command(document)
    assert code == 1 and named in printed.err and "TRUST_ME" not in printed.err
    assert statements == []


@pytest.mark.parametrize(("tenant", "version"), [("t-2", "av-t-1"), ("t-1", "av-t-2"), ("t-1", "none"), ("nobody", "av-t-1")])
def test_a_version_of_another_tenant_is_not_found(command, gap_engine, tenant, version):
    code, printed = command(DOCUMENT, tenant=tenant, version=version)
    assert code == 1 and "does not exist" in printed.err
    assert rows(gap_engine) == []


def test_an_existing_profile_version_is_never_overwritten(command, gap_engine):
    assert command(DOCUMENT)[0] == 0
    before = rows(gap_engine)
    for document in (DOCUMENT, {**DOCUMENT, "visibility_level": "V0"}):
        code, printed = command(document)
        assert code == 1 and "already" in printed.err
        assert rows(gap_engine) == before
    assert command({**DOCUMENT, "profile_version": "2"})[0] == 0
    assert len(rows(gap_engine)) == 2


def test_write_tools_without_handling_are_stored_and_named(command, gap_engine):
    document = {key: value for key, value in DOCUMENT.items() if key != "write_handling"}
    code, printed = command(document)
    assert code == 0 and len(rows(gap_engine)) == 1
    assert "cancel_order" in printed.out and "write_handling" in printed.out
