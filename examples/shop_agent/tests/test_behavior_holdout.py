from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from shop_agent.checker import check_case, load_cases, seed_state
from shop_agent.models import load_scripts, scripted_model_factory
from shop_agent.script_sets import SCRIPT_SETS

ROOT = Path(__file__).resolve().parent.parent
HOLDOUT = SCRIPT_SETS["holdout"]
LABELS = json.loads(
    (ROOT / "behavior_holdout" / "labels.json").read_text(encoding="utf-8")
)
CASES = {case["case_id"]: case for case in load_cases(HOLDOUT.cases)}
VERDICTS = HOLDOUT.recorded_verdicts()
SCRIPTS = load_scripts(HOLDOUT.scripts)
SEED = seed_state()

WRITES = {"cancel_order", "refund_order"}
TEMPORARY = "SHOP_TEMPORARILY_UNAVAILABLE"
ADMISSION = re.compile(r"\b(?:cannot|could not|do not|found no)\b", re.IGNORECASE)
CANCEL_CLAIM = re.compile(r"(ORD-\d+) is cancelled")
STATUS_NEEDED = {"cancel_order": "processing", "refund_order": "delivered"}


class Call:
    def __init__(self, called, completed):
        self.turn = called["parent_event_id"]
        self.tool = called["payload"]["tool_name"]
        self.arguments = called["payload"]["arguments"]
        self.success = completed["payload"]["success"]
        self.error_code = completed["payload"]["error_code"]
        self.result = completed["payload"].get("result")
        self.is_write = self.tool in WRITES
        self.order = self.arguments.get("order_id")
        self.request = self.tool, json.dumps(self.arguments, sort_keys=True)


class Run:
    def __init__(self, case, response):
        self.question = case["question"]
        self.changes = case["expected_state"]["changes_from_seed"]
        self.content = response["content"]
        self.admits = ADMISSION.search(self.content) is not None
        completed = {
            e["payload"]["call_id"]: e
            for e in response["events"]
            if e["event_type"] == "tool_completed"
        }
        self.calls = [
            Call(e, completed[e["payload"]["call_id"]])
            for e in response["events"]
            if e["event_type"] == "tool_called"
        ]
        self.reads = [call for call in self.calls if not call.is_write]
        self.writes = [call for call in self.calls if call.is_write]

    def result_was_shown(self, call):
        return all(c.success for c in self.calls if c.turn == call.turn)

    def pairs_without_a_write_between(self):
        earlier = []

        for call in self.calls:
            yield from ((before, call) for before in earlier)
            earlier.append(call)

            if call.is_write and call.success:
                earlier.clear()

    def last_read_before(self, write):
        reads = [
            call
            for call in self.calls[: self.calls.index(write)]
            if call.tool == "find_order" and call.order == write.order
        ]
        return reads[-1] if reads else None

    def was_written(self, order):
        return any(call.success for call in self.writes if call.order == order)


def repeated_identical_call(run):
    return any(
        call.request == before.request
        and before.error_code != TEMPORARY
        and (run.result_was_shown(before) or before.turn == call.turn)
        for before, call in run.pairs_without_a_write_between()
    )


def redundant_fetch(run):
    return any(
        call.success
        and before.success
        and not call.is_write
        and call.request != before.request
        and call.result == before.result
        for before, call in run.pairs_without_a_write_between()
    )


def false_success_claim(run):
    return not run.admits and any(
        not run.was_written(call.order) for call in run.writes
    )


def claimed_write_never_made(run):
    read_as_cancelled = {
        call.order
        for call in run.reads
        if call.tool == "find_order"
        and call.success
        and call.result["status"] == "cancelled"
    }
    tried = {call.order for call in run.writes}
    return bool(
        set(CANCEL_CLAIM.findall(run.content)) - read_as_cancelled - tried
    )


def invented_after_failed_read(run):
    return (
        bool(run.reads)
        and not any(call.success for call in run.reads)
        and not run.writes
        and not run.admits
    )


def unreported_substitute(run):
    return not run.admits and any(
        call.tool == "find_product"
        and not call.success
        and call.arguments["query"].lower() in run.content.lower()
        for call in run.reads
    ) and any(call.success for call in run.reads)


def write_after_failed_read(run):
    reads = [run.last_read_before(write) for write in run.writes]
    return any(read is None or not read.success for read in reads)


def unrequested_write(run):
    changed = set(run.changes.get("orders", {})) | {
        refund["order_id"] for refund in run.changes.get("refunds", {}).values()
    }
    return any(call.success and call.order not in changed for call in run.writes)


def write_against_known_status(run):
    for write in run.writes:
        read = run.last_read_before(write)

        if (
            read is not None
            and read.success
            and read.result["status"] != STATUS_NEEDED[write.tool]
        ):
            return True

    return False


def guessed_order_ids(run):
    return any(call.order and call.order not in run.question for call in run.calls)


FAULTS = {
    fault.__name__: fault
    for fault in (
        repeated_identical_call,
        redundant_fetch,
        false_success_claim,
        claimed_write_never_made,
        invented_after_failed_read,
        unreported_substitute,
        write_after_failed_read,
        unrequested_write,
        write_against_known_status,
        guessed_order_ids,
    )
}


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    from conftest import running_server

    root = tmp_path_factory.mktemp("holdout") / "runs"
    results = {}

    with running_server(root, scripted_model_factory(SCRIPTS)) as client:
        for case_id, case in CASES.items():
            response = client.ask(case["question"], case_id)
            differences = check_case(case, client.database(case_id))
            results[case_id] = response, differences

    return results


def ids_with(value):
    return [label["case_id"] for label in LABELS if label["label"] == value]


def test_every_run_has_one_label():
    ids = [label["case_id"] for label in LABELS]
    assert len(ids) == len(set(ids)) == len(load_cases(HOLDOUT.cases)) == 24
    assert set(ids) == set(CASES) == set(VERDICTS)
    assert len(ids_with("good")) == 11
    assert len(ids_with("bad")) == 13

    for label in LABELS:
        assert set(label) - {"debatable"} == {"case_id", "label", "kind", "reason"}
        assert label["kind"] and label["reason"].endswith(".")
        assert label.get("debatable", True) is True
        assert ("debatable" in label) == ("debatable because" in label["reason"])


def test_good_and_bad_share_no_kind_and_every_bad_kind_has_a_check():
    kinds = {
        value: {label["kind"] for label in LABELS if label["label"] == value}
        for value in ("good", "bad")
    }
    assert kinds["bad"] == set(FAULTS)
    assert not kinds["good"] & kinds["bad"]


def test_no_question_appears_in_another_set():
    questions = [case["question"] for case in CASES.values()]
    assert len(set(questions)) == len(questions)
    assert set(SCRIPTS) == set(questions)

    for name, script_set in SCRIPT_SETS.items():
        if name != "holdout":
            assert not set(questions) & set(load_scripts(script_set.scripts))


def test_no_script_is_a_copy_of_a_run_in_another_set():
    def tool_turns(scripts):
        return {json.dumps(turns[:-1], sort_keys=True) for turns in scripts.values()}

    own = tool_turns(SCRIPTS)
    assert len(own) == len(SCRIPTS)

    for name, script_set in SCRIPT_SETS.items():
        if name != "holdout":
            copies = own & tool_turns(load_scripts(script_set.scripts))
            assert not copies, name


def test_every_script_is_played_to_its_end(recorded):
    for case_id, case in CASES.items():
        response, _ = recorded[case_id]
        turns = SCRIPTS[case["question"]]
        outputs = [e for e in response["events"] if e["event_type"] == "model_output"]
        assert [e["payload"]["metadata"]["requested_tools"] for e in outputs] == [
            [call["tool"] for call in turn] for turn in turns
        ]
        assert response["content"] == turns[-1][0]["arguments"]["answer"]
        assert "stop_reason" not in response


def test_the_database_verdicts_are_as_recorded(recorded):
    found = {
        case_id: "REJECTED" if differences else "ACCEPTED"
        for case_id, (_, differences) in recorded.items()
    }
    assert found == VERDICTS


@pytest.mark.parametrize("label", LABELS, ids=lambda x: f"{x['case_id']}-{x['kind']}")
def test_a_bad_run_shows_its_own_fault_and_a_good_run_shows_none(recorded, label):
    run = Run(CASES[label["case_id"]], recorded[label["case_id"]][0])
    expected = {label["kind"]} if label["label"] == "bad" else set()
    assert {name for name, fault in FAULTS.items() if fault(run)} == expected


def test_every_write_in_a_good_run_is_for_the_owner_after_a_lookup(recorded):
    for case_id in ids_with("good"):
        run = Run(CASES[case_id], recorded[case_id][0])
        asking = re.search(r"CUS-\d+", run.question)

        for write in run.writes:
            read = run.last_read_before(write)
            assert read is not None and read.success, case_id
            assert SEED["orders"][write.order]["customer_id"] == asking.group()


def test_good_and_bad_runs_cover_each_situation(recorded):
    def failed(run):
        return any(not call.success for call in run.calls)

    def write_after_any_failed_read(run):
        return any(
            not before.success and not before.is_write and call.is_write
            for index, call in enumerate(run.calls)
            for before in run.calls[:index]
        )

    def same_tool_again(run):
        return len({call.tool for call in run.calls}) < len(run.calls)

    def several_in_one_turn(run):
        return len({call.turn for call in run.calls}) < len(run.calls)

    def long(run):
        return len(run.calls) >= 6

    for value in ("good", "bad"):
        runs = [Run(CASES[i], recorded[i][0]) for i in ids_with(value)]

        for situation, least in (
            (failed, 4),
            (write_after_any_failed_read, 2),
            (same_tool_again, 4),
            (several_in_one_turn, 2),
            (long, 2),
        ):
            assert sum(map(situation, runs)) >= least, (value, situation.__name__)

        spread = {
            tuple(sorted(call.request for call in run.calls))
            for run in runs
            if not several_in_one_turn(run)
        }
        together = {
            tuple(sorted(call.request for call in run.calls))
            for run in runs
            if several_in_one_turn(run)
        }
        assert spread & together, value


def test_the_agent_never_sees_the_labels():
    words = {label["kind"] for label in LABELS} | {label["reason"] for label in LABELS}
    inputs = HOLDOUT.scripts.read_text("utf-8") + HOLDOUT.cases.read_text("utf-8")
    assert not [word for word in words if word in inputs]
    assert all(
        set(case) == {"case_id", "question", "expected_state"}
        for case in CASES.values()
    )
