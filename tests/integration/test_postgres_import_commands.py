"""Both import commands as separate processes on the migrated PostgreSQL schema."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from sqlalchemy import func, select

from ai_eval_platform.storage.models import AgentProfileRecord, Dataset, DatasetVersion, EvaluationCase

from tests.datasets.test_dataset_import_command import CASE, DOCUMENT
from tests.ingestion.gap_support import seed
from tests.integration.test_postgres_input_privacy import requires_postgres, sessions
from tests.storage.test_store_profile_command import DOCUMENT as PROFILE

pytestmark = requires_postgres


@pytest.fixture()
def start(sessions, tmp_path):
    seed(sessions.engine)
    seed(sessions.engine, tenant_id="t-2")

    def run(module, document, *arguments):
        path = tmp_path / f"{module}.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return subprocess.Popen(
            [sys.executable, "-m", f"ai_eval_platform.entrypoints.{module}", "--file", str(path), *arguments],
            env={**os.environ, "DATABASE_URL": sessions.url}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    return run


def ended(process):
    out, err = process.communicate(timeout=120)
    return process.returncode, out, err


def dataset(tenant="t-1", version="1"):
    return ("--tenant-id", tenant, "--version", version, "--quality-status", "validated")


def stored(sessions):
    with sessions() as session:
        return tuple(session.scalar(select(func.count()).select_from(m)) for m in (Dataset, DatasetVersion, EvaluationCase))


def test_a_dataset_is_stored_once_for_its_tenant(sessions, start):
    code, out, err = ended(start("import_dataset", DOCUMENT, *dataset()))
    assert code == 0 and "dataset_version_id=" in out, err
    for tenant, version in (("t-1", "1"), ("t-2", "2")):
        assert ended(start("import_dataset", DOCUMENT, *dataset(tenant, version)))[0] == 1
    assert stored(sessions) == (1, 1, 1)


def test_two_imports_at_the_same_time_store_one_version(sessions, start):
    many = {**DOCUMENT, "cases": [{**CASE, "external_case_id": str(number)} for number in range(200)]}
    results = [ended(process) for process in [start("import_dataset", many, *dataset()) for _ in range(2)]]
    assert sorted(code for code, _out, _err in results) == [0, 1]
    assert stored(sessions) == (1, 1, 200)


def test_a_profile_is_stored_once_for_a_version_of_its_tenant(sessions, start):
    own = ("--tenant-id", "t-1", "--agent-version-id", "av-t-1")
    assert ended(start("store_profile", PROFILE, "--tenant-id", "t-2", "--agent-version-id", "av-t-1"))[0] == 1
    assert [ended(start("store_profile", PROFILE, *own))[0] for _ in range(2)] == [0, 1]
    with sessions() as session:
        assert list(session.scalars(select(AgentProfileRecord.tenant_id))) == ["t-1"]
