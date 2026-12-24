from __future__ import annotations

import json

import pytest

from tools.demo.run import AGENT_LABEL, FAKE_LABEL, REPO_ROOT, main, run_demo

SMALL = {"seed_value": 7, "per_level": 6}
SCENARIOS = {
    "A": {"2.0.0", "3.0.0", "4.0.0"},
    "B": {"2.0.0", "3.0.0", "4.0.0"},
    "C": {"2.0.0", "3.0.0", "4.0.0"},
    "D": {"2.0.0", "3.0.0", "4.0.0"},
    "E": {"2.0.0", "3.0.0", "4.0.0"},
    "F": {"2.0.0", "3.0.0", "4.0.0"},
    "G": {"4.0.0"},
    "H": {"2.0.0"},
}


@pytest.fixture(scope="module")
def two_runs(tmp_path_factory):
    first = tmp_path_factory.mktemp("demo-first")
    second = tmp_path_factory.mktemp("demo-second")
    return (first, run_demo(first, **SMALL)), (second, run_demo(second, **SMALL))


def test_the_demo_is_reproducible_on_a_small_seed(two_runs):
    (first, results_first), (second, results_second) = two_runs

    assert results_first == results_second
    assert (first / "results.json").read_bytes() == (second / "results.json").read_bytes()
    assert (first / "results.md").read_bytes() == (second / "results.md").read_bytes()
    assert json.loads((first / "results.json").read_text(encoding="utf-8")) == results_first


def test_the_demo_covers_every_scenario_and_writes_the_details_of_each(two_runs):
    (first, results), _second = two_runs

    seen: dict[str, set[str]] = {}
    for row in results["results"]:
        seen.setdefault(row["scenario"], set()).add(row["version"])
        assert (first / "details" / f"{row['scenario']}_{row['version']}.json").is_file()
    assert seen == SCENARIOS


def test_the_output_labels_the_judge_as_fake_and_no_model_is_called(two_runs):
    (first, results), _second = two_runs

    assert results["judge"] == FAKE_LABEL and "FAKE" in FAKE_LABEL
    assert results["agent"] == AGENT_LABEL
    assert FAKE_LABEL in (first / "results.md").read_text(encoding="utf-8")


def test_the_structural_outcomes_hold_on_the_small_seed(two_runs):
    (_first, results), _second = two_runs
    row = {(r["scenario"], r["version"]): r for r in results["results"]}

    assert row[("A", "3.0.0")]["rule_id"] == row[("A", "4.0.0")]["rule_id"] == "metric_comparison_unmeasurable"
    assert row[("F", "4.0.0")]["rule_id"] == "dataset_not_fully_classified"
    assert row[("G", "4.0.0")]["external_label_set_accepted"] is False
    assert row[("G", "4.0.0")]["registry_resolution"]["validated"] is False
    assert "EXTERNAL_ANNOTATION_RULES_UNVERIFIABLE" in row[("G", "4.0.0")]["external_evidence_findings"]
    assert row[("H", "2.0.0")]["unvalidated_judge_metrics"]


def test_an_output_inside_the_repository_is_refused(capsys):
    assert main(["--output", str(REPO_ROOT / "demo-output"), "--per-level", "1"]) == 2
    assert "outside the repository" in capsys.readouterr().err
    assert not (REPO_ROOT / "demo-output").exists()
