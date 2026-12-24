"""One definition per event class, one class object per import path.

Three policy events were previously defined twice: once with a loose
``dict`` payload in ``agent_behavior_events`` and once with a typed payload in
``policy_events``. Two classes with the same name meant ``event_validator``
could validate against a different schema than a test or a producer imported,
so this module pins the single definition and the identity of both paths.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from ai_eval_platform.schemas.events import (
    agent_behavior_events,
    policy_events,
)

DUPLICATED_NAMES = (
    "BehaviorRuleTriggeredEvent",
    "HumanReviewCompletedEvent",
    "HumanReviewRequestedEvent",
)

EVENTS_ROOT = Path(policy_events.__file__).resolve().parent


@pytest.mark.parametrize("name", DUPLICATED_NAMES)
def test_the_two_import_paths_are_the_same_class(name):
    from_policy = getattr(policy_events, name)
    from_behavior = getattr(agent_behavior_events, name)

    assert from_policy is from_behavior


@pytest.mark.parametrize("name", DUPLICATED_NAMES)
def test_each_class_is_defined_exactly_once_in_the_package(name):
    defining_modules = []

    for path in sorted(EVENTS_ROOT.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))

        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == name:
                defining_modules.append(path.name)

    assert defining_modules == ["policy_events.py"]


def test_the_validator_uses_the_same_class_objects():
    from ai_eval_platform.ingestion import event_validator

    for name in DUPLICATED_NAMES:
        assert event_validator.EVENT_MODELS[
            getattr(policy_events, name).model_fields["event_type"].default
        ] is getattr(policy_events, name)
