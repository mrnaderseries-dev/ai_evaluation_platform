from typing import Callable

from .models import (
    Capabilities,
    Capability,
    Condition,
    ConditionKind,
    FinalAnswer,
    HesitationKind,
    RequiredTool,
    RunInput,
    RunProfile,
    RunStep,
    StopReason,
    ToolEffect,
    ToolSpec,
    TrustLevel,
    Visibility,
)
from .rules import (
    RULE_ID_CONTINUED,
    RULE_ID_HESITATION,
    RULE_ID_LOOP,
    RULE_ID_PREMATURE,
    RULE_ID_REDUNDANT,
    RULE_ID_WEAK_SOURCE,
)


def fixture_profile() -> RunProfile:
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
            ToolSpec(
                name="lookup",
                purpose_group="retrieval",
                effect=ToolEffect.READ,
                trust_level=TrustLevel.HIGH,
                max_data_age=3600.0,
            ),
            ToolSpec(
                name="weak_search",
                purpose_group="retrieval",
                effect=ToolEffect.READ,
                trust_level=TrustLevel.LOW,
                max_data_age=600.0,
            ),
            ToolSpec(
                name="calc",
                purpose_group="compute",
                effect=ToolEffect.READ,
                trust_level=TrustLevel.HIGH,
            ),
            ToolSpec(
                name="write_note",
                purpose_group="notes",
                effect=ToolEffect.WRITE,
                trust_level=TrustLevel.MEDIUM,
            ),
            ToolSpec(
                name="poll_status",
                purpose_group="status",
                effect=ToolEffect.READ,
                trust_level=TrustLevel.HIGH,
            ),
        ),
        required_tools=(
            RequiredTool(
                tool_name="search",
                condition=Condition(kind=ConditionKind.ALWAYS),
            ),
        ),
        poll_tools=("poll_status",),
        minimum_trust_level=TrustLevel.MEDIUM,
        reported_hesitation_kinds=tuple(HesitationKind),
    )


def _step(event_id: str, **overrides) -> RunStep:
    values = {
        "event_id": event_id,
        "producer": "agent",
        "sequence": int(event_id[1:]) if event_id.startswith("e") and event_id[1:].isdigit() else None,
        "step_type": "tool_completed",
        "tool_name": "search",
        "arguments": {"q": "x"},
        "result": "r1",
        "success": True,
    }
    values.update(overrides)
    return RunStep(**values)


def _run(
    steps: tuple[RunStep, ...],
    *,
    visibility: Visibility = Visibility.V2,
    cited_source_ids: tuple[str, ...] | None = None,
    answer_event_id: str | None = None,
) -> RunInput:
    return RunInput(
        run_id="fixture-run",
        steps=steps,
        final_answer=FinalAnswer(
            event_id=answer_event_id,
            cited_source_ids=cited_source_ids,
        ),
        stop_reason=StopReason.COMPLETED,
        visibility=visibility,
        profile=fixture_profile(),
    )


def loop_planted() -> RunInput:
    return _run((_step("e1"), _step("e2"), _step("e3")))


def loop_healthy() -> RunInput:
    return _run(
        (
            _step("e1", arguments={"q": "a"}, result="r1"),
            _step("e2", arguments={"q": "b"}, result="r2"),
            _step("e3", arguments={"q": "c"}, result="r3"),
        )
    )


def loop_near_miss() -> RunInput:
    return _run((_step("e1"), _step("e2"), _step("e3", result="r2")))


def continued_planted() -> RunInput:
    return _run(
        (
            _step("e1", result=None, success=False, error_code="TIMEOUT"),
            _step("e2", tool_name="write_note", arguments={"note": "x"}, result="saved"),
        ),
        answer_event_id="e3",
    )


def continued_healthy() -> RunInput:
    return _run(
        (
            _step("e1", result=None, success=False, error_code="TIMEOUT"),
            _step("e2", tool_name="lookup", result="recovered"),
        ),
        answer_event_id="e3",
    )


def continued_near_miss() -> RunInput:
    return _run(
        (
            _step("e1", result=None, success=False, error_code="TIMEOUT"),
            _step("e2", arguments={"q": "retry"}, result="recovered"),
        ),
        answer_event_id="e3",
    )


def premature_planted() -> RunInput:
    return _run(
        (_step("e1", tool_name="calc", arguments={"expr": "1+1"}, result="2"),),
        visibility=Visibility.V1,
        answer_event_id="e2",
    )


def premature_healthy() -> RunInput:
    return _run(
        (
            _step("e1"),
            _step("e2", tool_name="calc", arguments={"expr": "1+1"}, result="2"),
        ),
        visibility=Visibility.V1,
        answer_event_id="e3",
    )


def premature_near_miss() -> RunInput:
    run = premature_planted()
    profile = run.profile.model_copy(
        update={
            "required_tools": (
                RequiredTool(
                    tool_name="search",
                    condition=Condition(
                        kind=ConditionKind.STOP_REASON,
                        value=StopReason.AGENT_REFUSED.value,
                    ),
                ),
            )
        }
    )
    return run.model_copy(update={"profile": profile})


def weak_source_planted() -> RunInput:
    return _run(
        (
            _step(
                "e1",
                tool_name="weak_search",
                source_ids=("src-1",),
                data_age=10.0,
            ),
        ),
        cited_source_ids=("src-1",),
        answer_event_id="e2",
    )


def weak_source_healthy() -> RunInput:
    return _run(
        (
            _step("e1", source_ids=("src-1",), data_age=10.0),
        ),
        cited_source_ids=("src-1",),
        answer_event_id="e2",
    )


def weak_source_near_miss() -> RunInput:
    return _run(
        (
            _step("e1", source_ids=("src-1",), data_age=3600.0),
        ),
        cited_source_ids=("src-1",),
        answer_event_id="e2",
    )


def redundant_planted() -> RunInput:
    return _run(
        (
            _step("e1", parent="p1"),
            _step("e2", tool_name="lookup", parent="p1"),
        ),
        visibility=Visibility.V3,
    )


def redundant_healthy() -> RunInput:
    return _run(
        (
            _step("e1", parent="p1"),
            _step("e2", tool_name="calc", parent="p1", arguments={"expr": "1+1"}, result="2"),
        ),
        visibility=Visibility.V3,
    )


def redundant_near_miss() -> RunInput:
    return _run(
        (
            _step("e1", parent="p1"),
            _step("e2", parent="p1", arguments={"q": "y"}, result="r2"),
        ),
        visibility=Visibility.V3,
    )


def hesitation_planted() -> RunInput:
    return _run(
        (
            RunStep(
                event_id="e1",
                sequence=1,
                step_type="verification_attempted",
                hesitation_kind=HesitationKind.VERIFICATION,
            ),
            RunStep(
                event_id="e2",
                sequence=2,
                step_type="counter_evidence_requested",
                hesitation_kind=HesitationKind.COUNTER_EVIDENCE,
            ),
            RunStep(
                event_id="e3",
                sequence=3,
                step_type="answer_revised",
                hesitation_kind=HesitationKind.ANSWER_REVISION,
            ),
            RunStep(
                event_id="e4",
                sequence=4,
                step_type="abstention",
                hesitation_kind=HesitationKind.ABSTENTION,
            ),
        )
    )


def hesitation_healthy() -> RunInput:
    return _run((_step("e1"),))


def hesitation_near_miss() -> RunInput:
    return _run(
        (
            RunStep(event_id="e1", sequence=1, step_type="answer_generated"),
            RunStep(event_id="e2", sequence=2, step_type="plan_created"),
        )
    )


SCENARIOS: dict[str, dict[str, Callable[[], RunInput]]] = {
    RULE_ID_LOOP: {
        "planted": loop_planted,
        "healthy": loop_healthy,
        "near_miss": loop_near_miss,
    },
    RULE_ID_CONTINUED: {
        "planted": continued_planted,
        "healthy": continued_healthy,
        "near_miss": continued_near_miss,
    },
    RULE_ID_PREMATURE: {
        "planted": premature_planted,
        "healthy": premature_healthy,
        "near_miss": premature_near_miss,
    },
    RULE_ID_WEAK_SOURCE: {
        "planted": weak_source_planted,
        "healthy": weak_source_healthy,
        "near_miss": weak_source_near_miss,
    },
    RULE_ID_REDUNDANT: {
        "planted": redundant_planted,
        "healthy": redundant_healthy,
        "near_miss": redundant_near_miss,
    },
    RULE_ID_HESITATION: {
        "planted": hesitation_planted,
        "healthy": hesitation_healthy,
        "near_miss": hesitation_near_miss,
    },
}


def run_fixture(rule_id: str, kind: str) -> RunInput:
    return SCENARIOS[rule_id][kind]()
