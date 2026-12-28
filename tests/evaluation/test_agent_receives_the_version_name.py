"""The agent gets the registered name of a version next to its id."""

from __future__ import annotations

import pytest

from ai_eval_platform.release.domain import plan_content_hash
from ai_eval_platform.storage.models import AgentVersion

from tests.evaluation.test_plan_executor import (
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    RecordingInvoker,
    executor_for,
    plan,
    seeded,
)

__all__ = ["plan", "seeded"]
NAMES = {BASELINE_VERSION: "3.0.0", CANDIDATE_VERSION: "1.0.0"}


class NamedInvoker(RecordingInvoker):
    def __init__(self):
        super().__init__()
        self.sent = set()

    def invoke(self, *, agent_version_id, agent_version, **kwargs):
        self.sent.add((agent_version_id, agent_version))
        return super().invoke(agent_version_id=agent_version_id, agent_version=agent_version, **kwargs)


@pytest.fixture()
def named(session_factory, plan):
    with session_factory() as session:
        for version_id, name in NAMES.items():
            session.get(AgentVersion, version_id).version = name
    return plan


def sent(session_factory, plan):
    invoker = NamedInvoker()
    executor_for(plan, invoker).execute(plan=plan, execution_id="exec-1", session_factory=session_factory)
    return invoker.sent


@pytest.mark.parametrize("ids_in_the_plan", [True, False])
def test_a_plan_that_holds_only_ids_sends_the_registered_names(session_factory, named, ids_in_the_plan):
    named.metadata.pop("from_version", None)
    named.metadata.pop("to_version", None)
    if ids_in_the_plan:
        named.metadata.update(from_version=BASELINE_VERSION, to_version=CANDIDATE_VERSION)
    before = plan_content_hash(named.model_dump(mode="json"))
    assert sent(session_factory, named) == set(NAMES.items())
    assert plan_content_hash(named.model_dump(mode="json")) == before


def test_a_name_in_the_plan_is_sent_as_it_is(session_factory, named):
    named.metadata.update(from_version="old", to_version="new")
    assert sent(session_factory, named) == {(BASELINE_VERSION, "old"), (CANDIDATE_VERSION, "new")}
