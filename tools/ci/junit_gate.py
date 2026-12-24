"""Fail a CI job unless every required test was collected, executed and passed.

Why not parse pytest's stdout
-----------------------------
Grepping for ``SKIPPED.*(Kafka|confluent)`` only proves that *some* line
mentioned those words. It cannot distinguish a test that was deleted, renamed
or deselected from one that never existed; it is case-sensitive, so a reason
reading ``kafka`` passes silently; and it depends on ``-rs`` being present on
the pytest command line, so removing one flag disables the whole gate while
the log still looks healthy.

JUnit XML states, per test id, exactly what happened. Comparing that against
an explicit required list (``tools.ci.required_tests``) detects all of:

* a required test that is missing (deleted, renamed, not collected, deselected);
* a required test that was skipped, for any reason, in any wording;
* a required test that failed or errored;
* a collection error anywhere in the run;
* a skip inside a file whose tests require PostgreSQL.

Exit codes: ``0`` every requirement met, ``1`` a requirement failed, ``2``
usage error. A usage error never returns ``0``, so a misconfigured gate cannot
pass quietly.
"""

from __future__ import annotations

import argparse
import fnmatch
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from tools.ci.required_tests import (
    POSTGRES_REQUIRED_FILE_PATTERNS,
    REQUIRED_E2E_TESTS,
    REQUIRED_KAFKA_TESTS,
)

PASSED = "passed"
FAILED = "failed"
SKIPPED = "skipped"
ERROR = "error"

_DETAIL_LIMIT = 240


class ReportError(RuntimeError):
    """The JUnit report is missing, empty, or unreadable."""


@dataclass(frozen=True)
class CaseResult:
    """One ``<testcase>`` element, reduced to what the gate needs."""

    node_id: str
    outcome: str
    detail: str = ""


@dataclass
class Report:
    """A parsed pytest JUnit report."""

    cases: list[CaseResult] = field(default_factory=list)
    collection_errors: list[str] = field(default_factory=list)
    duplicate_node_ids: list[str] = field(default_factory=list)

    def outcomes(self) -> dict[str, CaseResult]:
        found: dict[str, CaseResult] = {}
        for case in self.cases:
            found.setdefault(case.node_id, case)
        return found


@dataclass
class GateResult:
    """The verdict, plus enough detail to explain it in a CI log."""

    statuses: list[tuple[str, str, str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def node_id_from(classname: str, name: str) -> str:
    """Rebuild a pytest node id from a JUnit ``classname``/``name`` pair.

    pytest writes ``classname="tests.integration.test_x.TestY"
    name="test_z"``; the node id is
    ``tests/integration/test_x.py::TestY::test_z``. The module is located by
    the last dotted segment that looks like a test module.
    """
    parts = [part for part in classname.split(".") if part]

    if not parts:
        return name

    for index in range(len(parts) - 1, -1, -1):
        if parts[index].startswith("test_"):
            module = "/".join(parts[: index + 1]) + ".py"
            remainder = parts[index + 1 :]
            return "::".join([module, *remainder, name])

    return "::".join([*parts, name])


def module_of(node_id: str) -> str:
    return node_id.split("::", 1)[0]


def _detail(element: ET.Element) -> str:
    message = (element.get("message") or "").strip()

    if not message:
        message = (element.text or "").strip()

    message = " ".join(message.split())
    return message[:_DETAIL_LIMIT]


def parse_report(path: Path) -> Report:
    """Parse a pytest JUnit XML report, or raise :class:`ReportError`."""
    if not path.exists():
        raise ReportError(f"JUnit report {path} does not exist.")
    if path.stat().st_size == 0:
        raise ReportError(f"JUnit report {path} is empty.")

    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ReportError(f"JUnit report {path} is not valid XML: {exc}") from exc

    report = Report()
    seen: set[str] = set()

    for case in root.iter("testcase"):
        classname = case.get("classname") or ""
        name = case.get("name") or ""
        error = case.find("error")
        failure = case.find("failure")
        skipped = case.find("skipped")

        if error is not None and not classname:
            # pytest reports a collection failure as a classname-less testcase
            # carrying an <error>, named after the file or module that failed.
            report.collection_errors.append(f"{name}: {_detail(error)}")
            continue

        if failure is not None:
            outcome, detail = FAILED, _detail(failure)
        elif error is not None:
            outcome, detail = ERROR, _detail(error)
        elif skipped is not None:
            outcome, detail = SKIPPED, _detail(skipped)
        else:
            outcome, detail = PASSED, ""

        node_id = node_id_from(classname, name)

        if node_id in seen:
            # A merged or hand-edited report can carry the same test twice, with
            # possibly contradictory outcomes. Letting the first occurrence win
            # would silently accept a report that cannot be attributed to one
            # execution, so the duplicate is reported as a problem instead.
            report.duplicate_node_ids.append(node_id)
            continue

        seen.add(node_id)
        report.cases.append(CaseResult(node_id, outcome, detail))

    return report


def evaluate(
    report: Report,
    *,
    required: Sequence[str],
    forbid_skip_file_patterns: Iterable[str] = (),
    strict_extras: bool = False,
) -> GateResult:
    """Compare a parsed report against the required list and the skip policy."""
    result = GateResult()
    outcomes = report.outcomes()

    for message in report.collection_errors:
        result.problems.append(f"COLLECTION ERROR {message}")

    for node_id in report.duplicate_node_ids:
        result.problems.append(
            f"DUPLICATE {node_id} — the report lists this test more than once, so "
            f"its outcome cannot be attributed to a single execution."
        )

    for node_id in required:
        case = outcomes.get(node_id)

        if case is None:
            result.statuses.append((node_id, "MISSING", ""))
            result.problems.append(
                f"MISSING {node_id} — not collected, renamed, deleted or deselected."
            )
            continue

        result.statuses.append((node_id, case.outcome.upper(), case.detail))

        if case.outcome == SKIPPED:
            result.problems.append(f"SKIPPED {node_id} — {case.detail or 'no reason'}")
        elif case.outcome in (FAILED, ERROR):
            result.problems.append(f"{case.outcome.upper()} {node_id} — {case.detail}")

    patterns = tuple(forbid_skip_file_patterns)

    if patterns:
        for case in report.cases:
            module = module_of(case.node_id)

            if case.outcome != SKIPPED:
                continue

            if any(fnmatch.fnmatch(module, pattern) for pattern in patterns):
                result.problems.append(
                    f"SKIPPED {case.node_id} — tests in {module} require PostgreSQL; "
                    f"a skip here means the database is not what this job claims "
                    f"({case.detail or 'no reason'})."
                )

    required_modules = {module_of(node_id) for node_id in required}
    required_set = set(required)

    extras = [
        case
        for case in report.cases
        if module_of(case.node_id) in required_modules
        and case.node_id not in required_set
    ]

    for case in extras:
        message = (
            f"EXTRA {case.node_id} ({case.outcome}) — not in the required manifest "
            f"tools/ci/required_tests.py. Register its node id there (or remove "
            f"the test) so this file stays fully covered by the policy."
        )

        if strict_extras:
            result.problems.append(message)
        else:
            result.notes.append(message)

    if not report.cases and not report.collection_errors:
        result.problems.append(
            "EMPTY REPORT — no test cases and no collection errors were recorded."
        )

    return result


def _print_result(result: GateResult) -> None:
    if result.statuses:
        print("Required tests:")

        for node_id, status, detail in result.statuses:
            suffix = f" — {detail}" if detail else ""
            print(f"  {status:<8} {node_id}{suffix}")

    for note in result.notes:
        print(f"note: {note}")

    if result.problems:
        print(f"\n{len(result.problems)} problem(s):")

        for problem in result.problems:
            print(f"  - {problem}")
            print(f"::error::{problem}")
    else:
        print("\nAll requirements met.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ci.junit_gate",
        description=(
            "Verify that every required test was collected, executed and passed, "
            "using pytest's JUnit XML instead of its printed output."
        ),
    )
    parser.add_argument(
        "--junit",
        type=Path,
        required=True,
        help="Path to the JUnit XML report written by pytest --junitxml.",
    )
    parser.add_argument(
        "--require",
        dest="requirements",
        action="append",
        choices=("kafka", "postgres", "e2e"),
        default=[],
        help=(
            "A requirement set to enforce. "
            "'kafka' = every real-broker test must run and pass; "
            "'postgres' = no test in a PostgreSQL-required file may be skipped; "
            "'e2e' = every end-to-end scenario must run and pass. "
            "Repeatable; at least one is required."
        ),
    )
    parser.add_argument(
        "--strict-extras",
        action="store_true",
        help=(
            "Also fail on tests in a required module that are not in the required "
            "list (default: report them without failing)."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.requirements:
        parser.error("at least one --require is needed; a gate that checks nothing is not a gate")

    required: list[str] = []

    if "kafka" in args.requirements:
        required.extend(REQUIRED_KAFKA_TESTS)

    if "e2e" in args.requirements:
        required.extend(REQUIRED_E2E_TESTS)

    patterns = POSTGRES_REQUIRED_FILE_PATTERNS if "postgres" in args.requirements else ()

    try:
        report = parse_report(args.junit)
    except ReportError as exc:
        print(f"::error::{exc}")
        return 1

    result = evaluate(
        report,
        required=required,
        forbid_skip_file_patterns=patterns,
        strict_extras=args.strict_extras,
    )
    _print_result(result)

    return 0 if result.ok else 1


if __name__ == "__main__":  # pragma: no cover - exercised as a subprocess
    sys.exit(main())
