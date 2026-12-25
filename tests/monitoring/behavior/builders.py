from ai_eval_platform.monitoring.behavior import (
    Acknowledgement,
    Capabilities,
    Capability,
    Condition,
    ConditionKind,
    FinalAnswer,
    HesitationKind,
    ReportStatus,
    RequiredTool,
    RuleConfig,
    RuleReport,
    RunInput,
    RunProfile,
    RunStep,
    StopReason,
    ToolEffect,
    ToolSpec,
    TrustLevel,
    Visibility,
    evaluate_rule,
    evaluate_run,
)


def base_profile() -> RunProfile:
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


def tool_step(event_id: str, **overrides) -> RunStep:
    values = {
        "event_id": event_id,
        "producer": "agent",
        "sequence": int(event_id[1:]) if event_id.startswith("e") and event_id[1:].isdigit() else None,
        "step_type": "tool_completed",
        "tool_name": "search",
        "arguments": {"q": "x"},
        "result": "ok",
        "success": True,
    }
    values.update(overrides)
    return RunStep(**values)


def structured_step(event_id: str, step_type: str, **overrides) -> RunStep:
    values = {
        "event_id": event_id,
        "producer": "agent",
        "sequence": int(event_id[1:]) if event_id.startswith("e") and event_id[1:].isdigit() else None,
        "step_type": step_type,
        "tool_name": None,
        "arguments": None,
        "result": None,
        "success": None,
    }
    values.update(overrides)
    return RunStep(**values)


def make_run(
    steps,
    *,
    visibility: Visibility = Visibility.V3,
    profile: RunProfile | None = None,
    stop_reason: StopReason = StopReason.COMPLETED,
    cited_source_ids=None,
    answer_event_id: str | None = None,
    run_id: str = "run-1",
) -> RunInput:
    return RunInput(
        run_id=run_id,
        steps=tuple(steps),
        final_answer=FinalAnswer(
            event_id=answer_event_id,
            cited_source_ids=cited_source_ids,
        ),
        stop_reason=stop_reason,
        visibility=visibility,
        profile=profile or base_profile(),
    )


def report_for(rule_id: str, run: RunInput, config: RuleConfig | None = None) -> RuleReport:
    return evaluate_rule(rule_id, run, config=config)


def with_tools_capability(run: RunInput, capability: Capability) -> RunInput:
    return run.model_copy(
        update={
            "profile": run.profile.model_copy(
                update={
                    "capabilities": run.profile.capabilities.model_copy(
                        update={"tools": capability}
                    )
                }
            )
        }
    )


def assert_status(report: RuleReport, status: ReportStatus) -> None:
    assert report.status == status
    assert report.signal_count == len(report.signals)
    assert report.rule_version
    assert isinstance(report.thresholds, dict)


__all__ = [
    "Acknowledgement",
    "Capabilities",
    "Capability",
    "Condition",
    "ConditionKind",
    "FinalAnswer",
    "HesitationKind",
    "ReportStatus",
    "RequiredTool",
    "RuleConfig",
    "RuleReport",
    "RunInput",
    "RunProfile",
    "RunStep",
    "StopReason",
    "ToolEffect",
    "ToolSpec",
    "TrustLevel",
    "Visibility",
    "assert_status",
    "base_profile",
    "evaluate_rule",
    "evaluate_run",
    "make_run",
    "report_for",
    "structured_step",
    "tool_step",
    "with_tools_capability",
]
