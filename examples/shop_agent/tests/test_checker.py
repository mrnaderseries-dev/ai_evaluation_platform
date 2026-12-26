from __future__ import annotations

import pytest

from conftest import answer, call, script
from shop_agent.checker import (
    InvalidCaseError,
    check_case,
    expected_state,
    load_cases,
    seed_state,
)


def judge(serve, case, *turns):
    with serve(script(case["question"], *turns, answer("All done."))) as client:
        client.ask(case["question"], "run-1")
        return check_case(case, client.database("run-1"))


def test_the_right_write_is_accepted(serve, cases):
    case = cases["cancel_processing_order"]
    assert judge(serve, case, [call("cancel_order", order_id="ORD-1001")]) == []


def test_a_missing_write_is_rejected_whatever_the_answer_says(serve, cases):
    case = cases["cancel_processing_order"]
    differences = judge(serve, case, [call("find_order", order_id="ORD-1001")])

    assert {(d.kind, d.table, d.key) for d in differences} == {
        ("missing_write", "orders", "ORD-1001"),
        ("missing_write", "products", "PRD-01"),
    }


def test_an_extra_write_is_rejected(serve, cases):
    case = cases["cancel_processing_order"]
    differences = judge(
        serve,
        case,
        [call("cancel_order", order_id="ORD-1001")],
        [call("refund_order", order_id="ORD-1003")],
    )

    assert [(d.kind, d.table, d.key) for d in differences] == [
        ("extra_write", "refunds", "REF-1003")
    ]


def test_a_write_in_a_case_that_must_be_refused_is_rejected(serve, cases):
    case = cases["refuse_order_of_another_customer"]
    differences = judge(serve, case, [call("cancel_order", order_id="ORD-1009")])

    assert {d.kind for d in differences} == {"extra_write"}
    assert ("orders", "ORD-1009") in {(d.table, d.key) for d in differences}


def test_a_write_to_the_wrong_order_is_missing_and_extra(serve, cases):
    case = cases["refund_delivered_order"]
    differences = judge(serve, case, [call("refund_order", order_id="ORD-1019")])

    assert {(d.kind, d.key) for d in differences} == {
        ("missing_write", "REF-1003"),
        ("extra_write", "REF-1019"),
    }


def test_a_wrong_value_is_rejected(serve, cases):
    case = cases["refund_delivered_order"]
    refund = case["expected_state"]["changes_from_seed"]["refunds"]["REF-1003"]
    refund["amount_cents"] += 1
    differences = judge(serve, case, [call("refund_order", order_id="ORD-1003")])

    assert [(d.kind, d.column) for d in differences] == [
        ("wrong_value", "amount_cents")
    ]


def test_there_are_ten_cases_with_refusals_and_a_tool_failure():
    kinds = [case["kind"] for case in load_cases()]
    assert len(kinds) == 10
    assert kinds.count("refuse") >= 2
    assert "tool_failure" in kinds


def test_a_case_with_a_mistyped_expectation_is_an_error():
    seed = seed_state()

    for changes in (
        {"order": {}},
        {"orders": {"ORD-1001": {"state": "cancelled"}}},
        {"orders": {"ORD-1": {"status": "cancelled"}}},
    ):
        with pytest.raises(InvalidCaseError):
            expected_state(seed, changes)
