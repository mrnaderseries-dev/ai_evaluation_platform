from copy import deepcopy
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.plan_executor import AgentAnswer, AgentToolCall
from ai_eval_platform.monitoring.behavior import (
    Capabilities,
    Capability,
    HesitationKind,
    ReportStatus,
    RunProfile,
    StopReason,
    ToolEffect,
    ToolSpec,
    TrustLevel,
    Visibility,
    evaluate_run,
)
from ai_eval_platform.monitoring.behavior.from_events import (
    MappingError,
    from_events,
)
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    EvaluationResult,
    Event,
)
from tests.evaluation.test_plan_executor import executor_for
from tests.release.conftest import (
    AGENT_ID,
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_ID,
    DATASET_VERSION_ID,
    build_plan,
    engine,
    session_factory,
)


def behavior_profile() -> RunProfile:
    return RunProfile(
        capabilities=Capabilities(
            tools=Capability.YES,
            retrieval=Capability.YES,
            planning=Capability.YES,
        ),
        tools=(
            ToolSpec(
                name="search",
                purpose_group="retrieval",
                effect=ToolEffect.READ,
                trust_level=TrustLevel.HIGH,
                max_data_age=3600.0,
            ),
        ),
        reported_hesitation_kinds=(),
    )


def make_event(
    event_id: str,
    *,
    event_type: str = "tool_completed",
    run_id: str = "run-1",
    producer_id: str | None = "agent:one",
    sequence_number: int = 1,
    parent_event_id: str | None = None,
    payload: dict | None = None,
    occurred_at: datetime | None = None,
) -> Event:
    return Event(
        event_id=event_id,
        schema_version="1.1",
        system_id="system",
        system_version="1.0",
        run_id=run_id,
        event_type=event_type,
        occurred_at=occurred_at or datetime(2026, 1, 1, tzinfo=timezone.utc),
        payload=dict(payload or {}),
        sequence_number=sequence_number,
        parent_event_id=parent_event_id,
        producer_id=producer_id,
        evidence_basis="CLAIMED",
    )


def final_event(
    *,
    run_id: str = "run-1",
    event_id: str = "final",
    event_type: str = "run_completed",
    stop_reason: str = "COMPLETED",
    sequence_number: int = 100,
    parent_event_id: str | None = None,
) -> Event:
    return make_event(
        event_id,
        event_type=event_type,
        run_id=run_id,
        producer_id="worker",
        sequence_number=sequence_number,
        parent_event_id=parent_event_id,
        payload={"stop_reason": stop_reason},
    )


def call_and_completed(
    call_id: str,
    *,
    arguments: dict | None = None,
    result=None,
    success=True,
    error_code=None,
    unknown_fields: list[str] | None = None,
    prefix: str | None = None,
) -> list[Event]:
    label = prefix or call_id
    called_payload = {
        "call_id": call_id,
        "tool_name": "search",
        "arguments": {"q": "x"} if arguments is None else arguments,
    }
    completed_payload = {
        "call_id": call_id,
        "tool_name": "search",
        "success": success,
        "result": result,
        "error_code": error_code,
        "latency_ms": 1,
        "unknown_fields": list(unknown_fields or []),
    }
    return [
        make_event(
            f"{label}:call",
            event_type="tool_called",
            sequence_number=1,
            payload=called_payload,
        ),
        make_event(
            f"{label}:done",
            event_type="tool_completed",
            sequence_number=2,
            payload=completed_payload,
        ),
    ]


def test_preserves_envelope_fields_and_is_order_and_repetition_independent():
    events = [
        make_event(
            "e1",
            event_type="tool_called",
            producer_id="agent:one",
            sequence_number=4,
            parent_event_id="root",
            payload={
                "call_id": "c1",
                "tool_name": "search",
                "arguments": {"q": "alpha"},
            },
        ),
        make_event(
            "e2",
            event_type="tool_completed",
            producer_id="agent:two",
            sequence_number=5,
            parent_event_id="e1",
            payload={
                "call_id": "c1",
                "tool_name": "search",
                "success": True,
                "result": "ok",
                "error_code": None,
                "latency_ms": 1,
                "unknown_fields": [],
            },
        ),
        final_event(parent_event_id="e2"),
    ]
    payloads_before = deepcopy([event.payload for event in events])
    mapped = from_events(events, profile=behavior_profile(), visibility=Visibility.V2)

    assert mapped.run_input.run_id == "run-1"
    steps = {step.event_id: step for step in mapped.run_input.steps}
    called = steps["e1"]
    completed = steps["e2"]
    assert called.producer == "agent:one"
    assert called.sequence == 4
    assert called.parent == "root"
    assert called.step_type == "tool_called"
    assert called.tool_name == "search"
    assert called.arguments == {"q": "alpha"}
    assert called.result_reported is False
    assert called.success_reported is False
    assert completed.producer == "agent:two"
    assert completed.sequence == 5
    assert completed.parent == "e1"
    assert completed.step_type == "tool_completed"
    assert completed.tool_name == "search"
    assert completed.arguments == {"q": "alpha"}
    assert completed.result == "ok"
    assert completed.result_reported is True
    assert completed.success is True
    assert completed.success_reported is True

    reversed_mapped = from_events(
        list(reversed(events)),
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    repeated_mapped = from_events(
        events + list(reversed(events)),
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    assert reversed_mapped.run_input == mapped.run_input
    assert repeated_mapped.run_input == mapped.run_input
    assert reversed_mapped.limitations == mapped.limitations
    assert repeated_mapped.limitations == mapped.limitations
    assert reversed_mapped.unmapped_event_ids == mapped.unmapped_event_ids
    assert [event.payload for event in events] == payloads_before

    for event in events:
        event.occurred_at = datetime(2035, 6, 1, tzinfo=timezone.utc)
    later_mapped = from_events(
        events,
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    assert later_mapped.run_input == mapped.run_input


def test_conflicting_duplicate_event_id_resolves_deterministically():
    def completed(result: str) -> Event:
        return make_event(
            "conflict:done",
            event_type="tool_completed",
            producer_id="agent:one",
            sequence_number=2,
            payload={
                "call_id": "conflict",
                "tool_name": "search",
                "success": True,
                "result": result,
                "unknown_fields": [],
            },
        )

    alpha = completed("alpha")
    zeta = completed("zeta")
    final = final_event(sequence_number=3)
    forward = from_events(
        [alpha, zeta, final],
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    reverse = from_events(
        [zeta, alpha, final],
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    assert forward == reverse
    step = next(
        step
        for step in forward.run_input.steps
        if step.event_id == "conflict:done"
    )
    assert step.result == "alpha"
    assert step.result_reported is True


def test_tool_completed_arguments_come_only_from_a_unique_matching_call():
    events = [
        *call_and_completed("unique", arguments={"q": "unique"}, prefix="u"),
        make_event(
            "missing:done",
            event_type="tool_completed",
            sequence_number=3,
            payload={
                "call_id": "missing",
                "tool_name": "search",
                "success": True,
                "result": "ok",
                "unknown_fields": [],
            },
        ),
        make_event(
            "dup:a",
            event_type="tool_called",
            sequence_number=4,
            payload={
                "call_id": "dup",
                "tool_name": "search",
                "arguments": {"q": "a"},
            },
        ),
        make_event(
            "dup:b",
            event_type="tool_called",
            sequence_number=5,
            payload={
                "call_id": "dup",
                "tool_name": "search",
                "arguments": {"q": "b"},
            },
        ),
        make_event(
            "ambiguous:done",
            event_type="tool_completed",
            sequence_number=6,
            payload={
                "call_id": "dup",
                "tool_name": "search",
                "success": True,
                "result": "ok",
                "unknown_fields": [],
            },
        ),
        make_event(
            "redelivered:call",
            event_type="tool_called",
            sequence_number=7,
            payload={
                "call_id": "redelivered",
                "tool_name": "search",
                "arguments": {"q": "once"},
            },
        ),
        make_event(
            "redelivered:done",
            event_type="tool_completed",
            sequence_number=8,
            payload={
                "call_id": "redelivered",
                "tool_name": "search",
                "success": True,
                "result": "ok",
                "unknown_fields": [],
            },
        ),
        make_event(
            "hidden-args:call",
            event_type="tool_called",
            sequence_number=9,
            payload={
                "call_id": "hidden",
                "tool_name": "search",
                "arguments": {"secret": "PAYLOAD_SECRET"},
                "unknown_fields": ["arguments"],
            },
        ),
        make_event(
            "hidden-args:done",
            event_type="tool_completed",
            sequence_number=10,
            payload={
                "call_id": "hidden",
                "tool_name": "search",
                "success": True,
                "result": "ok",
                "unknown_fields": [],
            },
        ),
        final_event(sequence_number=11),
    ]
    events.append(deepcopy(events[5]))
    mapped = from_events(events, profile=behavior_profile(), visibility=Visibility.V2)
    steps = {step.event_id: step for step in mapped.run_input.steps}

    assert steps["u:call"].arguments_reported is True
    assert steps["u:done"].arguments == {"q": "unique"}
    assert steps["u:done"].arguments_reported is True
    assert steps["missing:done"].arguments == {}
    assert steps["missing:done"].arguments_reported is False
    assert "missing:done:tool_completed.arguments_missing" in mapped.limitations
    assert steps["ambiguous:done"].arguments == {}
    assert steps["ambiguous:done"].arguments_reported is False
    assert "ambiguous:done:tool_completed.arguments_ambiguous" in mapped.limitations
    assert steps["redelivered:call"].arguments_reported is True
    assert steps["redelivered:done"].arguments == {"q": "once"}
    assert steps["redelivered:done"].arguments_reported is True
    assert not any(
        "redelivered:done" in limitation for limitation in mapped.limitations
    )
    assert steps["hidden-args:call"].arguments is None
    assert steps["hidden-args:call"].arguments_reported is False
    assert steps["hidden-args:done"].arguments == {}
    assert steps["hidden-args:done"].arguments_reported is False
    assert "hidden-args:done:tool_completed.arguments_unreported" in mapped.limitations


def test_three_searches_with_unreported_arguments_map_to_no_loop_signal():
    call_payloads = (
        {"call_id": "search-1", "tool_name": "search"},
        {
            "call_id": "search-2",
            "tool_name": "search",
            "arguments": None,
        },
        {
            "call_id": "search-3",
            "tool_name": "search",
            "arguments": {"q": "hidden query"},
            "unknown_fields": ["arguments"],
        },
    )
    events = []
    sequence = 1
    for index, call_payload in enumerate(call_payloads, start=1):
        events.append(
            make_event(
                f"search-{index}:call",
                event_type="tool_called",
                sequence_number=sequence,
                payload=call_payload,
            )
        )
        sequence += 1
        events.append(
            make_event(
                f"search-{index}:done",
                event_type="tool_completed",
                sequence_number=sequence,
                payload={
                    "call_id": f"search-{index}",
                    "tool_name": "search",
                    "success": True,
                    "result": "same",
                    "unknown_fields": [],
                },
            )
        )
        sequence += 1
    events.append(final_event(sequence_number=sequence))

    mapped = from_events(
        events,
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    steps = {step.event_id: step for step in mapped.run_input.steps}
    for index in range(1, 4):
        assert steps[f"search-{index}:call"].arguments_reported is False
        assert steps[f"search-{index}:done"].arguments == {}
        assert steps[f"search-{index}:done"].arguments_reported is False
        assert (
            f"search-{index}:done:tool_completed.arguments_unreported"
            in mapped.limitations
        )
    report = evaluate_run(mapped.run_input).by_rule_id()["behavior.loop"]
    assert report.status == ReportStatus.NO_DATA
    assert report.signal_count == 0
    assert report.details["unresolved"] == [
        {
            "event_id": f"search-{index}:done",
            "tool_name": "search",
            "reason": "arguments not reported",
        }
        for index in range(1, 4)
    ]


def test_unknown_fields_are_not_reported_and_nulls_are_unreported():
    events = [
        *call_and_completed(
            "hidden",
            result="SECRET_RESULT",
            success=True,
            unknown_fields=["result", "success", "error_code"],
        ),
        *call_and_completed(
            "null",
            result=None,
            success=None,
            error_code=None,
            unknown_fields=["result", "success", "error_code"],
        ),
        *call_and_completed("false", result="failed", success=False, error_code="E1"),
        final_event(sequence_number=50),
    ]
    mapped = from_events(events, profile=behavior_profile(), visibility=Visibility.V2)
    steps = {step.event_id: step for step in mapped.run_input.steps}

    hidden = steps["hidden:done"]
    assert hidden.result is None
    assert hidden.result_reported is False
    assert hidden.success is None
    assert hidden.success_reported is False
    assert hidden.error_code is None

    null = steps["null:done"]
    assert null.result is None
    assert null.result_reported is False
    assert null.success is None
    assert null.success_reported is False
    assert null.error_code is None

    false = steps["false:done"]
    assert false.success is False
    assert false.success_reported is True
    assert false.error_code == "E1"


@pytest.mark.parametrize("empty_result", ["", [], {}])
def test_explicit_empty_results_are_reported(empty_result):
    events = [
        *call_and_completed("empty", result=empty_result, success=True),
        final_event(),
    ]
    mapped = from_events(events, profile=behavior_profile(), visibility=Visibility.V2)
    step = next(step for step in mapped.run_input.steps if step.event_id == "empty:done")
    assert step.result == empty_result
    assert step.result_reported is True
    assert step.success is True
    assert step.success_reported is True


def test_hesitation_event_types_map_to_hesitation_kinds():
    events = [
        make_event(
            "verify",
            event_type="verification_attempted",
            sequence_number=1,
            payload={"verification_id": "v1", "verification_method": "search"},
        ),
        make_event(
            "counter",
            event_type="counter_evidence_requested",
            sequence_number=2,
            payload={"verification_id": "v2"},
        ),
        make_event(
            "revise",
            event_type="answer_revised",
            sequence_number=3,
            payload={
                "answer_id": "a2",
                "previous_answer_id": "a1",
                "revision_type": "correct",
            },
        ),
        make_event(
            "abstain",
            event_type="abstention",
            sequence_number=4,
            payload={"reason_code": "insufficient_evidence"},
        ),
        final_event(sequence_number=5),
    ]
    mapped = from_events(events, profile=behavior_profile(), visibility=Visibility.V2)
    steps = {step.event_id: step for step in mapped.run_input.steps}

    assert steps["verify"].hesitation_kind == HesitationKind.VERIFICATION
    assert steps["counter"].hesitation_kind == HesitationKind.COUNTER_EVIDENCE
    assert steps["revise"].hesitation_kind == HesitationKind.ANSWER_REVISION
    assert steps["abstain"].hesitation_kind == HesitationKind.ABSTENTION
    assert steps["verify"].step_type == "verification_attempted"
    assert steps["counter"].step_type == "counter_evidence_requested"
    assert steps["revise"].step_type == "answer_revised"
    assert steps["abstain"].step_type == "abstention"


def test_final_answer_and_citations_come_from_stored_fields_only():
    answer = make_event(
        "answer",
        event_type="answer_generated",
        producer_id="worker",
        sequence_number=2,
        payload={
            "answer_id": "a1",
            "answer_type": "final",
            "content": "answer text that names no source",
            "latency_ms": 5,
        },
    )
    context = make_event(
        "context",
        event_type="context_assembled",
        producer_id="agent:one",
        sequence_number=1,
        payload={
            "context_id": "ctx",
            "resource_count": 0,
            "resources": [],
            "citations": [{"source": "src-1"}, "src-2", {"source": "src-1"}],
            "unknown_fields": [],
        },
    )
    final = final_event(parent_event_id="answer")

    mapped = from_events(
        [answer, context, final],
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    assert mapped.run_input.final_answer.event_id == "answer"
    assert mapped.run_input.final_answer.cited_source_ids == ("src-1", "src-2")

    no_key = make_event(
        "context-no-key",
        event_type="context_assembled",
        producer_id="agent:one",
        sequence_number=1,
        payload={"context_id": "ctx", "resource_count": 0, "resources": []},
    )
    absent_mapped = from_events(
        [answer, no_key, final],
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    assert absent_mapped.run_input.final_answer.cited_source_ids is None

    empty_key = make_event(
        "context-empty",
        event_type="context_assembled",
        producer_id="agent:one",
        sequence_number=1,
        payload={
            "context_id": "ctx",
            "resource_count": 0,
            "resources": [],
            "citations": [],
        },
    )
    empty_mapped = from_events(
        [answer, empty_key, final],
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    assert empty_mapped.run_input.final_answer.cited_source_ids == ()


def test_stop_reason_comes_from_the_single_final_event():
    answer = make_event(
        "answer",
        event_type="answer_generated",
        producer_id="worker",
        payload={"answer_id": "a1", "answer_type": "final"},
    )
    completed = from_events(
        [answer, final_event(stop_reason="COMPLETED")],
        profile=behavior_profile(),
        visibility=Visibility.V3,
    )
    failed = from_events(
        [
            answer,
            final_event(
                event_type="run_failed",
                stop_reason="TIMEOUT",
                event_id="failed",
            ),
        ],
        profile=behavior_profile(),
        visibility=Visibility.V1,
    )
    assert completed.run_input.stop_reason == StopReason.COMPLETED
    assert completed.run_input.visibility == Visibility.V3
    assert failed.run_input.stop_reason == StopReason.TIMEOUT
    assert failed.run_input.visibility == Visibility.V1


def test_refuses_missing_multiple_and_mixed_final_events_with_stable_codes():
    secret_answer = make_event(
        "answer",
        event_type="answer_generated",
        producer_id="worker",
        payload={
            "answer_id": "a1",
            "answer_type": "final",
            "content": "PAYLOAD_SECRET_ANSWER",
        },
    )
    with pytest.raises(MappingError) as missing:
        from_events(
            [secret_answer],
            profile=behavior_profile(),
            visibility=Visibility.V2,
        )
    assert missing.value.code == "NO_FINAL_EVENT"
    assert "PAYLOAD_SECRET_ANSWER" not in str(missing.value)

    with pytest.raises(MappingError) as multiple:
        from_events(
            [
                secret_answer,
                final_event(event_id="final-1", sequence_number=2),
                final_event(event_id="final-2", sequence_number=3),
            ],
            profile=behavior_profile(),
            visibility=Visibility.V2,
        )
    assert multiple.value.code == "MULTIPLE_FINAL_EVENTS"

    other_run_answer = make_event(
        "answer-2",
        event_type="answer_generated",
        run_id="run-2",
        producer_id="worker",
        payload={"answer_id": "a2", "answer_type": "final"},
    )
    with pytest.raises(MappingError) as mixed:
        from_events(
            [secret_answer, other_run_answer, final_event()],
            profile=behavior_profile(),
            visibility=Visibility.V2,
        )
    assert mixed.value.code == "MIXED_RUNS"

    with pytest.raises(MappingError) as missing_reason:
        from_events(
            [make_event("final", event_type="run_completed", payload={})],
            profile=behavior_profile(),
            visibility=Visibility.V2,
        )
    assert missing_reason.value.code == "MISSING_STOP_REASON"

    with pytest.raises(MappingError) as invalid_reason:
        from_events(
            [
                final_event(
                    event_type="run_failed",
                    stop_reason="PAYLOAD_SECRET_REASON",
                )
            ],
            profile=behavior_profile(),
            visibility=Visibility.V2,
        )
    assert invalid_reason.value.code == "INVALID_STOP_REASON"
    assert "PAYLOAD_SECRET_REASON" not in str(invalid_reason.value)


def test_unknown_event_types_are_unmapped_not_fatal_and_errors_and_limitations_hold_no_payload_content():
    secret = "PAYLOAD_SECRET_VALUE"
    events = [
        make_event(
            "future",
            event_type="future.vendor.event",
            producer_id="agent:one",
            sequence_number=1,
            payload={"opaque": secret},
        ),
        make_event(
            "bad:done",
            event_type="tool_completed",
            sequence_number=2,
            payload={
                "call_id": "missing",
                "tool_name": "search",
                "success": True,
                "result": secret,
                "error_message": secret,
                "unknown_fields": [],
            },
        ),
        final_event(sequence_number=3),
    ]
    mapped = from_events(events, profile=behavior_profile(), visibility=Visibility.V2)
    assert "future" in mapped.unmapped_event_ids
    assert "bad:done" not in mapped.unmapped_event_ids
    assert "final" not in mapped.unmapped_event_ids
    assert all(secret not in limitation for limitation in mapped.limitations)
    assert any(
        limitation.startswith("bad:done:tool_completed.arguments_")
        for limitation in mapped.limitations
    )
    assert all(step.event_id != "future" for step in mapped.run_input.steps)

    with pytest.raises(MappingError) as error:
        from_events(
            [
                make_event(
                    "only",
                    event_type="future.vendor.event",
                    payload={"secret": secret},
                )
            ],
            profile=behavior_profile(),
            visibility=Visibility.V2,
        )
    assert secret not in str(error.value)


class LoopInvoker:
    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        calls = tuple(
            AgentToolCall(
                name="search",
                arguments={"q": "same"},
                result="same",
                latency_ms=5,
                success=True,
            )
            for _ in range(3)
        )
        return AgentAnswer(
            content="loop answer",
            latency_ms=10,
            model_name="test-model",
            tool_calls=calls,
            context_resources=("doc-1",),
            context_contents=("document text",),
            citations=("doc-1",),
        )


class HealthyInvoker:
    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        calls = tuple(
            AgentToolCall(
                name="search",
                arguments={"q": f"{question}:{index}"},
                result=f"result-{index}",
                latency_ms=5,
                success=True,
            )
            for index in range(3)
        )
        return AgentAnswer(
            content="healthy answer",
            latency_ms=10,
            model_name="test-model",
            tool_calls=calls,
            context_resources=("doc-1",),
            context_contents=("document text",),
            citations=("doc-1",),
        )


@pytest.fixture()
def execution_plan(session_factory):
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Execution Agent"))
        session.add(
            AgentVersion(
                agent_version_id=BASELINE_VERSION,
                agent_id=AGENT_ID,
                version=BASELINE_VERSION,
            )
        )
        session.add(
            AgentVersion(
                agent_version_id=CANDIDATE_VERSION,
                agent_id=AGENT_ID,
                version=CANDIDATE_VERSION,
            )
        )
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set"))
        session.add(
            DatasetVersion(
                dataset_version_id=DATASET_VERSION_ID,
                dataset_id=DATASET_ID,
                version="1",
                case_count=2,
            )
        )
        for case_id, external_case_id, question, expected in (
            ("case-1", "q1", "What is 2 + 2?", "4"),
            ("case-2", "q2", "What is 3 + 3?", "6"),
        ):
            session.add(
                EvaluationCase(
                    case_id=case_id,
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=external_case_id,
                    question=question,
                    expected_answer=expected,
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)
    return build_plan()


def test_end_to_end_real_executor_loop_signal_and_healthy_no_loop_signal(
    session_factory, execution_plan
):
    loop_executor = executor_for(execution_plan, LoopInvoker())
    loop_run_ids = loop_executor.execute(
        plan=execution_plan,
        execution_id="exec-loop",
        session_factory=session_factory,
    )
    with session_factory() as session:
        loop_agent_run_id = session.scalar(
            select(EvaluationResult.run_id)
            .where(EvaluationResult.evaluation_run_id == loop_run_ids[0])
            .order_by(EvaluationResult.run_id)
            .limit(1)
        )
        loop_events = list(
            session.scalars(
                select(Event).where(Event.run_id == loop_agent_run_id)
            )
        )

    mapped = from_events(
        loop_events,
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    assert mapped.limitations == []
    assert mapped.run_input.final_answer.event_id is not None
    assert mapped.run_input.final_answer.cited_source_ids == ("doc-1",)
    assert mapped.run_input.stop_reason == StopReason.COMPLETED
    loop_report = evaluate_run(mapped.run_input).by_rule_id()["behavior.loop"]
    assert loop_report.status == ReportStatus.SIGNAL
    assert loop_report.signal_count == 1
    assert len(loop_report.signals[0].source_event_ids) == 3

    reversed_mapped = from_events(
        list(reversed(loop_events)),
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    assert reversed_mapped.run_input == mapped.run_input

    healthy_executor = executor_for(execution_plan, HealthyInvoker())
    healthy_run_ids = healthy_executor.execute(
        plan=execution_plan,
        execution_id="exec-healthy",
        session_factory=session_factory,
    )
    with session_factory() as session:
        healthy_agent_run_id = session.scalar(
            select(EvaluationResult.run_id)
            .where(
                EvaluationResult.evaluation_run_id == healthy_run_ids[0]
            )
            .order_by(EvaluationResult.run_id)
            .limit(1)
        )
        healthy_events = list(
            session.scalars(
                select(Event).where(Event.run_id == healthy_agent_run_id)
            )
        )
    healthy_mapped = from_events(
        healthy_events,
        profile=behavior_profile(),
        visibility=Visibility.V2,
    )
    healthy_report = evaluate_run(healthy_mapped.run_input).by_rule_id()["behavior.loop"]
    assert healthy_report.signal_count == 0
    assert healthy_report.status != ReportStatus.SIGNAL
