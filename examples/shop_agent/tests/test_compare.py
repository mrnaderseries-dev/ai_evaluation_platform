from __future__ import annotations

import copy
import json
import sys

import pytest

from shop_agent import compare

SHA = {"v1": "1" * 64, "v2": "2" * 64}


def counts(answered, database, text, repeats=1):
    return {
        "repeats": repeats,
        "answered": answered,
        "database_passed": database,
        "text_passed": text,
        "debatable": False,
    }


def document(version, cases, *, missing=(), repeats=1, model="model-a"):
    return {
        "script_set": "hard",
        "repeats": repeats,
        "instructions": version and {"version": version, "sha256": SHA[version]},
        "cases": cases,
        "missing": [
            {"case": case, "repeat": repeat, "reason": reason}
            for case, repeat, reason in missing
        ],
        "runs": [
            {"case": case, "repeat": 1, "status": "ANSWERED", "model_ids": [model]}
            for case, value in cases.items()
            if value["answered"]
        ],
    }


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def start(first, second):
        paths = []

        for name, content in (("first.json", first), ("second.json", second)):
            path = tmp_path / name
            text = content if isinstance(content, str) else json.dumps(content)
            path.write_text(text, encoding="utf-8")
            paths.append(str(path))

        monkeypatch.setattr(sys, "argv", ["compare", *paths])

        try:
            code = compare.main()
        except SystemExit as stop:
            code = stop.code

        output = capsys.readouterr()
        return code, output.out, output.err

    return start


def lines(out, start):
    return [line for line in out.splitlines() if line.startswith(start)]


def test_each_case_shows_both_verdicts_of_both_versions(run):
    first = {"a": counts(1, 1, 0), "b": counts(1, 1, 1), "c": counts(1, 1, None)}
    second = {"a": counts(1, 1, 1), "b": counts(1, 0, 1), "c": counts(1, 1, None)}
    code, out, _ = run(document("v1", first), document("v2", second))
    assert code == 0
    assert "a database: v1 1 of 1 passed, v2 1 of 1 passed: SAME" in out
    assert "a text: v1 0 of 1 passed, v2 1 of 1 passed: BETTER" in out
    assert "b database: v1 1 of 1 passed, v2 0 of 1 passed: WORSE" in out
    assert "b text: v1 1 of 1 passed, v2 1 of 1 passed: SAME" in out
    assert "c text: v1 not declared, v2 not declared: NOT DECLARED" in out
    assert lines(out, "BETTER:") == ["BETTER: a text"]
    assert lines(out, "WORSE:") == ["WORSE: b database"]
    assert lines(out, "UNDECIDED:") == ["UNDECIDED: none"]
    assert lines(out, "MISSING:") == ["MISSING: none"]


def test_one_run_per_case_may_be_chance_and_there_are_no_percentages(run):
    cases = {"a": counts(1, 1, 1)}
    _, out, _ = run(document("v1", cases), document("v2", cases))
    assert "one run per case" in out.lower() and "chance" in out
    assert "%" not in out and "percent" not in out.lower()


def test_repeats_do_not_claim_one_run(run):
    cases = {"a": counts(3, 1, 1, 3)}
    _, out, _ = run(
        document("v1", cases, repeats=3), document("v2", cases, repeats=3)
    )
    assert "one run per case" not in out.lower()
    assert "3 runs per case" in out


def test_a_missing_run_is_listed_and_never_better_or_worse(run):
    first = {"a": counts(1, 0, 0), "b": counts(0, 0, None)}
    second = {"a": counts(0, 0, None), "b": counts(1, 1, 1)}
    code, out, _ = run(
        document("v1", first, missing=[("b", 1, "NOT_RUN")]),
        document("v2", second, missing=[("a", 1, "PROVIDER_FAILURE")]),
    )
    assert code == 0
    assert "a database: v1 0 of 1 passed, v2 no answer: UNDECIDED" in out
    assert "b text: v1 no answer, v2 1 of 1 passed: UNDECIDED" in out
    assert lines(out, "BETTER:") == ["BETTER: none"]
    assert lines(out, "WORSE:") == ["WORSE: none"]
    assert lines(out, "MISSING ") == [
        "MISSING v1 b run 1: NOT_RUN",
        "MISSING v2 a run 1: PROVIDER_FAILURE",
    ]


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ((3, 0), (2, 2), "BETTER"),
        ((3, 2), (2, 2), "UNDECIDED"),
        ((2, 2), (3, 0), "WORSE"),
        ((3, 2), (3, 3), "BETTER"),
        ((3, 2), (3, 2), "SAME"),
        ((2, 2), (2, 2), "UNDECIDED"),
    ],
)
def test_a_missing_repeat_counts_as_either_result(run, first, second, expected):
    documents = [
        document(
            version,
            {"a": counts(answered, passed, None, 3)},
            repeats=3,
            missing=[("a", 3, "NOT_RUN")] * (3 - answered),
        )
        for version, (answered, passed) in (("v1", first), ("v2", second))
    ]
    _, out, _ = run(*documents)
    (line,) = lines(out, "a database:")
    assert line.endswith(f": {expected}")


def test_a_case_in_only_one_file_is_missing_in_the_other(run):
    both = {"a": counts(1, 1, 1)}
    more = {**both, "z": counts(1, 1, 1)}
    _, out, _ = run(document("v1", both), document("v2", more))
    assert "MISSING v1 z: NOT_IN_FILE" in out
    assert "z database: v1 no answer, v2 1 of 1 passed: UNDECIDED" in out


def test_a_text_check_that_only_one_file_had_is_undecided(run):
    _, out, _ = run(
        document("v1", {"a": counts(1, 1, None)}),
        document("v2", {"a": counts(1, 1, 1)}),
    )
    assert "a text: v1 not declared, v2 1 of 1 passed: UNDECIDED" in out


def test_the_instructions_are_named_and_doubts_are_said(run):
    cases = {"a": counts(1, 1, 1)}
    _, out, _ = run(document("v1", cases), document("v2", cases))
    assert f"v1 sha256={SHA['v1']}" in out and f"v2 sha256={SHA['v2']}" in out
    assert "WARNING" not in out

    _, out, _ = run(document(None, cases), document("v2", cases))
    assert "WARNING" in out and "UNKNOWN" in out

    _, out, _ = run(document("v2", cases), document("v2", cases))
    assert "WARNING" in out and "same instructions" in out
    assert "a text: first 1 of 1 passed, second 1 of 1 passed: SAME" in out

    _, out, _ = run(document("v1", cases), document("v2", cases, model="model-b"))
    assert "WARNING" in out and "model-a" in out and "model-b" in out


def test_a_debatable_case_is_marked(run):
    cases = {"a": {**counts(1, 1, 1), "debatable": True}}
    _, out, _ = run(document("v1", cases), document("v2", cases))
    assert "a (debatable) text:" in out


def test_files_that_cannot_be_compared_are_refused(run):
    good = document("v1", {"a": counts(1, 1, 1)})
    other_set = {**copy.deepcopy(good), "script_set": "default"}
    other_repeats = {**copy.deepcopy(good), "repeats": 2}
    no_cases = {key: value for key, value in good.items() if key != "cases"}

    for second in (other_set, other_repeats, no_cases, "not json", "[]"):
        code, out, err = run(good, second)
        assert code == 2
        assert err
        assert "BETTER" not in out


def test_two_real_output_files_can_be_compared(tmp_path, monkeypatch, capsys):
    from shop_agent import evaluate

    paths = [str(tmp_path / f"{version}.json") for version in ("v1", "v2")]

    for version, path in zip(("v1", "v2"), paths):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "evaluate", "--runs-root", str(tmp_path / "runs"),
                "--instructions", version, "--output", path,
                "--cases", "refuse_order_of_another_customer", "unknown_order",
            ],
        )
        assert evaluate.main() == 0

    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["compare", *paths])
    assert compare.main() == 0
    out = capsys.readouterr().out
    assert "refuse_order_of_another_customer text: v1 1 of 1 passed, v2 1 of 1" in out
    assert "unknown_order text: v1 1 of 1 passed, v2 1 of 1 passed: SAME" in out
    assert "WARNING" not in out
