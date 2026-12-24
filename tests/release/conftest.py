"""Fixtures for the release-evaluation vertical-slice tests.

Storage is an in-memory SQLite database, matching the project's existing
storage-test convention. PostgreSQL-specific behaviour is therefore **not**
covered here; see ``deepseek_2.md`` for that limitation.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import ai_eval_platform.memory.models  # noqa: F401  (registers its table)
from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.domain import (
    EvaluationCriteria,
    EvaluationTarget,
)
from ai_eval_platform.evaluation.evaluators.retrieval import RetrievalEvaluator
from ai_eval_platform.planning import (
    AgentDescriptor,
    ChangeDescription,
    ComponentChange,
    DatasetDescriptor,
    EvaluationPlanner,
    EvaluationPlan,
)
from ai_eval_platform.planning.planner import PlanRequest
from ai_eval_platform.planning.strategies import (
    AGENTIC_RAG_REQUIREMENT_METRICS,
    AgenticRAGStrategy,
    StrategyRegistry,
)
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Base,
    Dataset,
    DatasetVersion,
    EvaluationCase,
)

AGENT_ID = "agent-1"
BASELINE_VERSION = "v1"
CANDIDATE_VERSION = "v2"
DATASET_ID = "ds"
DATASET_VERSION_ID = "ds-1"

COVERED_REQUIREMENT_TYPES = frozenset(
    {
        "answer_correctness",
        "groundedness",
        "ranking_quality",
        "retrieval_latency",
        "retrieval_recall",
    }
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RetrievalWithExpectedSources:
    """Run the real retrieval evaluator with declared expected resources."""

    metric_name = "retrieval"

    def __init__(self, expected: tuple[str, ...]) -> None:
        self._expected = tuple(expected)
        self._evaluator = RetrievalEvaluator()

    def evaluate(self, target):
        criteria = target.criteria
        return self._evaluator.evaluate(
            EvaluationTarget(
                run_id=target.run_id,
                context=target.context,
                criteria=EvaluationCriteria(
                    expected_output=(
                        criteria.expected_output if criteria is not None else None
                    ),
                    expected_context_sources=self._expected,
                ),
            )
        )


def with_declared_retrieval_sources(
    evaluators,
    expected: tuple[str, ...] = ("doc-1", "doc-2"),
):
    """Declare ground truth for retrieval in tests that are not about the gate."""
    return tuple(
        RetrievalWithExpectedSources(expected)
        if evaluator.metric_name == "retrieval"
        else evaluator
        for evaluator in evaluators
    )


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)

    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture()
def session_factory(engine):
    """Sessions over the shared in-memory connection, serialized.

    ``StaticPool`` gives every ``Session`` the *same* DBAPI connection -- that is
    what keeps an in-memory database alive between sessions -- but it does not
    make that connection safe to use from two threads at once. ``sqlite3``
    raises ``cannot commit transaction - SQL statements in progress`` (or
    ``InterfaceError``) when it happens, and afterwards every commit on that
    connection fails, so a worker thread that hits it never recovers.

    The change-trigger and outbox-relay suites both run a worker against this
    factory, so the collision used to surface as a load-sensitive timeout. The
    lock makes the interleaving impossible rather than merely unlikely.

    It is re-entrant so a session opened inside another in the same thread
    cannot deadlock; it would still be wrong to nest them, because they would
    share one connection's transaction state.
    """
    lock = threading.RLock()

    @contextmanager
    def factory():
        with lock:
            session = Session(engine, autoflush=False, expire_on_commit=False)
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

    #: Exposed so a test that must touch the engine directly can take the same
    #: lock instead of racing the worker.
    factory.lock = lock

    return factory


@pytest.fixture()
def seeded(session_factory):
    """Register the agent, both versions, the dataset, and two cases."""
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Agent One"))
        session.add(
            AgentVersion(
                agent_version_id=BASELINE_VERSION,
                agent_id=AGENT_ID,
                version=BASELINE_VERSION,
            )
        )
        session.add(
            AgentVersion(
                agent_version_id=CANDIDATE_VERSION,
                agent_id=AGENT_ID,
                version=CANDIDATE_VERSION,
            )
        )
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set"))
        session.add(
            DatasetVersion(
                dataset_version_id=DATASET_VERSION_ID,
                dataset_id=DATASET_ID,
                version="1",
                case_count=10,
            )
        )
        for case_id, external_case_id, question, expected_answer in (
            ("case-1", "q1", "What is 2 + 2?", "4"),
            ("case-2", "q2", "What is 3 + 3?", "6"),
            ("case-3", "q3", "What is 4 + 4?", "8"),
            ("case-4", "q4", "What is 5 + 5?", "10"),
            ("case-5", "q5", "What is 6 + 6?", "12"),
            ("case-6", "q6", "What is 7 + 7?", "14"),
            ("case-7", "q7", "What is 8 + 8?", "16"),
            ("case-8", "q8", "What is 9 + 9?", "18"),
            ("case-9", "q9", "What is 10 + 10?", "20"),
            ("case-10", "q10", "What is 11 + 11?", "22"),
        ):
            session.add(
                EvaluationCase(
                    case_id=case_id,
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=external_case_id,
                    question=question,
                    expected_answer=expected_answer,
                )
            )

        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)

    return True


def build_changes() -> ChangeDescription:
    return ChangeDescription(
        change_id="change-1",
        agent_id=AGENT_ID,
        from_agent_version_id=BASELINE_VERSION,
        to_agent_version_id=CANDIDATE_VERSION,
        changes=(
            ComponentChange(
                component="retriever",
                change_type="retriever",
                operation="modified",
                source="version_diff",
                before_fingerprint="fp-before",
                after_fingerprint="fp-after",
            ),
        ),
        completeness="complete",
    )


def build_dataset(**overrides) -> DatasetDescriptor:
    payload = dict(
        dataset_version_id=DATASET_VERSION_ID,
        dataset_id=DATASET_ID,
        capabilities_covered=frozenset({"retrieval", "grounding"}),
        requirement_types_covered=COVERED_REQUIREMENT_TYPES,
        quality_status="validated",
        validation_evidence_refs=("ev-1",),
        is_active=True,
        metrics_covered=frozenset(
            metric
            for req_type in COVERED_REQUIREMENT_TYPES
            for metric in AGENTIC_RAG_REQUIREMENT_METRICS.get(req_type, ())
        ),
    )
    payload.update(overrides)
    return DatasetDescriptor(**payload)


def build_plan(
    *,
    allowed_version_ids: tuple[str, ...] | None = None,
) -> EvaluationPlan:
    planner = EvaluationPlanner(StrategyRegistry([AgenticRAGStrategy()]))

    return planner.plan(
        PlanRequest(
            agent=AgentDescriptor(
                agent_id=AGENT_ID,
                agent_type="agentic_rag",
                capabilities=frozenset({"retrieval", "grounding"}),
            ),
            changes=build_changes(),
            datasets=[build_dataset()],
            allowed_dataset_version_ids=allowed_version_ids,
        )
    )


@pytest.fixture()
def plan(seeded):
    return build_plan()
