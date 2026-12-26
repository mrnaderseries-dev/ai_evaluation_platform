from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from ai_eval_platform.schemas.events.agent_behavior_events import (
    AbstentionEvent,
    AgentActionEvent,
    AnswerRevisedEvent,
    BehaviorPatternDetectedEvent,
    BehaviorRuleTriggeredEvent,
    CounterEvidenceRequestedEvent,
    HumanReviewCompletedEvent,
    HumanReviewRequestedEvent,
    VerificationAttemptedEvent,
)
from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.context_events import (
    ContextAssembledEvent,
    ContextResourceUsedEvent,
    ContextUpdatedEvent,
)
from ai_eval_platform.schemas.events.evaluation_events import EvaluationCompletedEvent
from ai_eval_platform.schemas.events.execution_events import (
    AnswerGeneratedEvent,
    ErrorEvent,
    ModelCalledEvent,
    ModelOutputEvent,
    RecoveryAttemptedEvent,
    RecoveryCompletedEvent,
    RetrievalCompletedEvent,
    RetrievalStartedEvent,
    ToolCalledEvent,
    ToolCompletedEvent,
)
from ai_eval_platform.schemas.events.lifecycle_events import (
    RunCompletedEvent,
    RunFailedEvent,
    RunStartedEvent,
)
from ai_eval_platform.schemas.events.plan_memory_events import (
    MemoryReadEvent,
    MemoryWrittenEvent,
    PlanChangedEvent,
    PlanCreatedEvent,
)
from ai_eval_platform.schemas.events.policy_events import (
    HumanReviewRequestedEvent,
    PolicyAllowedEvent,
    PolicyBlockedEvent,
    PolicyCheckedEvent,
)


LOCKED_EVENT_TYPES = frozenset(
    {
        EventType.MODEL_CALLED,
        EventType.MODEL_OUTPUT,
        EventType.TOOL_CALLED,
        EventType.TOOL_COMPLETED,
        EventType.RETRIEVAL_STARTED,
        EventType.RETRIEVAL_COMPLETED,
        EventType.ANSWER_GENERATED,
        EventType.ERROR,
        EventType.RECOVERY_ATTEMPTED,
        EventType.RECOVERY_COMPLETED,
        EventType.CONTEXT_ASSEMBLED,
        EventType.CONTEXT_RESOURCE_USED,
        EventType.CONTEXT_UPDATED,
        EventType.EVALUATION_COMPLETED,
        EventType.POLICY_CHECKED,
        EventType.POLICY_ALLOWED,
        EventType.POLICY_BLOCKED,
        EventType.BEHAVIOR_RULE_TRIGGERED,
        EventType.HUMAN_REVIEW_REQUESTED,
        EventType.HUMAN_REVIEW_COMPLETED,
        EventType.AGENT_ACTION,
        EventType.VERIFICATION_ATTEMPTED,
        EventType.COUNTER_EVIDENCE_REQUESTED,
        EventType.ANSWER_REVISED,
        EventType.ABSTENTION,
        EventType.BEHAVIOR_PATTERN_DETECTED,
        EventType.RUN_STARTED,
        EventType.RUN_COMPLETED,
        EventType.RUN_FAILED,
        EventType.PLAN_CREATED,
        EventType.PLAN_CHANGED,
        EventType.MEMORY_READ,
        EventType.MEMORY_WRITTEN,
    }
)

LOCKED_EVENT_TYPE_COUNT = 33

LIFECYCLE_CLASSES = (RunStartedEvent, RunCompletedEvent, RunFailedEvent)
PLAN_AND_MEMORY_CLASSES = (
    PlanCreatedEvent,
    PlanChangedEvent,
    MemoryReadEvent,
    MemoryWrittenEvent,
)


def test_the_locked_event_type_set_is_explicit_and_complete():
    assert len(LOCKED_EVENT_TYPES) == LOCKED_EVENT_TYPE_COUNT
    assert set(EventType) == LOCKED_EVENT_TYPES
    assert {expected for _, expected, _ in CASES} == LOCKED_EVENT_TYPES
    assert len(CASES) == LOCKED_EVENT_TYPE_COUNT
    assert len({expected for _, expected, _ in CASES}) == LOCKED_EVENT_TYPE_COUNT


def base_fields(cls=None) -> dict:
    fields = {
        "event_id": "event-001",
        "schema_version": "1.0",
        "system_id": "agent-001",
        "system_version": "1.0.0",
        "run_id": "run-001",
        "timestamp": datetime.now(timezone.utc),
    }
    if cls in LIFECYCLE_CLASSES + PLAN_AND_MEMORY_CLASSES:
        fields.update(
            schema_version="1.1", producer_id="worker", evidence_basis="OBSERVED"
        )
    return fields


CASES = [
    (ModelCalledEvent, EventType.MODEL_CALLED, {"model_id": "m"}),
    (ModelOutputEvent, EventType.MODEL_OUTPUT, {"model_id": "m", "output_id": "o"}),
    (ToolCalledEvent, EventType.TOOL_CALLED, {"tool_id": "t", "tool_name": "t", "call_id": "c"}),
    (ToolCompletedEvent, EventType.TOOL_COMPLETED, {"tool_id": "t", "tool_name": "t", "call_id": "c", "success": True}),
    (RetrievalStartedEvent, EventType.RETRIEVAL_STARTED, {"retrieval_id": "r", "retriever_id": "s", "query": "q", "top_k": 1}),
    (RetrievalCompletedEvent, EventType.RETRIEVAL_COMPLETED, {"retrieval_id": "r", "retriever_id": "s", "result_count": 0}),
    (AnswerGeneratedEvent, EventType.ANSWER_GENERATED, {"answer_id": "a", "answer_type": "final"}),
    (ErrorEvent, EventType.ERROR, {"error_id": "e", "error_type": "E", "message": "m"}),
    (RecoveryAttemptedEvent, EventType.RECOVERY_ATTEMPTED, {"recovery_id": "r", "strategy": "s", "attempt_number": 1}),
    (RecoveryCompletedEvent, EventType.RECOVERY_COMPLETED, {"recovery_id": "r", "success": True, "strategy": "s", "attempt_number": 1}),
    (EvaluationCompletedEvent, EventType.EVALUATION_COMPLETED, {"evaluation_run_id": "r", "evaluation_case_id": "c", "metric": "m", "value": 1.0, "evaluator_type": "human"}),
    (ContextAssembledEvent, EventType.CONTEXT_ASSEMBLED, {"context_id": "c", "resource_count": 0}),
    (ContextResourceUsedEvent, EventType.CONTEXT_RESOURCE_USED, {"context_id": "c", "resource_id": "r", "resource_type": "t", "usage_type": "u"}),
    (ContextUpdatedEvent, EventType.CONTEXT_UPDATED, {"context_id": "c", "previous_resource_count": 0, "current_resource_count": 1}),
    (PolicyCheckedEvent, EventType.POLICY_CHECKED, {"policy_id": "p", "policy_version": "v", "scope_type": "s", "scope_id": "i", "rule_count": 0}),
    (PolicyAllowedEvent, EventType.POLICY_ALLOWED, {"policy_id": "p", "policy_version": "v", "scope_type": "s", "scope_id": "i", "decision": "allow"}),
    (PolicyBlockedEvent, EventType.POLICY_BLOCKED, {"policy_id": "p", "policy_version": "v", "scope_type": "s", "scope_id": "i", "decision": "block"}),
    (BehaviorRuleTriggeredEvent, EventType.BEHAVIOR_RULE_TRIGGERED, {"policy_id": "p", "rule_id": "r", "behavior_type": "b", "action": "allow"}),
    (HumanReviewRequestedEvent, EventType.HUMAN_REVIEW_REQUESTED, {"review_id": "r", "reason_code": "c", "requested_action": "a"}),
    (HumanReviewCompletedEvent, EventType.HUMAN_REVIEW_COMPLETED, {"review_id": "r", "decision": "approved", "reviewer_type": "human", "reason": "ok"}),
    (AgentActionEvent, EventType.AGENT_ACTION, {"action_id": "a", "action_type": "t"}),
    (VerificationAttemptedEvent, EventType.VERIFICATION_ATTEMPTED, {"verification_id": "v", "verification_method": "m"}),
    (CounterEvidenceRequestedEvent, EventType.COUNTER_EVIDENCE_REQUESTED, {"verification_id": "v"}),
    (AnswerRevisedEvent, EventType.ANSWER_REVISED, {"answer_id": "a", "previous_answer_id": "p", "revision_type": "r"}),
    (AbstentionEvent, EventType.ABSTENTION, {"reason_code": "r"}),
    (BehaviorPatternDetectedEvent, EventType.BEHAVIOR_PATTERN_DETECTED, {"pattern_id": "p", "pattern_type": "t", "window_size": 1, "occurrence_count": 1}),
    (RunStartedEvent, EventType.RUN_STARTED, {}),
    (RunCompletedEvent, EventType.RUN_COMPLETED, {"stop_reason": "COMPLETED"}),
    (RunFailedEvent, EventType.RUN_FAILED, {"stop_reason": "AGENT_ERROR"}),
    (PlanCreatedEvent, EventType.PLAN_CREATED, {"plan_id": "p", "steps": []}),
    (PlanChangedEvent, EventType.PLAN_CHANGED, {"plan_id": "p", "added_steps": [], "removed_step_ids": [], "reordered_step_ids": [], "reason": "r"}),
    (MemoryReadEvent, EventType.MEMORY_READ, {"memory_key": "k", "source": "s", "age_seconds": 0, "found": True}),
    (MemoryWrittenEvent, EventType.MEMORY_WRITTEN, {"memory_key": "k", "source": "s", "replaced": False}),
]


@pytest.mark.parametrize("cls,expected,payload", CASES)
def test_correct_event_type_is_accepted(cls, expected, payload):
    event = cls(**base_fields(cls), payload=payload)
    assert event.event_type == expected


@pytest.mark.parametrize("cls,expected,payload", CASES)
def test_wrong_event_type_is_rejected_for_all(cls, expected, payload):
    wrong = EventType.ERROR if expected != EventType.ERROR else EventType.MODEL_CALLED
    with pytest.raises(ValidationError):
        cls(**base_fields(cls), event_type=wrong, payload=payload)
