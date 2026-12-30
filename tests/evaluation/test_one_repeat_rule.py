"""Only one place knows which failures may be repeated, and it reads stored text with care."""

from __future__ import annotations

import ast
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

import ai_eval_platform
from ai_eval_platform.evaluation.agent_failure import AgentFailureCode
from ai_eval_platform.evaluation.question_repeats import decide_stored_request
from ai_eval_platform.evaluation.repeat_policy import RepeatReason
from ai_eval_platform.storage.models import AgentCallAttempt

SOURCE = Path(ai_eval_platform.__file__).parent
NOT_CODE = "scratchpad"
THE_RULE = "evaluation/repeat_policy.py"
STATUS_TO_CODE = "evaluation/agent_failure.py"
REPEATABLE = frozenset({
    429, 500, 502, 503, "RATE_LIMITED", "SERVER_ERROR", "SERVICE_UNAVAILABLE", "CONNECTION_FAILED", "CONNECTION_LOST",
})
OLD_RULES = re.compile(r"\b(never_repeated|RETRYABLE_STATUSES)\b")
LISTS = (ast.Set, ast.List, ast.Tuple, ast.Dict, ast.BoolOp, ast.Compare, ast.MatchOr)
NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)


def modules():
    return [path for path in SOURCE.rglob("*.py") if path.relative_to(SOURCE).parts[0] != NOT_CODE]


def _named(tree):
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and not isinstance(node.value, bool):
            found.add(node.value)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.Name):
            found.add(node.id)
    return found


def second_lists(text):
    return [
        node.lineno
        for node in ast.walk(ast.parse(text))
        if isinstance(node, LISTS) and len(_named(node) & REPEATABLE) > 1
    ]


def test_no_other_module_lists_codes_that_may_be_repeated():
    found = {
        path.relative_to(SOURCE).as_posix(): lines
        for path in modules()
        if (lines := second_lists(path.read_text(encoding="utf-8-sig")))
    }
    assert set(found) == {THE_RULE, STATUS_TO_CODE}


def test_the_old_rules_are_gone():
    for path in modules():
        assert OLD_RULES.findall(path.read_text(encoding="utf-8")) == [], path


@pytest.mark.parametrize("text", [
    "AGAIN = frozenset({429, 503})",
    "AGAIN = [AgentFailureCode.CONNECTION_LOST, AgentFailureCode.RATE_LIMITED]",
    "AGAIN = ('SERVER_ERROR', 'CONNECTION_FAILED')",
    "again = status == 500 or status == 502",
    "again = {502: True, 503: True}",
])
def test_a_second_list_would_be_found(text):
    assert second_lists(text) == [1]


def _row(**values):
    return AgentCallAttempt(**{"started_at": NOW, "ended_at": NOW, "agent_version_id": "v1", **values})


@pytest.mark.parametrize("values", [
    {"failure_code": "A_CODE_OF_TOMORROW", "http_status": 503, "reached_agent": "MAYBE"},
    {"failure_code": "SERVICE_UNAVAILABLE", "http_status": 503, "reached_agent": "PERHAPS"},
    {"failure_code": "WORKER_LOST", "reached_agent": "PERHAPS"},
    {"failure_code": "service_unavailable", "http_status": 503, "reached_agent": "NO"},
    {"failure_code": "SERVICE_UNAVAILABLE", "http_status": 999, "reached_agent": "NO"},
    {"failure_code": None, "http_status": 200, "reached_agent": "YES"},
    {"failure_code": None, "reached_agent": "YES"},
])
def test_an_unknown_value_or_an_answer_is_never_repeated(values):
    found = decide_stored_request(_row(**values), harmless=True, requests_sent=1)
    assert (found.repeat, found.reason) == (False, RepeatReason.NEVER_REPEATED)


@pytest.mark.parametrize("values", [
    {"failure_code": "WORKER_LOST"},
    {"failure_code": "WORKER_LOST", "http_status": 200, "reached_agent": "YES"},
    {"ended_at": None},
    {"failure_code": "SERVICE_UNAVAILABLE", "http_status": 503},
])
def test_a_lost_result_and_an_unknown_reach_are_repeated_only_when_harmless(values):
    reasons = [
        decide_stored_request(_row(**values), harmless=harmless, requests_sent=1).reason for harmless in (True, False)
    ]
    assert reasons == [RepeatReason.HARMLESS_PASSING_FAILURE, RepeatReason.NOT_PROVEN_HARMLESS]


def test_every_code_of_the_platform_is_judged_from_its_stored_text():
    repeated = {
        code.value
        for code in AgentFailureCode
        for status in (None, 429, 500, 503)
        if decide_stored_request(
            _row(failure_code=code.value, http_status=status, reached_agent="MAYBE"), harmless=True, requests_sent=1
        ).repeat
    }
    assert repeated == REPEATABLE - {429, 500, 502, 503}
