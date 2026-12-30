from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.agent_failure import DetailCode
from ai_eval_platform.evaluation.refusals import refusal_code_of
from ai_eval_platform.observability.logging import log_event
from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.context_events import ContextResource
from ai_eval_platform.schemas.events.plan_memory_events import PlanStep

from .agent_profiles import AgentProfileRepository
from .completeness import Completeness
from .event_identity import payload_model
from .models import (
    AgentCallAttempt,
    AgentVersion,
    CoverageGapOccurrence,
    Event,
    PersistedEvaluationPlan,
    Run,
    new_id,
    utc_now,
)
from .repositories import _dialect_insert, _tenant_scope

logger = logging.getLogger(__name__)

STAGE_STORAGE = "storage"
STAGE_COMPLETENESS = "completeness"
STAGE_TRIGGER = "trigger"
STAGE_EXECUTION = "execution"
STAGE_AGENT_OUTPUT = "agent_output"
NAMESPACED_TYPE_CODE = "NAMESPACED_TYPE"
TOOL_NOT_IN_PROFILE = "TOOL_NOT_IN_PROFILE"
TOOL_USE_TYPES = frozenset(
    {EventType.TOOL_CALLED.value, EventType.TOOL_COMPLETED.value}
)
MAX_ID_LENGTH = 64
NESTED_UNKNOWNS: dict[str, tuple[str, type[BaseModel]]] = {
    EventType.CONTEXT_ASSEMBLED.value: ("resources", ContextResource),
    EventType.PLAN_CREATED.value: ("steps", PlanStep),
    EventType.PLAN_CHANGED.value: ("added_steps", PlanStep),
}
MAX_LOCK_WAIT = "2s"
MAX_STATEMENT_TIME = "5s"

_CODE = re.compile(r"\A[A-Za-z][A-Za-z0-9_.]{0,127}\Z")


class GapKind(str, Enum):
    EVENT_REFUSED = "EVENT_REFUSED"
    EVENT_UNREGISTERED = "EVENT_UNREGISTERED"
    FIELD_MISSING = "FIELD_MISSING"
    NOT_OBSERVABLE = "NOT_OBSERVABLE"
    RUN_INCOMPLETE = "RUN_INCOMPLETE"
    EVALUATION_REFUSED = "EVALUATION_REFUSED"
    RUN_CONTRADICTORY = "RUN_CONTRADICTORY"
    UNEXPLAINED_FAILURE = "UNEXPLAINED_FAILURE"
    TOOL_UNDECLARED = "TOOL_UNDECLARED"
    TOTALS_MISMATCH = "TOTALS_MISMATCH"
    AGENT_CALL_FAILED = "AGENT_CALL_FAILED"


RUN_STATE_KINDS = {
    GapKind.RUN_INCOMPLETE.value: Completeness.INCOMPLETE.value,
    GapKind.RUN_CONTRADICTORY.value: Completeness.CONTRADICTORY.value,
}


@dataclass(frozen=True)
class GapOccurrence:
    kind: GapKind
    code: str
    stage: str
    source_key: str
    run_id: str | None = None
    tenant_id: str | None = None
    agent_version_id: str | None = None
    profile_version: str | None = None
    adapter_version: str | None = None

    def __post_init__(self) -> None:
        if not _CODE.match(self.code):
            raise ValueError("a coverage gap code must be a stable name")


@dataclass(frozen=True)
class GapTotal:
    kind: str
    code: str
    count: int
    first_seen: datetime
    last_seen: datetime
    example_run_id: str | None


@dataclass(frozen=True)
class RunGapState:
    run_id: str
    kind: str
    code: str
    recorded_at: datetime
    completeness: str | None
    still_current: bool


class CoverageGapRepository:
    def __init__(
        self, session: Session, *, clock: Callable[[], datetime] = utc_now
    ) -> None:
        self.session = session
        self._clock = clock

    def record(self, occurrences: Sequence[GapOccurrence]) -> int:
        if not occurrences:
            return 0

        now = self._clock()
        rows = [
            {
                "gap_id": new_id(),
                "tenant_id": item.tenant_id,
                "kind": item.kind.value,
                "code": item.code,
                "stage": item.stage,
                "agent_version_id": item.agent_version_id,
                "profile_version": item.profile_version,
                "adapter_version": item.adapter_version,
                "run_id": item.run_id,
                "occurred_at": now,
                "source_key": item.source_key,
            }
            for item in occurrences
        ]
        statement = (
            _dialect_insert(self.session)(CoverageGapOccurrence)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["kind", "code", "source_key"])
            .returning(CoverageGapOccurrence.gap_id)
        )
        return len(self.session.execute(statement).scalars().all())

    def totals(
        self,
        *,
        tenant_id: str | None = None,
        unowned: bool = False,
        limit: int = 100,
    ) -> list[GapTotal]:
        count = func.count().label("occurrences")
        statement = (
            _tenant_scope(
                select(
                    CoverageGapOccurrence.kind,
                    CoverageGapOccurrence.code,
                    count,
                    func.min(CoverageGapOccurrence.occurred_at),
                    func.max(CoverageGapOccurrence.occurred_at),
                    func.min(CoverageGapOccurrence.run_id),
                ),
                CoverageGapOccurrence,
                tenant_id,
                unowned,
            )
            .group_by(CoverageGapOccurrence.kind, CoverageGapOccurrence.code)
            .order_by(count.desc(), CoverageGapOccurrence.kind, CoverageGapOccurrence.code)
            .limit(limit)
        )
        return [GapTotal(*row) for row in self.session.execute(statement)]

    def run_states(
        self,
        *,
        tenant_id: str | None = None,
        unowned: bool = False,
        limit: int = 100,
    ) -> list[RunGapState]:
        statement = (
            _tenant_scope(
                select(
                    CoverageGapOccurrence.run_id,
                    CoverageGapOccurrence.kind,
                    CoverageGapOccurrence.code,
                    CoverageGapOccurrence.occurred_at,
                    Run.completeness,
                )
                .outerjoin(Run, Run.run_id == CoverageGapOccurrence.run_id)
                .where(CoverageGapOccurrence.kind.in_(sorted(RUN_STATE_KINDS))),
                CoverageGapOccurrence,
                tenant_id,
                unowned,
            )
            .order_by(
                CoverageGapOccurrence.occurred_at.desc(),
                CoverageGapOccurrence.run_id,
                CoverageGapOccurrence.code,
            )
            .limit(limit)
        )
        return [
            RunGapState(
                run_id=run_id,
                kind=kind,
                code=code,
                recorded_at=recorded_at,
                completeness=current,
                still_current=current == RUN_STATE_KINDS[kind],
            )
            for run_id, kind, code, recorded_at, current in self.session.execute(statement)
        ]


def _unknown_names(model: type[BaseModel], values: Any, prefix: str) -> set[str]:
    if not isinstance(values, dict) or "unknown_fields" not in model.model_fields:
        return set()

    return {
        f"{prefix}.{name}"
        for name in values.get("unknown_fields") or ()
        if isinstance(name, str)
        and name != "unknown_fields"
        and name in model.model_fields
        and values.get(name) is None
    }


def declared_unknown_fields(event_type: str, payload: Any) -> tuple[str, ...]:
    model = payload_model(event_type)

    if model is None:
        return ()

    names = _unknown_names(model, payload, event_type)

    nested = NESTED_UNKNOWNS.get(event_type)

    if nested is not None and isinstance(payload, dict):
        field, item_model = nested

        for item in payload.get(field) or ():
            names |= _unknown_names(item_model, item, f"{event_type}.{field}")

    return tuple(sorted(names))


def gaps_of_event(event: Event) -> list[GapOccurrence]:
    if event.registration is not None:
        return [
            GapOccurrence(
                kind=GapKind.EVENT_UNREGISTERED,
                code=NAMESPACED_TYPE_CODE,
                stage=STAGE_STORAGE,
                source_key=event.event_id,
            )
        ]

    return [
        GapOccurrence(
            kind=GapKind.FIELD_MISSING,
            code=name,
            stage=STAGE_STORAGE,
            source_key=event.event_id,
        )
        for name in declared_unknown_fields(event.event_type, event.payload)
    ]


def gaps_of_run(
    run_id: str, value: str | None, causes: Iterable[str]
) -> list[GapOccurrence]:
    kinds = {state: GapKind(kind) for kind, state in RUN_STATE_KINDS.items()}
    kind = kinds.get(value or "")

    if kind is None:
        return []

    return [
        GapOccurrence(
            kind=kind, code=code, stage=STAGE_COMPLETENESS, source_key=run_id
        )
        for code in sorted(set(causes))
    ]


def _profile_versions(
    session: Session, agent_version_id: str | None
) -> tuple[str | None, str | None]:
    if agent_version_id is None:
        return None, None
    return AgentProfileRepository(session).latest_versions(agent_version_id)


def _of_run(
    session: Session, run: Run, occurrences: Iterable[GapOccurrence]
) -> list[GapOccurrence]:
    profile_version, adapter_version = _profile_versions(
        session, run.agent_version_id
    )
    return [
        GapOccurrence(
            kind=item.kind,
            code=item.code,
            stage=item.stage,
            source_key=item.source_key,
            run_id=run.run_id,
            tenant_id=run.tenant_id,
            agent_version_id=run.agent_version_id,
            profile_version=profile_version,
            adapter_version=adapter_version,
        )
        for item in occurrences
    ]


def _log_failure(error: BaseException) -> None:
    log_event(
        logger,
        logging.WARNING,
        "coverage gap could not be recorded",
        error_type=type(error).__name__,
        component="coverage-gaps",
    )


def _set_local(session: Session, name: str, value: str) -> None:
    session.execute(
        text("SELECT set_config(:name, :value, true)"), {"name": name, "value": value}
    )


def _limit_waits(session: Session) -> str | None:
    if session.get_bind().dialect.name != "postgresql":
        return None

    previous = session.scalar(text("SELECT current_setting('lock_timeout')"))
    _set_local(session, "lock_timeout", MAX_LOCK_WAIT)
    return str(previous)


def _limit_transaction(session: Session) -> None:
    if _limit_waits(session) is not None:
        _set_local(session, "statement_timeout", MAX_STATEMENT_TIME)


def record_with_run(
    session: Session, run: Run, occurrences: Sequence[GapOccurrence]
) -> None:
    if occurrences:
        _record_in_savepoint(session, run, lambda: occurrences)


def _record_in_savepoint(
    session: Session, run: Run, find: Callable[[], Sequence[GapOccurrence]]
) -> None:
    session.flush()

    try:
        with session.begin_nested():
            previous = _limit_waits(session)
            occurrences = find()

            if occurrences:
                CoverageGapRepository(session).record(
                    _of_run(session, run, occurrences)
                )

            if previous is not None:
                _set_local(session, "lock_timeout", previous)
    except Exception as error:
        _log_failure(error)


def _undeclared_tool(
    session: Session, run: Run, tool_name: str
) -> list[GapOccurrence]:
    declared = AgentProfileRepository(session).latest_tool_names(
        str(run.agent_version_id)
    )

    if declared is None or tool_name in declared:
        return []

    return [
        GapOccurrence(
            kind=GapKind.TOOL_UNDECLARED,
            code=TOOL_NOT_IN_PROFILE,
            stage=STAGE_STORAGE,
            source_key=raw_sha256(json.dumps([run.run_id, tool_name]).encode("utf-8")),
        )
    ]


def tool_outside_names_was_used(
    session: Session, agent_version_id: str, names: Iterable[str]
) -> bool:
    """Whether a stored run of this version used a tool that is not in ``names``.

    The stored steps are read, not the TOOL_UNDECLARED gaps. A gap does not
    name the tool, and none is recorded while a version has no profile.
    """
    tool_name = Event.payload["tool_name"].as_string()
    found = session.scalar(
        select(Event.event_id)
        .join(Run, Run.run_id == Event.run_id)
        .where(
            Run.agent_version_id == agent_version_id,
            Event.event_type.in_(sorted(TOOL_USE_TYPES)),
            Event.registration.is_(None),
            or_(tool_name.is_(None), tool_name.not_in(sorted(names))),
        )
        .limit(1)
    )
    return found is not None


def record_undeclared_tool(session: Session, run: Run, event: Event) -> None:
    if (
        event.event_type not in TOOL_USE_TYPES
        or event.registration is not None
        or run.agent_version_id is None
    ):
        return

    tool_name = (event.payload or {}).get("tool_name")

    if isinstance(tool_name, str):
        _record_in_savepoint(
            session, run, lambda: _undeclared_tool(session, run, tool_name)
        )


def _is_refused_event(request: AgentCallAttempt) -> bool:
    return (
        request.detail_code == DetailCode.STEP_REFUSED.value
        or request.detail_field == "claimed_stop_code"
    )


def _failed_call(session: Session, run: Run) -> list[GapOccurrence]:
    first = session.scalar(
        select(AgentCallAttempt)
        .where(
            AgentCallAttempt.run_id == run.run_id,
            AgentCallAttempt.failure_code.is_not(None),
        )
        .order_by(AgentCallAttempt.attempt_number)
        .limit(1)
    )

    if first is None or _is_refused_event(first):
        return []

    return [
        GapOccurrence(
            kind=GapKind.AGENT_CALL_FAILED,
            code=str(first.failure_code),
            stage=STAGE_EXECUTION,
            source_key=raw_sha256(str(run.run_id).encode("utf-8")),
        )
    ]


def record_failed_call(session: Session, run: Run) -> None:
    _record_in_savepoint(session, run, lambda: _failed_call(session, run))


def raw_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _claimed_run_id(raw: bytes) -> str | None:
    try:
        document = json.loads(raw)
    except (ValueError, RecursionError):
        return None

    value = document.get("run_id") if isinstance(document, dict) else None

    if (
        isinstance(value, str)
        and 0 < len(value) <= MAX_ID_LENGTH
        and value.isprintable()
    ):
        return value
    return None


class RefusedEventLedger:
    def __init__(self, session_factory: Callable[[], Any]) -> None:
        self._session_factory = session_factory

    def record(self, raw: bytes, *, code: str, stage: str) -> None:
        try:
            occurrence = GapOccurrence(
                kind=GapKind.EVENT_REFUSED,
                code=code,
                stage=stage,
                source_key=raw_sha256(raw),
            )
            run_id = _claimed_run_id(raw)

            with self._session_factory() as session:
                _limit_transaction(session)
                run = None if run_id is None else session.get(Run, run_id)
                rows = (
                    [occurrence]
                    if run is None
                    else _of_run(session, run, [occurrence])
                )
                CoverageGapRepository(session).record(rows)
        except Exception as error:
            _log_failure(error)


def record_capability_gaps(
    session_factory: Callable[[], Any], plan: Any, *, tenant_id: str | None
) -> None:
    gaps = plan.metadata.get("capability_gaps") or ()

    if not gaps:
        return

    try:
        with session_factory() as session:
            _limit_transaction(session)
            _version, adapter_version = _profile_versions(
                session, plan.to_agent_version_id
            )
            CoverageGapRepository(session).record(
                [
                    GapOccurrence(
                        kind=GapKind.NOT_OBSERVABLE,
                        code=gap["code"],
                        stage=STAGE_TRIGGER,
                        source_key=plan.plan_id,
                        tenant_id=tenant_id,
                        agent_version_id=plan.to_agent_version_id,
                        profile_version=plan.metadata["agent_profile"][
                            "profile_version"
                        ],
                        adapter_version=adapter_version,
                    )
                    for gap in gaps
                ]
            )
    except Exception as error:
        _log_failure(error)


def record_evaluation_refusal(
    session_factory: Callable[[], Any],
    error: BaseException,
    *,
    stage: str,
    source_key: str | None = None,
    tenant_id: str | None = None,
    agent_version_id: str | None = None,
    plan_id: str | None = None,
) -> None:
    code = refusal_code_of(error)

    if code is None:
        return

    try:
        with session_factory() as session:
            _limit_transaction(session)
            plan = (
                None
                if plan_id is None
                else session.get(PersistedEvaluationPlan, plan_id)
            )

            if plan is not None:
                tenant_id = plan.tenant_id
                agent_version_id = plan.to_agent_version_id

            version = (
                None
                if agent_version_id is None
                else session.get(AgentVersion, agent_version_id)
            )

            if version is not None and version.tenant_id != tenant_id:
                version = None

            known_id = None if version is None else version.agent_version_id
            profile_version, adapter_version = _profile_versions(session, known_id)
            CoverageGapRepository(session).record(
                [
                    GapOccurrence(
                        kind=GapKind.EVALUATION_REFUSED,
                        code=code.value,
                        stage=stage,
                        source_key=source_key or new_id(),
                        tenant_id=tenant_id,
                        agent_version_id=known_id,
                        profile_version=profile_version,
                        adapter_version=adapter_version,
                    )
                ]
            )
    except Exception as failure:
        _log_failure(failure)


__all__ = [
    "CoverageGapRepository",
    "GapKind",
    "GapOccurrence",
    "GapTotal",
    "RefusedEventLedger",
    "RunGapState",
    "STAGE_AGENT_OUTPUT",
    "STAGE_EXECUTION",
    "STAGE_TRIGGER",
    "declared_unknown_fields",
    "gaps_of_event",
    "gaps_of_run",
    "raw_sha256",
    "record_evaluation_refusal",
    "record_failed_call",
    "record_undeclared_tool",
    "record_with_run",
]
