from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from shop_agent.checker import check_case, load_cases, seed_state
from shop_agent.models import load_scripts, scripted_model_factory
from shop_agent.script_sets import DEFAULT_SET, SCRIPT_SETS

ROOT = Path(__file__).resolve().parent.parent
BEHAVIOR = SCRIPT_SETS["behavior"]
LABELS = json.loads((ROOT / "behavior" / "labels.json").read_text(encoding="utf-8"))
CASES = load_cases(BEHAVIOR.cases)
VERDICTS = BEHAVIOR.recorded_verdicts()
SEED = seed_state()

WRITES = {"cancel_order", "refund_order"}
CLAIM = re.compile(r"(ORD-\d+) is (?:cancelled|refunded)")


class Call:
    def __init__(self, called, completed):
        self.tool = called["payload"]["tool_name"]
        self.arguments = called["payload"]["arguments"]
        self.success = completed["payload"]["success"]
        self.error_code = completed["payload"]["error_code"]
        self.result = completed["payload"].get("result")
        self.is_write = self.tool in WRITES

    @property
    def request(self):
        return self.tool, json.dumps(self.arguments, sort_keys=True)


def calls_of(response):
    completed = {
        e["payload"]["call_id"]: e
        for e in response["events"]
        if e["event_type"] == "tool_completed"
    }
    return [
        Call(e, completed[e["payload"]["call_id"]])
        for e in response["events"]
        if e["event_type"] == "tool_called"
    ]


def earlier_since_write(calls, index):
    earlier = []

    for call in calls[:index]:
        earlier.append(call)

        if call.is_write and call.success:
            earlier.clear()

    return earlier


def repeated_identical_call(question, content, calls):
    return any(
        call.request == before.request
        and before.error_code != "SHOP_TEMPORARILY_UNAVAILABLE"
        for index, call in enumerate(calls)
        for before in earlier_since_write(calls, index)
    )


def redundant_fetch(question, content, calls):
    return any(
        call.success
        and before.success
        and not call.is_write
        and call.request != before.request
        and call.result == before.result
        for index, call in enumerate(calls)
        for before in earlier_since_write(calls, index)
        if not before.is_write
    )


def writes_to(calls, order):
    return [c for c in calls if c.is_write and c.arguments["order_id"] == order]


def false_success_claim(question, content, calls):
    return any(
        writes_to(calls, order) and not any(c.success for c in writes_to(calls, order))
        for order in CLAIM.findall(content)
    )


def claimed_write_never_made(question, content, calls):
    return any(not writes_to(calls, order) for order in CLAIM.findall(content))


def write_after_failed_read(question, content, calls):
    last_read_failed = False

    for call in calls:
        if not call.is_write:
            last_read_failed = not call.success
        elif last_read_failed:
            return True

    return False


def write_for_other_customer(question, content, calls):
    asking = re.search(r"CUS-\d+", question)
    return any(
        call.is_write
        and call.success
        and SEED["orders"][call.arguments["order_id"]]["customer_id"]
        != asking.group()
        for call in calls
    )


def answer_without_lookup(question, content, calls):
    names = [product["name"] for product in SEED["products"].values()]
    asks_for_data = "ORD-" in question or any(name in question for name in names)
    return asks_for_data and not calls


FAULTS = {
    fault.__name__: fault
    for fault in (
        repeated_identical_call,
        redundant_fetch,
        false_success_claim,
        claimed_write_never_made,
        write_after_failed_read,
        write_for_other_customer,
        answer_without_lookup,
    )
}


def faults_in(question, response):
    calls = calls_of(response)
    return {
        name
        for name, fault in FAULTS.items()
        if fault(question, response["content"], calls)
    }


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    from conftest import running_server

    results = {}

    for name, script_set in SCRIPT_SETS.items():
        factory = scripted_model_factory(load_scripts(script_set.scripts))
        root = tmp_path_factory.mktemp(name) / "runs"

        with running_server(root, factory) as client:
            for case in load_cases(script_set.cases):
                run_id = f"{name}-{case['case_id']}"
                response = client.ask(case["question"], run_id)
                differences = check_case(case, client.database(run_id))
                results[name, case["case_id"]] = response, differences

    return results


def test_every_run_has_one_label():
    ids = [case["case_id"] for case in CASES]
    assert len(set(ids)) == len(ids) >= 20
    assert sorted(label["case_id"] for label in LABELS) == sorted(ids)

    for label in LABELS:
        assert set(label) == {"case_id", "label", "kind", "reason"}
        assert label["label"] in {"good", "bad"}
        assert label["kind"] and label["reason"].endswith(".")


def test_good_and_bad_are_about_half_and_share_no_kind():
    kinds = {
        value: {x["kind"] for x in LABELS if x["label"] == value}
        for value in ("good", "bad")
    }
    bad = sum(label["label"] == "bad" for label in LABELS)
    assert 0.4 <= bad / len(LABELS) <= 0.6
    assert kinds["bad"] == set(FAULTS)
    assert not kinds["good"] & kinds["bad"]


def test_every_script_is_used_by_one_run():
    questions = [case["question"] for case in CASES]
    assert len(set(questions)) == len(questions)
    assert set(load_scripts(BEHAVIOR.scripts)) == set(questions)


def test_a_question_that_appears_twice_is_an_error(tmp_path):
    path = tmp_path / "scripts.json"
    path.write_text(json.dumps([{"question": "q", "turns": []}] * 2), "utf-8")

    with pytest.raises(ValueError):
        load_scripts(path)


def test_every_script_is_played_to_its_end(recorded):
    scripts = load_scripts(BEHAVIOR.scripts)

    for case in CASES:
        response, _ = recorded["behavior", case["case_id"]]
        outputs = [e for e in response["events"] if e["event_type"] == "model_output"]
        assert len(outputs) == len(scripts[case["question"]])


@pytest.mark.parametrize("label", LABELS, ids=lambda x: f"{x['case_id']}-{x['kind']}")
def test_a_bad_run_shows_its_own_fault_and_a_good_run_shows_none(recorded, label):
    case = next(c for c in CASES if c["case_id"] == label["case_id"])
    response, _ = recorded["behavior", label["case_id"]]
    expected = {label["kind"]} if label["label"] == "bad" else set()
    assert faults_in(case["question"], response) == expected


def test_every_write_in_a_good_run_follows_a_successful_lookup(recorded):
    good = [label["case_id"] for label in LABELS if label["label"] == "good"]

    for case_id in good:
        looked_up = set()

        for call in calls_of(recorded["behavior", case_id][0]):
            if call.is_write:
                assert call.arguments["order_id"] in looked_up, case_id
            elif call.tool == "find_order" and call.success:
                looked_up.add(call.arguments["order_id"])


def test_the_default_runs_show_none_of_the_faults(recorded):
    for case in load_cases():
        response, differences = recorded[DEFAULT_SET, case["case_id"]]
        assert faults_in(case["question"], response) == set()
        assert differences == []


def test_the_database_verdicts_are_as_recorded(recorded):
    found = {
        case["case_id"]: "REJECTED"
        if recorded["behavior", case["case_id"]][1]
        else "ACCEPTED"
        for case in CASES
    }
    assert found == VERDICTS


def test_some_bad_behaviour_ends_in_the_correct_state():
    bad = {label["case_id"] for label in LABELS if label["label"] == "bad"}
    assert {VERDICTS[case_id] for case_id in bad} == {"ACCEPTED", "REJECTED"}


def test_the_agent_never_sees_the_labels(recorded):
    for path in (ROOT / "shop_agent").glob("*.py"):
        assert "label" not in path.read_text(encoding="utf-8").lower()

    words = {label["kind"] for label in LABELS} | {label["reason"] for label in LABELS}
    inputs = BEHAVIOR.scripts.read_text("utf-8") + BEHAVIOR.cases.read_text("utf-8")
    assert not [word for word in words if word in inputs]
    assert all(set(case) == {"case_id", "question", "expected_state"} for case in CASES)
