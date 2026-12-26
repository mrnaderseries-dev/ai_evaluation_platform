"""Contract 8.1: the most frequent refusals of one tenant, with one example run each."""

from __future__ import annotations

import pytest
from sqlalchemy import event as sql_event
from sqlalchemy.orm import Session

from ai_eval_platform.storage.coverage_gaps import CoverageGapRepository, GapKind, GapOccurrence
from ai_eval_platform.storage.gap_resolutions import Resolution
from ai_eval_platform.storage.models import AgentVersion

from tests.ingestion.gap_support import gap_engine, seed
from tests.ingestion.test_ingestion_db import make_session_scope
from tests.storage.test_gap_resolutions import CODE, KIND, ledger


@pytest.fixture()
def command(gap_engine, monkeypatch, capsys):
    from ai_eval_platform.entrypoints import gap_report

    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setattr(gap_report, "session_scope", make_session_scope(gap_engine))

    def run(*arguments):
        try:
            code = gap_report.main(list(arguments))
        except SystemExit as stop:
            code = stop.code
        return code, capsys.readouterr()

    return run


def table(printed):
    return [line.split("\t") for line in printed.out.splitlines() if "\t" in line]


def another_version(engine):
    with Session(engine) as session:
        session.add(AgentVersion(agent_version_id="av-2", agent_id="agent-t-1", version="2", tenant_id="t-1"))
        session.commit()


def test_the_most_frequent_come_first_with_times_example_and_status(ledger, gap_engine, command):
    ledger.seen(0, "a", code="RARE")
    ledger.seen(1, "b")
    ledger.seen(3, "c")
    with Session(gap_engine) as session:
        CoverageGapRepository(session).record([GapOccurrence(
            kind=GapKind.TOTALS_MISMATCH, code="X", stage="s", source_key=str(n), tenant_id="t-1",
            agent_version_id="av-t-1", run_id=f"run-{n}") for n in (1, 2, 3)])
        session.commit()
    code, printed = command("--tenant-id", "t-1")
    header, *lines = table(printed)
    assert code == 0
    assert header == ["kind", "code", "count", "first", "last", "example_run", "status"]
    assert [line[:3] for line in lines] == [["TOTALS_MISMATCH", "X", "3"], [KIND.value, CODE, "2"], [KIND.value, "RARE", "1"]]
    assert lines[0][5] == "run-1" and lines[1][5] == "-"
    assert lines[1][3:5] == ["2026-05-02T00:00:00+00:00", "2026-05-04T00:00:00+00:00"]
    assert {line[6] for line in lines} == {"OPEN"}
    assert "cut" not in printed.out


def test_closed_and_regressed_are_shown(ledger, command):
    ledger.seen(0, "a")
    ledger.seen(0, "b", code="BACK")
    ledger.close(1)
    ledger.close(1, code="BACK")
    ledger.seen(2, "c", code="BACK")
    _code, printed = command("--tenant-id", "t-1")
    assert {line[1]: line[6] for line in table(printed)[1:]} == {"BACK": "REGRESSED", CODE: "CLOSED"}


@pytest.mark.parametrize(("close_second", "back", "expected"), [
    (False, False, "OPEN"), (True, False, "CLOSED"), (False, True, "REGRESSED"),
])
def test_one_line_over_several_agent_versions_shows_the_worst_state(
    ledger, gap_engine, command, close_second, back, expected
):
    another_version(gap_engine)
    ledger.seen(0, "a")
    ledger.seen(0, "b", version="av-2")
    ledger.close(1)
    if close_second:
        ledger.close(1, Resolution.NOT_NOW, version="av-2")
    if back:
        ledger.seen(2, "c")
    _code, printed = command("--tenant-id", "t-1")
    (line,) = table(printed)[1:]
    assert line[6] == expected


def test_only_the_named_tenant_is_shown(ledger, gap_engine, command):
    seed(gap_engine, tenant_id="t-2")
    ledger.seen(0, "a")
    ledger.seen(0, "b", code="OTHER", version="av-t-2", tenant="t-2")
    ledger.seen(0, "c", code="NOBODY", version=None, tenant=None)
    _code, printed = command("--tenant-id", "t-1")
    assert [line[1] for line in table(printed)[1:]] == [CODE]
    assert "OTHER" not in printed.out and "NOBODY" not in printed.out


def test_a_cut_list_says_so_and_a_full_one_does_not(ledger, command):
    for number in range(3):
        ledger.seen(0, str(number), code=f"C{number}")
    code, printed = command("--tenant-id", "t-1", "--limit", "2")
    assert code == 0 and len(table(printed)) == 3
    assert "the list is cut" in printed.out and "--limit" in printed.out
    _code, printed = command("--tenant-id", "t-1", "--limit", "3")
    assert len(table(printed)) == 4 and "the list is cut" not in printed.out


def test_no_gap_is_said_plainly(command):
    code, printed = command("--tenant-id", "t-1")
    assert code == 0 and "no refusal or coverage gap" in printed.out


def test_an_unknown_tenant_is_an_error_not_an_empty_list(command):
    code, printed = command("--tenant-id", "nobody")
    assert code == 1 and "tenant" in printed.err and printed.out == ""


@pytest.mark.parametrize("arguments", [(), ("--tenant-id", " "), ("--tenant-id", "t-1", "--limit", "0"),
                                       ("--tenant-id", "t-1", "--limit", "x")])
def test_wrong_arguments_are_refused(command, arguments):
    assert command(*arguments)[0] == 2


def test_the_command_only_reads(ledger, gap_engine, command):
    ledger.seen(0, "a")
    statements = []
    sql_event.listen(gap_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    assert command("--tenant-id", "t-1")[0] == 0
    assert statements and all(text.lstrip().upper().startswith("SELECT") for text in statements)
