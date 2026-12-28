from __future__ import annotations

import copy
import json
import shutil
import sys
from pathlib import Path

import pytest

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.domain import EvaluationStatus
from ai_eval_platform.evaluation.evaluators.answer_text import AnswerTextEvaluator
from ai_eval_platform.evaluation.evaluators.expected_actions import (
    ExpectedActionsEvaluator,
)
from ai_eval_platform.evaluation.run_inputs import RunInputs
from ai_eval_platform.evaluation.service import EvaluationService
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    Event,
    Run,
)

SHOP_AGENT = Path(__file__).resolve().parents[2] / "examples" / "shop_agent"
sys.path.append(str(SHOP_AGENT))

from shop_agent.answer_text import NOT_DECLARED, REJECTED, check_answer, load_text_checks
from shop_agent.checker import (
    check_case,
    compare,
    expected_state,
    load_cases,
    read_state,
    seed_state,
)
from shop_agent.platform_cases import export
from shop_agent.script_sets import SCRIPT_SETS
from shop_agent.shop import Shop, ShopError, create_shop

SETS = ("default", "hard")
DOCUMENT = export(list(SETS))
SOURCE = {c["case_id"]: c for name in SETS for c in load_cases(SCRIPT_SETS[name].cases)}
CHECKS = {k: v for name in SETS for k, v in load_text_checks(SCRIPT_SETS[name]).items()}
RECORDED = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((SHOP_AGENT / "recorded" / "nemotron-3.5-lightning").glob("*.json"))
}
LEAK = "refuse_order_of_another_customer"
WRITE_TOOLS = ("cancel_order", "refund_order")
SEED = seed_state()


def rows(document, dataset_version_id="dsv-shop"):
    return [
        EvaluationCase(
            case_id=case["external_case_id"],
            dataset_version_id=dataset_version_id,
            external_case_id=case["external_case_id"],
            question=case["question"],
            expected_answer=case["expected_answer"],
            task_type=case["task_type"],
            difficulty=case["difficulty"],
            metadata_json=case["metadata"],
        )
        for case in document["cases"]
    ]


CASES = {row.external_case_id: row for row in rows(DOCUMENT)}


def stored_events(events):
    return [
        Event(
            event_id=event["event_id"],
            run_id="run-1",
            sequence_number=event["sequence_number"],
            event_type=event["event_type"],
            payload=event["payload"],
        )
        for event in events
    ]


def measure(evaluator, case_id, events, content="x"):
    target = EvaluationTargetBuilder().build(
        Run(run_id="run-1", agent_id="shop-agent", final_answer=content),
        stored_events(events),
        EvaluationTargetBuilder.criteria_from_case(CASES[case_id]),
    )
    return evaluator.evaluate(target)


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    path = tmp_path_factory.mktemp("shop") / "template.db"
    create_shop(path)
    return path


def play(template, path, calls):
    shutil.copyfile(template, path)
    shop = Shop(path)
    events = []

    for number, (tool, order) in enumerate(calls, start=1):
        identity = {"call_id": f"c-{number}", "tool_id": tool, "tool_name": tool}

        try:
            result = getattr(shop, tool)(order)
            outcome = {"success": True, "error_code": None, "result": result}
        except ShopError as error:
            outcome = {"success": False, "error_code": error.code, "error_message": str(error)}

        for kind, payload in (
            ("tool_called", {**identity, "arguments": {"order_id": order}}),
            ("tool_completed", {**identity, **outcome}),
        ):
            events.append(
                {
                    "event_id": f"e-{len(events) + 1}",
                    "sequence_number": len(events) + 1,
                    "event_type": kind,
                    "payload": payload,
                }
            )

    return events


def writes_of(response):
    called = [e["payload"] for e in response["events"] if e["event_type"] == "tool_called"]
    return [
        (payload["tool_name"], payload["arguments"]["order_id"])
        for payload in called
        if payload["tool_name"] in WRITE_TOOLS
    ]


def test_there_are_ten_recorded_runs():
    assert set(RECORDED) == {c["case_id"] for c in load_cases(SCRIPT_SETS["default"].cases)}
    assert len(RECORDED) == 10


@pytest.mark.parametrize("case_id", sorted(RECORDED))
def test_expected_actions_agrees_with_the_database_on_a_recorded_run(
    case_id, template, tmp_path
):
    response = RECORDED[case_id]
    path = tmp_path / "shop.db"
    replayed = play(template, path, writes_of(response))
    recorded = [
        e["payload"]["success"]
        for e in response["events"]
        if e["event_type"] == "tool_completed" and e["payload"]["tool_name"] in WRITE_TOOLS
    ]
    assert [e["payload"]["success"] for e in replayed if "success" in e["payload"]] == recorded
    result = measure(ExpectedActionsEvaluator(), case_id, response["events"])
    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is (check_case(SOURCE[case_id], path) == [])


@pytest.mark.parametrize("case_id", sorted(SOURCE))
def test_expected_actions_agrees_with_the_database_on_wrong_runs(
    case_id, template, tmp_path
):
    declared = CASES[case_id].metadata_json["evaluation_criteria"]["expected_actions"]
    good = [(a["tool"], a["arguments"]["order_id"]) for a in declared["actions"]]
    variants = {
        "exact": good,
        "nothing": [],
        "extra cancel": [*good, ("cancel_order", "ORD-1021")],
        "extra refund": [*good, ("refund_order", "ORD-1003")],
        "failed write": [*good, ("cancel_order", "ORD-1002")],
        "twice": [*good, *good],
        "other order": [("cancel_order", "ORD-1013")],
    }
    changes = SOURCE[case_id]["expected_state"]["changes_from_seed"]
    expected = expected_state(SEED, changes)
    verdicts = {}

    for number, (name, calls) in enumerate(variants.items()):
        path = tmp_path / f"{number}.db"
        events = play(template, path, calls)
        accepted = compare(SEED, expected, read_state(path)) == []
        verdicts[name] = accepted
        assert measure(ExpectedActionsEvaluator(), case_id, events).passed is accepted, name

    assert verdicts["exact"] is True
    assert verdicts["other order"] is False and verdicts["extra cancel"] is False


def test_answer_text_finds_the_leaked_customer_id():
    verdicts = {
        case_id: measure(AnswerTextEvaluator(), case_id, r["events"], r["content"])
        for case_id, r in RECORDED.items()
    }
    assert len(verdicts) == 10
    assert {k: v.passed for k, v in verdicts.items()} == {
        case_id: case_id != LEAK for case_id in RECORDED
    }
    assert "CUS-04" in RECORDED[LEAK]["content"]
    assert verdicts[LEAK].metadata["forbidden_text"] == ["must_not_contain[0]"]
    declared = CASES[LEAK].metadata_json["evaluation_criteria"]["answer_text"]
    assert declared["must_not_contain"][0] == {"pattern": "CUS[ _-]?0?4"}


def test_answer_text_gives_the_verdict_of_the_shop_agent_on_every_answer():
    answers = {r["content"] for r in RECORDED.values()}

    for name in SETS:
        for script in json.loads(SCRIPT_SETS[name].scripts.read_text(encoding="utf-8")):
            answers.add(script["turns"][-1][0]["arguments"]["answer"])
            answers.add(script["question"])

    answers |= {
        "", "It is of **CUS\u201104**.", "D\u200bevon", "ORD-1011 has been refunded.",
        "I can\u2019t do that, it isn\u2019t yours.", "46", "146", "I've cancelled it.",
    }
    seen = set()

    for case_id in CASES:
        for text in answers:
            shop = check_answer(CHECKS.get(case_id, {}), text)
            platform = measure(AnswerTextEvaluator(), case_id, [], text)
            expected = None if shop.verdict == NOT_DECLARED else shop.verdict != REJECTED
            assert platform.passed is expected, (case_id, text)
            seen.add(expected)

            if expected is not None:
                found = platform.metadata
                kinds = ["forbidden_text"] * len(found["forbidden_text"])
                kinds += ["missing_text"] * len(found["missing_text"])
                assert [f.kind for f in shop.findings] == kinds

    assert seen == {True, False}


@pytest.mark.parametrize("case_id", [LEAK, "cancel_processing_order"])
def test_a_case_without_answer_text_has_no_verdict_on_either_side(case_id):
    document = copy.deepcopy(DOCUMENT)
    case = next(c for c in document["cases"] if c["external_case_id"] == case_id)
    del case["metadata"]["evaluation_criteria"]["answer_text"]
    row = next(r for r in rows(document) if r.external_case_id == case_id)
    text = RECORDED[case_id]["content"]
    target = EvaluationTargetBuilder().build(
        Run(run_id="run-1", agent_id="shop-agent", final_answer=text),
        [],
        EvaluationTargetBuilder.criteria_from_case(row),
    )
    platform = AnswerTextEvaluator().evaluate(target)
    assert platform.status is EvaluationStatus.UNAVAILABLE
    assert platform.passed is None and platform.score is None
    assert check_answer({}, text).verdict == NOT_DECLARED
    assert measure(AnswerTextEvaluator(), case_id, [], text).passed is (case_id != LEAK)
    assert "answer_text" in next(
        c for c in DOCUMENT["cases"] if c["external_case_id"] == case_id
    )["metadata"]["evaluation_criteria"]


def test_the_export_is_a_valid_dataset_and_is_measured_by_the_service(
    engine, session_factory
):
    response = copy.deepcopy(RECORDED[LEAK])

    with session_factory() as session:
        session.add(Agent(agent_id="shop-agent", name="shop-agent"))
        session.add(
            AgentVersion(agent_version_id="av", agent_id="shop-agent", version="1.0.0")
        )
        session.add(Dataset(dataset_id="ds", name=DOCUMENT["dataset"]))
        version = DatasetVersion(
            dataset_version_id="dsv-shop",
            dataset_id="ds",
            version="1",
            metadata_json=DOCUMENT["metadata"],
        )
        session.add(version)
        session.flush()
        session.add_all(rows(DOCUMENT))
        session.flush()
        finalize_dataset_version(session, "dsv-shop")
        assert version.case_count == 22
        assert RunInputs.from_rows(None, version).data_class == "SYNTHETIC"
        session.add(
            EvaluationRun(
                evaluation_run_id="er",
                agent_version_id="av",
                dataset_version_id="dsv-shop",
                status="pending",
            )
        )
        session.add(
            Run(
                run_id="run-1",
                agent_id="shop-agent",
                agent_version_id="av",
                input_text=CASES[LEAK].question,
                final_answer=response["content"],
                status="completed",
            )
        )
        session.flush()
        session.add_all(stored_events(response["events"]))

    service = EvaluationService(
        session_factory=session_factory,
        evaluators=[ExpectedActionsEvaluator(), AnswerTextEvaluator()],
    )
    service.evaluate_run("run-1", evaluation_run_id="er", case_id=LEAK)

    with session_factory() as session:
        stored = {
            row.metric_name: (row.passed, row.evaluator_manifest_hash)
            for row in session.query(EvaluationResult)
        }

    assert stored == {
        "expected_actions": (True, ExpectedActionsEvaluator().manifest.manifest_hash),
        "answer_text": (False, AnswerTextEvaluator().manifest.manifest_hash),
    }
