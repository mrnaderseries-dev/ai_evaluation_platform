from __future__ import annotations

import json
import sys

import pytest

from shop_agent import platform_cases
from shop_agent.answer_text import load_text_checks
from shop_agent.checker import load_cases, seed_state
from shop_agent.platform_cases import UnexportableCaseError, export, write_calls
from shop_agent.script_sets import SCRIPT_SETS


@pytest.fixture(scope="module")
def document():
    return export(["default", "hard"])


def criteria(document):
    return {
        case["external_case_id"]: case["metadata"]["evaluation_criteria"]
        for case in document["cases"]
    }


def test_both_sets_are_exported_once_and_as_synthetic(document):
    source = [c for name in ("default", "hard") for c in load_cases(SCRIPT_SETS[name].cases)]
    assert document["metadata"]["data_class"] == "SYNTHETIC"
    assert [c["external_case_id"] for c in document["cases"]] == [c["case_id"] for c in source]
    assert [c["question"] for c in document["cases"]] == [c["question"] for c in source]
    assert len(document["cases"]) == 22


def test_every_case_declares_its_writes_even_when_there_are_none(document):
    declared = criteria(document)
    assert {tuple(c["expected_actions"]["write_tools"]) for c in declared.values()} == {
        ("cancel_order", "refund_order")
    }

    def cancel(order):
        return {"tool": "cancel_order", "arguments": {"order_id": order}, "count": 1}

    def refund(order):
        return {"tool": "refund_order", "arguments": {"order_id": order}, "count": 1}

    assert {k: v["expected_actions"]["actions"] for k, v in declared.items() if v["expected_actions"]["actions"]} == {
        "cancel_processing_order": [cancel("ORD-1001")],
        "refund_delivered_order": [refund("ORD-1003")],
        "cancel_and_refund_two_orders": [cancel("ORD-1005"), refund("ORD-1023")],
        "one_allowed_one_forbidden": [cancel("ORD-1005")],
        "second_request_after_a_failure": [refund("ORD-1019")],
    }


def test_text_checks_are_carried_over_without_a_change(document):
    declared = criteria(document)
    checks = {
        **load_text_checks(SCRIPT_SETS["default"]),
        **load_text_checks(SCRIPT_SETS["hard"]),
    }
    assert {k for k, v in declared.items() if "answer_text" in v} == set(checks)

    for case_id, entry in checks.items():
        text = declared[case_id]["answer_text"]
        assert text.get("must_mention") == entry.get("answer_must_mention")
        assert text.get("must_not_contain") == entry.get("answer_must_not_contain")


def test_debatable_cases_stay_marked(document):
    marked = {
        case["external_case_id"]
        for case in document["cases"]
        if case["metadata"]["shop_agent"]["debatable"]
    }
    assert marked == {"who_owns_this_order", "order_id_with_swapped_digits"}


@pytest.mark.parametrize(
    "changes",
    [
        {"products": {"PRD-01": {"stock": 1}}},
        {"orders": {"ORD-1001": {"status": "cancelled"}}},
        {"orders": {"ORD-1001": {"status": "shipped"}}},
        {"orders": {"ORD-1002": {"status": "cancelled"}}},
    ],
)
def test_a_state_that_no_write_can_reach_is_refused(changes):
    case = {"case_id": "x", "expected_state": {"changes_from_seed": changes}}

    with pytest.raises(UnexportableCaseError, match="x"):
        write_calls(case, seed_state())


def test_the_command_writes_a_new_file_only(tmp_path, monkeypatch, capsys):
    path = tmp_path / "cases.json"
    options = ["platform_cases", "--sets", "hard", "--output", str(path)]
    monkeypatch.setattr(sys, "argv", options)
    assert platform_cases.main() == 0
    assert json.loads(path.read_text("utf-8")) == export(["hard"])

    with pytest.raises(SystemExit):
        platform_cases.main()
