from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode, DetailCode
from ai_eval_platform.schemas.events.lifecycle_events import (
    FAILED_STOP_REASONS,
    ClaimedStopCode,
    StopReason,
)


class Experiment(StrEnum):
    CONTROL_CASE = "CONTROL_CASE"
    SAME_CASE = "SAME_CASE"
    OTHER_VERSION = "OTHER_VERSION"


MAX_REQUESTS = {
    Experiment.CONTROL_CASE: 1,
    Experiment.SAME_CASE: 3,
    Experiment.OTHER_VERSION: 2,
}
ORDER = (Experiment.CONTROL_CASE, Experiment.SAME_CASE, Experiment.OTHER_VERSION)


class FailingVersion(StrEnum):
    NEW = "NEW"
    OLD = "OLD"


class ControlKind(StrEnum):
    ANSWERED_BEFORE = "ANSWERED_BEFORE"
    NOT_ASKED_BEFORE = "NOT_ASKED_BEFORE"
    NONE = "NONE"


class RequestOutcome(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    NO_RESULT = "NO_RESULT"


class StatementOrigin(StrEnum):
    SAID = "SAID"
    SAID_WITH_STEPS = "SAID_WITH_STEPS"
    OBSERVED = "OBSERVED"


WEAKEST_ORIGIN_FIRST = (
    StatementOrigin.SAID,
    StatementOrigin.SAID_WITH_STEPS,
    StatementOrigin.OBSERVED,
)


class VerdictCode(StrEnum):
    SUSPECT_ENVIRONMENT = "SUSPECT_ENVIRONMENT"
    SUSPECT_NEW_VERSION = "SUSPECT_NEW_VERSION"
    SUSPECT_OLD_VERSION = "SUSPECT_OLD_VERSION"
    SUSPECT_VERSION_NEVER_WORKED = "SUSPECT_VERSION_NEVER_WORKED"
    SUSPECT_OLD_DEFECT_OR_CASE = "SUSPECT_OLD_DEFECT_OR_CASE"
    SUSPECT_UNSTABLE = "SUSPECT_UNSTABLE"
    NOT_REPRODUCED = "NOT_REPRODUCED"
    UNKNOWN = "UNKNOWN"


class InvestigationStop(StrEnum):
    VERDICT_FOUND = "VERDICT_FOUND"
    NO_VERDICT_POSSIBLE = "NO_VERDICT_POSSIBLE"
    LIMIT_REACHED = "LIMIT_REACHED"
    CONTRADICTORY_INPUT = "CONTRADICTORY_INPUT"


@dataclass(frozen=True)
class SeenFailure:
    failure_code: AgentFailureCode | None = None
    stop_reason: StopReason | None = None
    claimed_stop_code: ClaimedStopCode | None = None
    detail_code: DetailCode | None = None
    steps_agree: bool = False


@dataclass(frozen=True)
class ExperimentResult:
    experiment: Experiment
    outcome: RequestOutcome
    failure: SeenFailure | None = None


@dataclass(frozen=True)
class Knowledge:
    original: SeenFailure
    failing_version: FailingVersion
    control_kind: ControlKind
    results: tuple[ExperimentResult, ...] = ()


@dataclass(frozen=True)
class ExperimentCount:
    sent: int = 0
    passed: int = 0
    same_failure: int = 0
    other_failure: int = 0
    no_result: int = 0

    @property
    def answered(self) -> str:
        return f"{self.passed} of {self.sent}"

    @property
    def failed_the_same_way(self) -> str:
        return f"{self.same_failure} of {self.sent}"


@dataclass(frozen=True)
class Verdict:
    code: VerdictCode
    origin: StatementOrigin
    same_case: ExperimentCount = ExperimentCount()
    other_version: ExperimentCount = ExperimentCount()
    control_case: ExperimentCount = ExperimentCount()

    @property
    def cases_answered(self) -> str:
        return self._cases(sum(case.passed > 0 for case in self._tried))

    @property
    def cases_failed_the_same_way(self) -> str:
        return self._cases(
            sum(case.same_failure == case.sent for case in self._tried)
        )

    @property
    def _tried(self) -> tuple[ExperimentCount, ...]:
        return tuple(case for case in (self.same_case, self.control_case) if case.sent)

    def _cases(self, number: int) -> str:
        return f"{number} of {len(self._tried)}"


@dataclass(frozen=True)
class NextStep:
    experiment: Experiment | None
    stop: InvestigationStop | None = None


def _is_optional(value: object, kind: type) -> bool:
    return value is None or isinstance(value, kind)


def _is_said_by_the_agent(failure: SeenFailure) -> bool:
    return (
        failure.claimed_stop_code is not None
        or failure.stop_reason is StopReason.STEP_LIMIT
    )


def is_usable_failure(failure: object) -> bool:
    if not isinstance(failure, SeenFailure) or not isinstance(failure.steps_agree, bool):
        return False
    if not (
        _is_optional(failure.failure_code, AgentFailureCode)
        and _is_optional(failure.stop_reason, StopReason)
        and _is_optional(failure.claimed_stop_code, ClaimedStopCode)
        and _is_optional(failure.detail_code, DetailCode)
    ):
        return False
    if failure.stop_reason is not None and failure.stop_reason not in FAILED_STOP_REASONS:
        return False
    if _is_said_by_the_agent(failure):
        return _is_usable_statement(failure)
    if failure.steps_agree:
        return False
    return failure.failure_code is not None or failure.stop_reason is not None


def _is_usable_statement(failure: SeenFailure) -> bool:
    if failure.failure_code is not None or failure.detail_code is not None:
        return False
    return failure.claimed_stop_code is None or failure.stop_reason in (
        None,
        StopReason.AGENT_ERROR,
    )


def _is_usable_result(result: object) -> bool:
    if (
        not isinstance(result, ExperimentResult)
        or not isinstance(result.experiment, Experiment)
        or not isinstance(result.outcome, RequestOutcome)
    ):
        return False
    if result.outcome is RequestOutcome.FAILED:
        return is_usable_failure(result.failure)
    return result.failure is None


def _contradicts_itself(known: Knowledge) -> bool:
    if (
        not is_usable_failure(known.original)
        or not isinstance(known.failing_version, FailingVersion)
        or not isinstance(known.control_kind, ControlKind)
        or not isinstance(known.results, tuple)
        or not all(_is_usable_result(result) for result in known.results)
    ):
        return True
    if known.control_kind is ControlKind.NONE and _sent(
        known, Experiment.CONTROL_CASE
    ):
        return True
    return any(
        _sent(known, experiment) > most for experiment, most in MAX_REQUESTS.items()
    )


def _sent(known: Knowledge, experiment: Experiment) -> int:
    return sum(result.experiment is experiment for result in known.results)


def _is_same_kind(first: SeenFailure, second: SeenFailure | None) -> bool:
    return second is not None and replace(first, steps_agree=False) == replace(
        second, steps_agree=False
    )


def _count(known: Knowledge, experiment: Experiment) -> ExperimentCount:
    results = [item for item in known.results if item.experiment is experiment]
    failed = [item for item in results if item.outcome is RequestOutcome.FAILED]
    same = sum(_is_same_kind(known.original, item.failure) for item in failed)
    return ExperimentCount(
        sent=len(results),
        passed=sum(item.outcome is RequestOutcome.PASSED for item in results),
        same_failure=same,
        other_failure=len(failed) - same,
        no_result=sum(item.outcome is RequestOutcome.NO_RESULT for item in results),
    )


def _failing_version_code(known: Knowledge) -> VerdictCode:
    if known.failing_version is FailingVersion.NEW:
        return VerdictCode.SUSPECT_NEW_VERSION
    return VerdictCode.SUSPECT_OLD_VERSION


def _is_unstable(same_case: ExperimentCount) -> bool:
    return same_case.passed > 0 and same_case.same_failure > 0


def _code_after_comparison(
    same_case: ExperimentCount,
    other_version: ExperimentCount,
    *,
    other_answers: VerdictCode,
    both_fail: VerdictCode,
) -> VerdictCode:
    every_comparison = MAX_REQUESTS[Experiment.OTHER_VERSION]

    if same_case.same_failure != MAX_REQUESTS[Experiment.SAME_CASE]:
        return VerdictCode.UNKNOWN
    if other_version.passed == every_comparison:
        return other_answers
    if other_version.same_failure == every_comparison:
        return both_fail
    return VerdictCode.UNKNOWN


def _code_with_passing_control(
    known: Knowledge, same_case: ExperimentCount, other_version: ExperimentCount
) -> VerdictCode:
    if _is_unstable(same_case):
        return VerdictCode.SUSPECT_UNSTABLE
    if same_case.passed == MAX_REQUESTS[Experiment.SAME_CASE]:
        return VerdictCode.NOT_REPRODUCED
    return _code_after_comparison(
        same_case,
        other_version,
        other_answers=_failing_version_code(known),
        both_fail=VerdictCode.SUSPECT_OLD_DEFECT_OR_CASE,
    )


def _code_with_failing_control(
    known: Knowledge, same_case: ExperimentCount, other_version: ExperimentCount
) -> VerdictCode:
    if known.control_kind is ControlKind.ANSWERED_BEFORE:
        return VerdictCode.SUSPECT_ENVIRONMENT
    if _is_unstable(same_case):
        return VerdictCode.SUSPECT_UNSTABLE
    return _code_after_comparison(
        same_case,
        other_version,
        other_answers=VerdictCode.SUSPECT_VERSION_NEVER_WORKED,
        both_fail=VerdictCode.SUSPECT_ENVIRONMENT,
    )


def _code(
    known: Knowledge,
    same_case: ExperimentCount,
    other_version: ExperimentCount,
    control_case: ExperimentCount,
) -> VerdictCode:
    if control_case.passed:
        return _code_with_passing_control(known, same_case, other_version)
    if control_case.same_failure:
        return _code_with_failing_control(known, same_case, other_version)
    return VerdictCode.UNKNOWN


def _origin_of_failure(failure: SeenFailure) -> StatementOrigin:
    if not _is_said_by_the_agent(failure):
        return StatementOrigin.OBSERVED
    if failure.steps_agree:
        return StatementOrigin.SAID_WITH_STEPS
    return StatementOrigin.SAID


def _origin(known: Knowledge, code: VerdictCode) -> StatementOrigin:
    if code is VerdictCode.NOT_REPRODUCED:
        return StatementOrigin.OBSERVED

    origins = {_origin_of_failure(known.original)} | {
        _origin_of_failure(result.failure)
        for result in known.results
        if result.failure is not None and _is_same_kind(known.original, result.failure)
    }
    return min(origins, key=WEAKEST_ORIGIN_FIRST.index)


def decide_verdict(known: Knowledge) -> Verdict:
    if _contradicts_itself(known):
        return Verdict(VerdictCode.UNKNOWN, StatementOrigin.SAID)

    same_case = _count(known, Experiment.SAME_CASE)
    other_version = _count(known, Experiment.OTHER_VERSION)
    control_case = _count(known, Experiment.CONTROL_CASE)
    code = _code(known, same_case, other_version, control_case)
    return Verdict(
        code, _origin(known, code), same_case, other_version, control_case
    )


def _next_in_order(
    known: Knowledge, has_other_version: bool
) -> Experiment | None:
    for experiment in ORDER:
        if experiment is Experiment.OTHER_VERSION and not has_other_version:
            continue
        if _sent(known, experiment) < MAX_REQUESTS[experiment]:
            return experiment
    return None


def _can_still_decide(
    known: Knowledge, requests_left: int, has_other_version: bool
) -> bool:
    if decide_verdict(known).code is not VerdictCode.UNKNOWN:
        return True

    experiment = _next_in_order(known, has_other_version)

    if experiment is None or requests_left == 0:
        return False

    return any(
        _can_still_decide(
            replace(known, results=(*known.results, possible)),
            requests_left - 1,
            has_other_version,
        )
        for possible in (
            ExperimentResult(experiment, RequestOutcome.PASSED),
            ExperimentResult(experiment, RequestOutcome.FAILED, known.original),
        )
    )


def _is_whole_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def next_experiment(
    known: Knowledge, *, requests_left: int, has_other_version: bool
) -> NextStep:
    if (
        _contradicts_itself(known)
        or not _is_whole_number(requests_left)
        or not isinstance(has_other_version, bool)
    ):
        return NextStep(None, InvestigationStop.CONTRADICTORY_INPUT)
    if decide_verdict(known).code is not VerdictCode.UNKNOWN:
        return NextStep(None, InvestigationStop.VERDICT_FOUND)
    if not _can_still_decide(known, sum(MAX_REQUESTS.values()), has_other_version):
        return NextStep(None, InvestigationStop.NO_VERDICT_POSSIBLE)
    if not _can_still_decide(known, requests_left, has_other_version):
        return NextStep(None, InvestigationStop.LIMIT_REACHED)
    return NextStep(_next_in_order(known, has_other_version))


class InvestigationReason(StrEnum):
    CAN_BE_COMPARED = "CAN_BE_COMPARED"
    ACCESS_OR_ADDRESS = "ACCESS_OR_ADDRESS"
    RATE_LIMITED = "RATE_LIMITED"
    CAUSE_NOT_NAMED = "CAUSE_NOT_NAMED"
    AGENT_ANSWERED = "AGENT_ANSWERED"
    PLATFORM_STOPPED = "PLATFORM_STOPPED"
    STEP_REFUSED = "STEP_REFUSED"
    CONTRADICTORY_CODES = "CONTRADICTORY_CODES"
    CODE_WITHOUT_DECISION = "CODE_WITHOUT_DECISION"
    NOT_PROVEN_HARMLESS_FAILING_VERSION = "NOT_PROVEN_HARMLESS_FAILING_VERSION"
    NOT_PROVEN_HARMLESS_OTHER_VERSION = "NOT_PROVEN_HARMLESS_OTHER_VERSION"
    UNDECLARED_TOOL_USED = "UNDECLARED_TOOL_USED"
    CASE_LIMIT_REACHED = "CASE_LIMIT_REACHED"
    JOB_LIMIT_REACHED = "JOB_LIMIT_REACHED"


NOT_INVESTIGATED_REASONS = frozenset(InvestigationReason) - {
    InvestigationReason.CAN_BE_COMPARED
}


@dataclass(frozen=True)
class Worth:
    investigate: bool
    reason: InvestigationReason


_WORTH_BY_FAILURE_CODE = {
    AgentFailureCode.CONNECTION_FAILED: InvestigationReason.CAN_BE_COMPARED,
    AgentFailureCode.CONNECTION_LOST: InvestigationReason.CAN_BE_COMPARED,
    AgentFailureCode.SERVICE_UNAVAILABLE: InvestigationReason.CAN_BE_COMPARED,
    AgentFailureCode.SERVER_ERROR: InvestigationReason.CAN_BE_COMPARED,
    AgentFailureCode.REQUEST_REJECTED: InvestigationReason.CAN_BE_COMPARED,
    AgentFailureCode.INVALID_RESPONSE: InvestigationReason.CAN_BE_COMPARED,
    AgentFailureCode.PLATFORM_TIMEOUT: InvestigationReason.CAN_BE_COMPARED,
    AgentFailureCode.AUTH_REJECTED: InvestigationReason.ACCESS_OR_ADDRESS,
    AgentFailureCode.ENDPOINT_NOT_FOUND: InvestigationReason.ACCESS_OR_ADDRESS,
    AgentFailureCode.RATE_LIMITED: InvestigationReason.RATE_LIMITED,
    AgentFailureCode.UNKNOWN: InvestigationReason.CAUSE_NOT_NAMED,
}
_WORTH_BY_CLAIMED_CODE = {
    ClaimedStopCode.CONTEXT_LIMIT: InvestigationReason.CAN_BE_COMPARED,
    ClaimedStopCode.INVALID_STEPS: InvestigationReason.CAN_BE_COMPARED,
    ClaimedStopCode.MODEL_UNAVAILABLE: InvestigationReason.CAN_BE_COMPARED,
    ClaimedStopCode.TOOL_UNAVAILABLE: InvestigationReason.CAN_BE_COMPARED,
}
_WORTH_BY_STOP_REASON = {
    StopReason.STEP_LIMIT: InvestigationReason.CAN_BE_COMPARED,
    StopReason.TIMEOUT: InvestigationReason.CAUSE_NOT_NAMED,
    StopReason.INVALID_OUTPUT: InvestigationReason.CAUSE_NOT_NAMED,
    StopReason.AGENT_ERROR: InvestigationReason.CAUSE_NOT_NAMED,
    StopReason.COMPLETED: InvestigationReason.AGENT_ANSWERED,
    StopReason.AGENT_REFUSED: InvestigationReason.AGENT_ANSWERED,
    StopReason.CANCELLED: InvestigationReason.PLATFORM_STOPPED,
    StopReason.WORKER_LOST: InvestigationReason.PLATFORM_STOPPED,
}
_WORTH_BY_DETAIL_CODE = {
    DetailCode.EMPTY_BODY: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.NOT_UTF8: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.NOT_JSON: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.NOT_AN_OBJECT: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.WRONG_TYPE: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.EMPTY_VALUE: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.MISSING_FIELD: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.OUT_OF_RANGE: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.UNKNOWN_VALUE: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.CONFLICTING_FIELDS: InvestigationReason.CAN_BE_COMPARED,
    DetailCode.STEP_REFUSED: InvestigationReason.STEP_REFUSED,
}
_ENDED_WITHOUT_A_FAILURE_OF_THE_AGENT = frozenset(
    {InvestigationReason.AGENT_ANSWERED, InvestigationReason.PLATFORM_STOPPED}
)


def _decided(table: dict, code: object) -> InvestigationReason:
    return table.get(code, InvestigationReason.CODE_WITHOUT_DECISION)


def _worth_of_codes(failure: SeenFailure) -> InvestigationReason:
    if failure.claimed_stop_code is not None:
        return _decided(_WORTH_BY_CLAIMED_CODE, failure.claimed_stop_code)
    if failure.failure_code is None:
        return _decided(_WORTH_BY_STOP_REASON, failure.stop_reason)

    by_code = _decided(_WORTH_BY_FAILURE_CODE, failure.failure_code)

    if by_code is InvestigationReason.CAN_BE_COMPARED and failure.detail_code is not None:
        return _decided(_WORTH_BY_DETAIL_CODE, failure.detail_code)
    return by_code


def _worth_reason(failure: SeenFailure) -> InvestigationReason:
    if failure == SeenFailure():
        return InvestigationReason.CAUSE_NOT_NAMED
    if isinstance(failure, SeenFailure) and isinstance(failure.stop_reason, StopReason):
        by_stop = _decided(_WORTH_BY_STOP_REASON, failure.stop_reason)
        if by_stop in _ENDED_WITHOUT_A_FAILURE_OF_THE_AGENT:
            return by_stop
    if not is_usable_failure(failure):
        return InvestigationReason.CONTRADICTORY_CODES
    return _worth_of_codes(failure)


def worth_investigating(failure: SeenFailure) -> Worth:
    reason = _worth_reason(failure)
    return Worth(reason is InvestigationReason.CAN_BE_COMPARED, reason)


__all__ = [
    "MAX_REQUESTS",
    "NOT_INVESTIGATED_REASONS",
    "ORDER",
    "ControlKind",
    "Experiment",
    "ExperimentCount",
    "ExperimentResult",
    "FailingVersion",
    "InvestigationReason",
    "InvestigationStop",
    "Knowledge",
    "NextStep",
    "RequestOutcome",
    "SeenFailure",
    "StatementOrigin",
    "Verdict",
    "VerdictCode",
    "Worth",
    "decide_verdict",
    "is_usable_failure",
    "next_experiment",
    "worth_investigating",
]
