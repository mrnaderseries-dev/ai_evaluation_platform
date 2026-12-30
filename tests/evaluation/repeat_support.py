"""What a test needs to get a repeat: a listener that asks the real rule, and a profile that allows it."""

from __future__ import annotations

from ai_eval_platform.evaluation.question_repeats import decide_request
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository

READ_ONLY = {"tools": [{"name": "lookup", "effect": "READ"}]}
NOTHING_KNOWN = {"tools": []}


class RuleListener:
    def __init__(self, harmless=True):
        self.harmless = harmless
        self.sent = 1
        self.failed = None

    def request_failed(self, failed):
        self.failed = failed
        return decide_request(failed, harmless=self.harmless, requests_sent=1).repeat

    def may_repeat(self):
        allowed = decide_request(self.failed, harmless=self.harmless, requests_sent=self.sent).repeat
        self.sent += allowed
        return allowed


def declare(factory, number="1", versions=("v1", "v2"), **content):
    profile = AgentProfile(profile_version=number, visibility_level="V3", **(content or READ_ONLY))
    with factory() as session:
        for version in versions:
            AgentProfileRepository(session).create(version, profile)
