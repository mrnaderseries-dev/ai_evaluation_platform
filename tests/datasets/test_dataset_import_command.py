"""The dataset import: everything is checked before one transaction writes for one tenant."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import event as sql_event
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ai_eval_platform.datasets.lifecycle import verify_finalized
from ai_eval_platform.storage.models import Dataset, DatasetVersion, EvaluationCase, Tenant

from tests.ingestion.gap_support import gap_engine, seed
from tests.ingestion.test_ingestion_db import make_session_scope

SHOP_AGENT = Path(__file__).resolve().parents[2] / "examples" / "shop_agent"
sys.path.append(str(SHOP_AGENT))

from shop_agent.platform_cases import export

CASE = {"external_case_id": "a", "question": "Cancel it?", "expected_answer": None, "task_type": None,
        "difficulty": None, "metadata": {"evaluation_criteria": {"answer_text": {"must_mention": ["done"]}}}}
DOCUMENT = {"dataset": "shop", "metadata": {"data_class": "SYNTHETIC"}, "cases": [CASE]}
QUALITY = ("--quality-status", "validated")


@pytest.fixture()
def command(gap_engine, monkeypatch, capsys, tmp_path):
    from ai_eval_platform.entrypoints import import_dataset

    seed(gap_engine)
    seed(gap_engine, tenant_id="t-2")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setattr(import_dataset, "session_scope", make_session_scope(gap_engine))

    def run(document, *arguments, tenant="t-1", version="1"):
        path = tmp_path / "cases.json"
        path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
        try:
            code = import_dataset.main(
                ["--tenant-id", tenant, "--file", str(path), "--version", version, *arguments]
            )
        except SystemExit as stop:
            code = stop.code
        return code, capsys.readouterr()

    return run


def changed(**fields):
    return {**copy.deepcopy(DOCUMENT), **fields}


def with_case(**fields):
    return changed(cases=[{**copy.deepcopy(CASE), **fields}])


def stored(engine):
    with Session(engine) as session:
        return tuple(session.scalar(select(func.count()).select_from(m)) for m in (Dataset, DatasetVersion, EvaluationCase))


def test_the_exported_file_becomes_one_finalized_version_of_one_tenant(command, gap_engine):
    document = export(["default", "hard"])
    code, printed = command(
        document, *QUALITY, "--evidence", "review-1", "--covers-requirement", "expected_actions", "answer_text",
        "--covers-metric", "expected_actions", "answer_text",
    )
    assert code == 0, printed.err
    with Session(gap_engine) as session:
        (version,) = session.scalars(select(DatasetVersion))
        assert f"dataset_version_id={version.dataset_version_id}" in printed.out
        assert verify_finalized(session, version.dataset_version_id).case_count == 22
        metadata = dict(version.metadata_json)
        assert metadata.pop("finalized_at")
        assert metadata == {
            "data_class": "SYNTHETIC", "quality_status": "validated", "dataset_lifecycle": "finalized",
            "validation_evidence_refs": ["review-1"],
            "requirement_types_covered": ["expected_actions", "answer_text"],
            "metrics_covered": ["expected_actions", "answer_text"],
        }
        cases = {case.external_case_id: case for case in session.scalars(select(EvaluationCase))}
        assert {name: [c.question, c.expected_answer, c.metadata_json] for name, c in cases.items()} == {
            c["external_case_id"]: [c["question"], c["expected_answer"], c["metadata"]] for c in document["cases"]
        }
        owners = [*session.scalars(select(Dataset.tenant_id)), version.tenant_id, *(c.tenant_id for c in cases.values())]
        assert set(owners) == {"t-1"}


@pytest.mark.parametrize(("metadata", "arguments", "named"), [
    ({"data_class": "SYNTHETIC"}, (), "quality_status"),
    ({"quality_status": "validated"}, (), "data_class"),
    ({}, QUALITY, "data_class"),
    ({"data_class": "SYNTHETIC"}, (*QUALITY, "--data-class", "PUBLIC"), "data_class"),
    ({"data_class": "SYNTHETIC", "quality_status": "draft"}, QUALITY, "quality_status"),
])
def test_what_nobody_declares_or_two_declare_differently_is_refused(command, gap_engine, metadata, arguments, named):
    code, printed = command(changed(metadata=metadata), *arguments)
    assert code == 1 and named in printed.err and printed.out == ""
    assert stored(gap_engine) == (0, 0, 0)


@pytest.mark.parametrize("arguments", [
    (), ("--data-class", "SYNTHETIC", *QUALITY),
])
def test_the_file_alone_or_the_same_value_twice_is_enough(command, arguments):
    assert command(changed(metadata={"data_class": "SYNTHETIC", "quality_status": "validated"}), *arguments)[0] == 0


@pytest.mark.parametrize(("document", "named"), [
    ("{", "JSON"),
    ('{"dataset": "a", "dataset": "b"}', "dataset"),
    ('{"dataset": "a", "metadata": {"x": NaN}, "cases": []}', "NaN"),
    ([], "object"),
    ({**DOCUMENT, "extra": 1}, "extra"),
    ({"dataset": "shop", "cases": [CASE]}, "metadata"),
    (changed(dataset=" "), "dataset"),
    (changed(dataset="x" * 256), "dataset"),
    (changed(cases=[]), "case"),
    (changed(cases=[CASE, CASE]), "a"),
    (changed(cases=["a"]), "cases[0]"),
    (with_case(question=" "), "question"),
    (with_case(external_case_id=None), "external_case_id"),
    (with_case(external_case_id="x" * 256), "external_case_id"),
    (with_case(expected_answer=5), "expected_answer"),
    (with_case(task_type="x" * 101), "task_type"),
    (with_case(difficulty="x" * 51), "difficulty"),
    (with_case(metadata=[]), "metadata"),
    (with_case(unknown=1), "unknown"),
    (with_case(question="a\x00b"), "question"),
    (with_case(metadata={"note": "\ud800"}), "note"),
    (with_case(metadata={"evaluation_criteria": {"answer_txt": {}}}), "answer_txt"),
    (with_case(metadata={"evaluation_criteria": {"answer_text": {"must_mention": [{"pattern": "("}]}}}), "answer_text"),
    (with_case(metadata={"case_classification": {"risk": "HIGH"}}), "case_classification"),
    (changed(metadata={"data_class": 5}), "data_class"),
    (changed(metadata={"data_class": "x" * 65}), "data_class"),
    (changed(metadata={"data_class": "SYNTHETIC", "dataset_lifecycle": "finalized"}), "dataset_lifecycle"),
    (changed(metadata={"data_class": "SYNTHETIC", "finalized_at": "now"}), "finalized_at"),
    (changed(metadata={"data_class": "SYNTHETIC", "is_active": "yes"}), "is_active"),
    (changed(metadata={"data_class": "SYNTHETIC", "metrics_covered": "exact_match"}), "metrics_covered"),
    (changed(metadata={"data_class": "SYNTHETIC", "metrics_covered": ["exact_macth"]}), "exact_macth"),
])
def test_a_wrong_file_is_refused_before_the_database_is_used(command, gap_engine, document, named):
    statements = []
    sql_event.listen(gap_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    code, printed = command(document, *QUALITY)
    assert code == 1 and named in printed.err and printed.out == ""
    assert statements == []


@pytest.mark.parametrize("arguments", [("--quality-status", "validatd"), ("--quality-status", " ")])
def test_a_mistyped_quality_status_is_refused(command, gap_engine, arguments):
    code, printed = command(DOCUMENT, *arguments)
    assert code in (1, 2) and "quality" in printed.err
    assert stored(gap_engine) == (0, 0, 0)


def test_a_last_wrong_case_leaves_nothing(command, gap_engine):
    good = [{**CASE, "external_case_id": str(number)} for number in range(5)]
    assert command(changed(cases=[*good, {**CASE, "metadata": {"evaluation_criteria": {"x": 1}}}]), *QUALITY)[0] == 1
    assert stored(gap_engine) == (0, 0, 0)


def test_a_failure_while_writing_leaves_nothing(command, gap_engine, monkeypatch):
    from ai_eval_platform.datasets import importer

    def fail(*_args, **_kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(importer, "finalize_dataset_version", fail)
    code, printed = command(DOCUMENT, *QUALITY)
    assert code == 1 and "RuntimeError" in printed.err and "secret" not in printed.err
    assert stored(gap_engine) == (0, 0, 0)


def test_an_existing_version_is_never_overwritten_and_a_new_one_is_added(command, gap_engine):
    assert command(DOCUMENT, *QUALITY)[0] == 0
    for document in (DOCUMENT, with_case(question="Another?")):
        code, printed = command(document, *QUALITY)
        assert code == 1 and "already" in printed.err
        assert stored(gap_engine) == (1, 1, 1)
    assert command(with_case(question="Another?"), *QUALITY, version="2")[0] == 0
    assert stored(gap_engine) == (1, 2, 2)
    with Session(gap_engine) as session:
        assert sorted(session.scalars(select(EvaluationCase.question))) == ["Another?", "Cancel it?"]


def test_the_name_of_another_tenant_is_not_taken_over_and_not_explained(command, gap_engine):
    assert command(DOCUMENT, *QUALITY)[0] == 0
    code, printed = command(DOCUMENT, *QUALITY, tenant="t-2", version="2")
    assert code == 1 and "not available" in printed.err and "t-1" not in printed.err
    assert stored(gap_engine) == (1, 1, 1)


def test_an_unknown_or_suspended_tenant_is_refused(command, gap_engine):
    assert "tenant" in command(DOCUMENT, *QUALITY, tenant="nobody")[1].err
    with Session(gap_engine) as session:
        session.get(Tenant, "t-2").status = "suspended"
        session.commit()
    code, printed = command(DOCUMENT, *QUALITY, tenant="t-2")
    assert code == 1 and "active" in printed.err
    assert stored(gap_engine) == (0, 0, 0)


def test_a_missing_file_or_setting_is_named(command, gap_engine, monkeypatch, capsys):
    from ai_eval_platform.entrypoints import import_dataset

    assert import_dataset.main(["--tenant-id", "t-1", "--file", "missing.json", "--version", "1"]) == 1
    assert "missing.json" in capsys.readouterr().err
    monkeypatch.delenv("DATABASE_URL")
    code, printed = command(DOCUMENT, *QUALITY)
    assert code == 2 and "DATABASE_URL" in printed.err
