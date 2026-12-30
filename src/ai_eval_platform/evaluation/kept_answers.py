from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select

from ai_eval_platform.storage.models import AgentCallAttempt, EvaluationCase, Event, Run

from .errors import EvaluationExecutionError
from .refusals import RefusalCode, refused
from .run_inputs import RunInputs, run_started_payload
from .run_lifecycle import RUN_STATUS_COMPLETED, started_event_id

QUESTION_HASH = "input_sha256"
NOT_COMPARED = frozenset({"input_text", "unknown_fields"})


def kept_answers(
    session: Any,
    *,
    execution_id: str,
    agent_id: str,
    agent_version_id: str,
    dataset_version_id: str,
    inputs: RunInputs,
) -> dict[str, str]:
    """The run of each case this execution already has an answer for.

    Raises a refusal when such a run was asked another question, or was asked
    with other inputs, than the case has now.
    """
    kept: dict[str, str] = {}

    for case_id, question, run_id, recorded in session.execute(
        _answered_runs(execution_id, agent_version_id, dataset_version_id)
    ):
        if case_id in kept:
            continue

        expected = run_started_payload(
            inputs,
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            case_id=case_id,
            question=question,
        )
        _refuse_other_inputs(case_id, run_id, expected, recorded)
        kept[case_id] = run_id

    return kept


def _answered_runs(
    execution_id: str, agent_version_id: str, dataset_version_id: str
) -> Any:
    return (
        select(EvaluationCase.case_id, EvaluationCase.question, Run.run_id, Event.payload)
        .select_from(AgentCallAttempt)
        .join(Run, Run.run_id == AgentCallAttempt.run_id)
        .join(EvaluationCase, EvaluationCase.case_id == AgentCallAttempt.case_id)
        .outerjoin(Event, Event.event_id == Run.run_id.concat(started_event_id("")))
        .where(
            AgentCallAttempt.execution_id == execution_id,
            AgentCallAttempt.agent_version_id == agent_version_id,
            AgentCallAttempt.ended_at.is_not(None),
            AgentCallAttempt.failure_code.is_(None),
            EvaluationCase.dataset_version_id == dataset_version_id,
            Run.status == RUN_STATUS_COMPLETED,
        )
        .order_by(AgentCallAttempt.case_id, AgentCallAttempt.attempt_number)
    )


def _refuse_other_inputs(
    case_id: str,
    run_id: str,
    expected: Mapping[str, Any],
    recorded: Mapping[str, Any] | None,
) -> None:
    if recorded is None:
        raise refused(
            EvaluationExecutionError(
                f"Run '{run_id}' answered case '{case_id}' in this execution, but "
                "its stored inputs are missing. The answer cannot be used and the "
                "case is not asked again; start a new execution."
            ),
            RefusalCode.RUN_INPUTS_CHANGED,
        )

    changed = [
        name
        for name, value in expected.items()
        if name not in NOT_COMPARED and recorded.get(name) != value
    ]

    if not changed:
        return

    raise refused(
        EvaluationExecutionError(
            f"Run '{run_id}' answered case '{case_id}' in this execution, but the "
            f"case or the agent version changed since then ({', '.join(changed)}). "
            "The answer cannot be used and the case is not asked again; start a "
            "new execution."
        ),
        RefusalCode.CASE_TEXT_CHANGED
        if QUESTION_HASH in changed
        else RefusalCode.RUN_INPUTS_CHANGED,
    )


__all__ = ["kept_answers"]
