from __future__ import annotations

from enum import Enum
from typing import TypeVar

E = TypeVar("E", bound=BaseException)


class RefusalCode(str, Enum):
    AGENT_VERSION_NOT_FOUND = "AGENT_VERSION_NOT_FOUND"
    TENANT_MISMATCH = "TENANT_MISMATCH"
    PARENT_VERSION_NOT_FOUND = "PARENT_VERSION_NOT_FOUND"
    AGENT_TYPE_MISSING = "AGENT_TYPE_MISSING"
    PROFILE_MISSING = "PROFILE_MISSING"
    NO_CHANGE_DETECTED = "NO_CHANGE_DETECTED"
    PLAN_NOT_READY = "PLAN_NOT_READY"
    PLAN_HAS_COVERAGE_GAPS = "PLAN_HAS_COVERAGE_GAPS"
    METRIC_NEEDS_CASE_OUTCOMES = "METRIC_NEEDS_CASE_OUTCOMES"
    POLICY_NOT_PINNED = "POLICY_NOT_PINNED"
    METRIC_NOT_AVAILABLE = "METRIC_NOT_AVAILABLE"
    NO_MEASURABLE_METRIC = "NO_MEASURABLE_METRIC"
    NO_DATASET_SELECTED = "NO_DATASET_SELECTED"
    DATASET_NOT_FINALIZED = "DATASET_NOT_FINALIZED"
    CASE_COUNT_MISMATCH = "CASE_COUNT_MISMATCH"
    NO_CASES = "NO_CASES"
    CASE_TEXT_CHANGED = "CASE_TEXT_CHANGED"
    RUN_INPUTS_CHANGED = "RUN_INPUTS_CHANGED"
    WRITE_HANDLING_MISSING = "WRITE_HANDLING_MISSING"


def refused(error: E, code: RefusalCode) -> E:
    setattr(error, "refusal_code", code)
    return error


def refusal_code_of(error: BaseException | None) -> RefusalCode | None:
    seen: set[int] = set()

    while error is not None and id(error) not in seen:
        code = getattr(error, "refusal_code", None)

        if isinstance(code, RefusalCode):
            return code
        seen.add(id(error))
        error = error.__cause__

    return None


__all__ = ["RefusalCode", "refusal_code_of", "refused"]
