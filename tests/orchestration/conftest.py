"""Fixtures for the signal-driven orchestration tests.

Storage is the release slice's in-memory SQLite database; the PostgreSQL
division is reported separately (``migrations/0008`` is verified by the
gated integration suite, not here).

The detectors used below are real ``Detector`` implementations driven through
the production ``execute_detector`` path, and their signals go through the
production persistence helper — nothing in these tests replaces the pipeline
with a mock.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from pydantic import BaseModel

from ai_eval_platform.monitoring.detectors.base import Detector, DetectorPolicy
from ai_eval_platform.monitoring.detectors.inputs import ScopedDetectorInput
from ai_eval_platform.monitoring.signals import (
    LatencyAnomalyPayload,
    Signal,
    SignalScope,
    SignalType,
)
from ai_eval_platform.orchestration import (
    DetectorBinding,
    OrchestrationRequirements,
    SignalDrivenOrchestrator,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    AGENT_ID,
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
    engine,
    plan,
    seeded,
    session_factory,
    utcnow,
)
from tests.release.test_release_slice import correct_answers


class ScriptedDetector(Detector[ScopedDetectorInput, DetectorPolicy]):
    """A real detector with scripted findings, not a mock of the pipeline."""

    def __init__(
        self,
        name: str = "scripted",
        *,
        findings: int = 1,
        fail: bool = False,
        events: list[tuple[str, Any]] | None = None,
    ) -> None:
        self._name = name
        self._findings = findings
        self._fail = fail
        self.events = events if events is not None else []
        self.policy = DetectorPolicy(enabled=True)

    @property
    def name(self) -> str:
        return self._name

    def detect(self, input_data: ScopedDetectorInput) -> list[Signal]:
        self.events.append(("detect", self._name))

        if self._fail:
            raise RuntimeError("detector exploded")

        if not self._findings:
            return []

        evaluation_run_id = input_data.evaluation_run_id
        detected_at = datetime.now(timezone.utc)

        return [
            Signal(
                signal_id=f"sig-{self._name}-{evaluation_run_id}-{index}",
                agent_id=input_data.agent_id,
                signal_type=SignalType.LATENCY_ANOMALY,
                scope=SignalScope.EVALUATION,
                evaluation_run_id=evaluation_run_id,
                detected_at=detected_at,
                payload=LatencyAnomalyPayload(
                    metric="latency_ms",
                    observed_value=900.0 + index,
                    expected_value=300.0,
                    deviation=600.0,
                    threshold=100.0,
                    baseline_window="p95",
                ),
            )
            for index in range(self._findings)
        ]


def evaluation_input(context: Any) -> BaseModel | None:
    """Scope a detector to the first evaluation run of the execution."""
    if not context.evaluation_run_ids:
        return None
    return ScopedDetectorInput(
        agent_id=context.agent_id,
        evaluation_run_id=context.evaluation_run_ids[0],
    )


def binding(
    name: str = "drift",
    *,
    findings: int = 1,
    fail: bool = False,
    events: list[tuple[str, Any]] | None = None,
    input_factory=evaluation_input,
) -> DetectorBinding:
    return DetectorBinding(
        name=name,
        detector=ScriptedDetector(
            name, findings=findings, fail=fail, events=events
        ),
        input_factory=input_factory,
    )


def requirements_for(
    plan_obj: Any,
    *,
    detectors: tuple[DetectorBinding, ...] = (),
    require_rca: bool | None = None,
    declare_ci: bool = False,
    require_ci: bool = False,
) -> OrchestrationRequirements:
    return OrchestrationRequirements.for_plan(
        plan_obj,
        detector_names=tuple(item.name for item in detectors),
        require_rca=require_rca,
        declare_ci=declare_ci,
        require_ci=require_ci,
    )


def make_orchestrator(
    session_factory,
    plan_obj,
    *,
    detectors: tuple[DetectorBinding, ...] = (),
    require_rca: bool | None = None,
    declare_ci: bool = False,
    require_ci: bool = False,
    ci_result=None,
    stages=None,
    answers=None,
) -> SignalDrivenOrchestrator:
    return SignalDrivenOrchestrator(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(
            answers=answers if answers is not None else correct_answers()
        ),
        requirements=requirements_for(
            plan_obj,
            detectors=detectors,
            require_rca=require_rca,
            declare_ci=declare_ci,
            require_ci=require_ci,
        ),
        detectors=detectors,
        stages=stages,
        ci_result=ci_result,
    )


@pytest.fixture()
def detector_events() -> list[tuple[str, Any]]:
    return []


@pytest.fixture()
def clock():
    return utcnow
