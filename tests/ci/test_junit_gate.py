"""Tests for the JUnit-based CI gate.

Every scenario is driven through ``main()`` with a synthetic JUnit report, so
the gate's verdicts are proven without pytest, without a broker and without a
database. The XML shapes used here mirror what pytest 9 writes:

    <testcase classname="tests.integration.test_x.TestY" name="test_z">
      <skipped type="pytest.skip" message="..."/>
    </testcase>

and a collection failure is a classname-less testcase carrying ``<error>``.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from tools.ci import junit_gate
from tools.ci.required_tests import REQUIRED_KAFKA_TESTS

KAFKA_MODULE = "tests/integration/test_real_kafka_integration.py"
POSTGRES_MODULE = "tests/integration/test_postgres_pipeline.py"


def write_report(
    path: Path,
    cases: list[tuple[str, str]],
    *,
    collection_error: str | None = None,
) -> Path:
    """Write a JUnit report for ``(node_id, outcome)`` pairs."""
    suites = ET.Element("testsuites", name="pytest tests")
    suite = ET.SubElement(
        suites,
        "testsuite",
        name="pytest",
        errors="0",
        failures="0",
        skipped="0",
        tests=str(len(cases)),
    )

    for node_id, outcome in cases:
        module, *rest = node_id.split("::")
        classname = ".".join([module[: -len(".py")].replace("/", "."), *rest[:-1]])
        case = ET.SubElement(
            suite, "testcase", classname=classname, name=rest[-1], time="0.01"
        )

        if outcome == "skipped":
            ET.SubElement(
                case,
                "skipped",
                type="pytest.skip",
                message="confluent-kafka is not installed",
            )
        elif outcome == "failed":
            ET.SubElement(case, "failure", message="assertion failed")
        elif outcome == "error":
            ET.SubElement(case, "error", message="boom")
        elif outcome != "passed":
            raise ValueError(f"unknown outcome {outcome!r}")

    if collection_error:
        case = ET.SubElement(
            suite, "testcase", classname="", name=collection_error, time="0"
        )
        ET.SubElement(case, "error", message="collection failure")

    ET.ElementTree(suites).write(path, encoding="utf-8", xml_declaration=True)
    return path


def all_required_passing() -> list[tuple[str, str]]:
    return [(node_id, "passed") for node_id in REQUIRED_KAFKA_TESTS]


def run_gate(path: Path, *extra: str, require: tuple[str, ...] = ("kafka",)) -> int:
    argv = ["--junit", str(path)]

    for requirement in require:
        argv.extend(["--require", requirement])

    argv.extend(extra)
    return junit_gate.main(argv)


class TestHappyPath:
    def test_every_required_test_passing_is_accepted(self, tmp_path, capsys):
        path = write_report(tmp_path / "report.xml", all_required_passing())

        assert run_gate(path, require=("kafka", "postgres")) == 0
        assert "All requirements met." in capsys.readouterr().out

    def test_each_required_test_is_reported_with_its_status(self, tmp_path, capsys):
        path = write_report(tmp_path / "report.xml", all_required_passing())

        run_gate(path)

        out = capsys.readouterr().out
        for node_id in REQUIRED_KAFKA_TESTS:
            assert node_id in out


class TestRequiredTestFailures:
    def test_a_skipped_required_test_fails_the_gate(self, tmp_path, capsys):
        cases = all_required_passing()
        cases[0] = (cases[0][0], "skipped")
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path) == 1
        out = capsys.readouterr().out
        assert "SKIPPED" in out
        assert REQUIRED_KAFKA_TESTS[0] in out

    def test_a_skip_with_a_neutral_reason_still_fails(self, tmp_path):
        # The old grep gate missed this: no "Kafka" or "confluent" in the text.
        suites = ET.Element("testsuites")
        suite = ET.SubElement(suites, "testsuite", name="pytest", tests="6")
        module, *rest = REQUIRED_KAFKA_TESTS[0].split("::")
        case = ET.SubElement(
            suite,
            "testcase",
            classname=".".join([module[: -len(".py")].replace("/", "."), *rest[:-1]]),
            name=rest[-1],
        )
        ET.SubElement(case, "skipped", message="no message bus reachable")
        path = tmp_path / "neutral.xml"
        ET.ElementTree(suites).write(path, encoding="utf-8", xml_declaration=True)

        assert run_gate(path) == 1

    def test_a_failed_required_test_fails_the_gate(self, tmp_path, capsys):
        cases = all_required_passing()
        cases[1] = (cases[1][0], "failed")
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path) == 1
        assert "FAILED" in capsys.readouterr().out

    def test_an_errored_required_test_fails_the_gate(self, tmp_path):
        cases = all_required_passing()
        cases[2] = (cases[2][0], "error")
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path) == 1

    def test_a_missing_required_test_fails_the_gate(self, tmp_path, capsys):
        path = write_report(tmp_path / "report.xml", all_required_passing()[1:])

        assert run_gate(path) == 1
        out = capsys.readouterr().out
        assert "MISSING" in out
        assert REQUIRED_KAFKA_TESTS[0] in out

    def test_a_deselected_required_test_is_indistinguishable_from_missing(self, tmp_path, capsys):
        # Deselection removes the testcase from the report entirely; the
        # explicit required list is what makes that detectable at all.
        path = write_report(tmp_path / "report.xml", all_required_passing()[:-1])

        assert run_gate(path) == 1
        assert "MISSING" in capsys.readouterr().out

    def test_a_renamed_required_test_fails_as_missing(self, tmp_path):
        cases = all_required_passing()
        renamed = REQUIRED_KAFKA_TESTS[3].rsplit("::", 1)[0] + "::test_dlq_renamed"
        cases[3] = (renamed, "passed")
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path) == 1


class TestExtras:
    def test_an_extra_test_in_a_required_module_is_reported_not_fatal(self, tmp_path, capsys):
        cases = all_required_passing() + [
            (f"{KAFKA_MODULE}::TestZ_New::test_something_new", "passed")
        ]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path) == 0
        assert "EXTRA" in capsys.readouterr().out

    def test_an_extra_test_fails_when_strictness_is_requested(self, tmp_path):
        cases = all_required_passing() + [
            (f"{KAFKA_MODULE}::TestZ_New::test_something_new", "passed")
        ]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path, "--strict-extras") == 1

    def test_the_strict_failure_names_the_manifest_to_edit(self, tmp_path, capsys):
        cases = all_required_passing() + [
            (f"{KAFKA_MODULE}::TestZ_New::test_something_new", "passed")
        ]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path, "--strict-extras") == 1

        out = capsys.readouterr().out
        assert "tools/ci/required_tests.py" in out
        assert "TestZ_New::test_something_new" in out

    def test_strict_extras_never_polices_other_modules(self, tmp_path):
        # The policy is scoped to the modules that hold required tests; an
        # unrelated suite must not have to be registered anywhere.
        cases = all_required_passing() + [
            ("tests/unit/test_unrelated.py::test_x", "passed")
        ]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path, "--strict-extras") == 0

    def test_a_skipped_extra_fails_under_strict_extras(self, tmp_path):
        cases = all_required_passing() + [
            (f"{KAFKA_MODULE}::TestZ_New::test_something_new", "skipped")
        ]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path, "--strict-extras") == 1


class TestDuplicateNodeIds:
    def test_a_duplicated_required_test_fails_the_gate(self, tmp_path, capsys):
        cases = all_required_passing() + [all_required_passing()[0]]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path) == 1

        out = capsys.readouterr().out
        assert "DUPLICATE" in out
        assert REQUIRED_KAFKA_TESTS[0] in out

    def test_a_duplicated_unrelated_test_also_fails(self, tmp_path):
        # A report that lists one test twice is malformed wherever it happens;
        # first-occurrence-wins would hide a contradictory outcome.
        node = "tests/unit/test_unrelated.py::test_x"
        cases = all_required_passing() + [(node, "passed"), (node, "failed")]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path) == 1

    def test_a_duplicated_test_is_not_double_counted_in_the_status_list(
        self, tmp_path, capsys
    ):
        cases = all_required_passing() + [all_required_passing()[1]]
        path = write_report(tmp_path / "report.xml", cases)

        run_gate(path)

        out = capsys.readouterr().out
        # The id appears once as a status line; every other occurrence comes
        # from the DUPLICATE problem (printed once for humans and once as a
        # GitHub `::error::` annotation), so the status table stays one row per
        # required test.
        assert out.count(f"PASSED   {REQUIRED_KAFKA_TESTS[1]}") == 1
        assert "DUPLICATE" in out


class TestUnusableReports:
    def test_an_empty_report_file_fails(self, tmp_path, capsys):
        path = tmp_path / "empty.xml"
        path.write_text("", encoding="utf-8")

        assert run_gate(path) == 1
        assert "empty" in capsys.readouterr().out.lower()

    def test_a_malformed_report_fails(self, tmp_path, capsys):
        path = tmp_path / "broken.xml"
        path.write_text("<testsuites><testsuite", encoding="utf-8")

        assert run_gate(path) == 1
        assert "not valid XML" in capsys.readouterr().out

    def test_a_missing_report_fails(self, tmp_path, capsys):
        assert run_gate(tmp_path / "absent.xml") == 1
        assert "does not exist" in capsys.readouterr().out

    def test_a_collection_error_fails_the_gate(self, tmp_path, capsys):
        path = write_report(
            tmp_path / "report.xml",
            all_required_passing(),
            collection_error="tests/integration/test_other.py",
        )

        assert run_gate(path) == 1
        assert "COLLECTION ERROR" in capsys.readouterr().out

    def test_a_report_with_no_cases_fails(self, tmp_path, capsys):
        suites = ET.Element("testsuites")
        ET.SubElement(suites, "testsuite", name="pytest", tests="0")
        path = tmp_path / "none.xml"
        ET.ElementTree(suites).write(path, encoding="utf-8", xml_declaration=True)

        assert run_gate(path) == 1
        assert "EMPTY REPORT" in capsys.readouterr().out


class TestPostgresPolicy:
    def test_a_skip_in_a_postgres_file_fails_when_postgres_is_required(
        self, tmp_path, capsys
    ):
        cases = all_required_passing() + [
            (f"{POSTGRES_MODULE}::test_pipeline", "skipped")
        ]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path, require=("kafka", "postgres")) == 1
        assert POSTGRES_MODULE in capsys.readouterr().out

    def test_the_same_skip_is_ignored_when_only_kafka_is_required(self, tmp_path):
        cases = all_required_passing() + [
            (f"{POSTGRES_MODULE}::test_pipeline", "skipped")
        ]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path, require=("kafka",)) == 0

    def test_an_unrelated_skip_is_never_a_failure(self, tmp_path):
        cases = all_required_passing() + [
            ("tests/unit/test_unrelated.py::test_optional", "skipped")
        ]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path, require=("kafka", "postgres")) == 0

    def test_a_failed_postgres_test_is_not_treated_as_a_skip_policy_problem(
        self, tmp_path
    ):
        cases = all_required_passing() + [
            (f"{POSTGRES_MODULE}::test_pipeline", "failed")
        ]
        path = write_report(tmp_path / "report.xml", cases)

        assert run_gate(path, require=("kafka", "postgres")) == 0


class TestUsage:
    def test_no_requirement_is_a_usage_error(self, tmp_path):
        path = write_report(tmp_path / "report.xml", all_required_passing())

        with pytest.raises(SystemExit) as excinfo:
            junit_gate.main(["--junit", str(path)])

        assert excinfo.value.code == 2

    def test_a_missing_junit_argument_is_a_usage_error(self):
        with pytest.raises(SystemExit) as excinfo:
            junit_gate.main(["--require", "kafka"])

        assert excinfo.value.code == 2


class TestNodeIdReconstruction:
    def test_node_ids_match_the_required_manifest(self):
        # Exactly what pytest writes for the real module, per its JUnit output.
        classname = "tests.integration.test_real_kafka_integration.TestA_NormalPath"
        name = "test_publish_and_consume_round_trip"

        assert (
            junit_gate.node_id_from(classname, name) == REQUIRED_KAFKA_TESTS[0]
        )

    def test_a_class_less_test_reconstructs_to_a_module_node_id(self):
        assert (
            junit_gate.node_id_from("tests.unit.test_thing", "test_x")
            == "tests/unit/test_thing.py::test_x"
        )
