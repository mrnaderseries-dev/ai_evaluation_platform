"""A groundedness plan is now satisfiable — and still fails closed when it is not.

Before the engines existed, a plan declaring ``groundedness`` could never be
completed by the production executor: no evaluator for the metric was
configured, so the executor refused the plan and the completion barrier would
have reported ``.metric:groundedness``. That was correct behaviour with an
honest reason, but it meant groundedness plans were unsatisfiable by
construction.

These tests run the real production path — ``EvaluationPlanExecutor`` invoking
an agent, persisting runs and events, then evaluating them — against a real
HTTP judge. Nothing is scripted except the agent's answers; the groundedness
score comes from the judge, over a socket, through the same code a deployment
would use.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.engines.openai_compatible import (
    ENV_BASE_URL,
    ENV_JUDGE_MODEL,
)
from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    EvaluationPlanExecutor,
    evaluators_from_environment,
)
from ai_eval_platform.evaluation.errors import EvaluationConfigurationError
from ai_eval_platform.release import (
    CompletionBarrierError,
    ReleaseEvaluationService,
    ReleaseExecutionError,
)
from ai_eval_platform.storage.models import (
    EvaluationResult,
    PersistedEvidenceBundle,
    PolicyDecision,
    Run,
)

from tests.evaluation.stub_inference_server import StubInferenceServer
from tests.release.conftest import (
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
    with_declared_retrieval_sources,
)

CANDIDATE_COMPONENT = f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}"


class _AnsweringInvoker:
    """A real invoker: answers from a table and reports the telemetry it used.

    ``context_resources``/``context_contents`` and ``citations`` are what make
    ``retrieval``, ``groundedness`` and ``citation`` measurable. The contents
    are the retrieved text — without them groundedness is legitimately
    unmeasurable and the plan could not be satisfied at all.
    """

    def __init__(self) -> None:
        self.answers = {
            "What is 2 + 2?": "4",
            "What is 3 + 3?": "6",
            "What is 4 + 4?": "8",
            "What is 5 + 5?": "10",
            "What is 6 + 6?": "12",
            "What is 7 + 7?": "14",
            "What is 8 + 8?": "16",
            "What is 9 + 9?": "18",
            "What is 10 + 10?": "20",
            "What is 11 + 11?": "22",
        }
        self.calls: list[str] = []

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        self.calls.append(question)

        return AgentAnswer(
            content=self.answers.get(question, "unknown"),
            latency_ms=120,
            model_name="stub-model",
            model_version="1",
            model_provider="stub",
            input_tokens=40,
            output_tokens=8,
            context_resources=("doc-1", "doc-2"),
            context_contents=(
                "The answer to the question is 4.",
                "The answer to the question is 6.",
            ),
            citations=("doc-1",),
        )


def _service(session_factory, *, evaluators, invoker=None) -> ReleaseEvaluationService:
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(
            invoker=invoker or _AnsweringInvoker(),
            evaluators=with_declared_retrieval_sources(evaluators),
        ),
    )


def _environ(server: StubInferenceServer) -> dict[str, str]:
    return {ENV_BASE_URL: server.base_url, ENV_JUDGE_MODEL: "stub-judge"}


def _count(session_factory, model) -> int:
    with session_factory() as session:
        return len(list(session.scalars(select(model))))


# -- the fix: a groundedness plan completes ------------------------------


def test_a_groundedness_plan_reaches_a_decision_with_a_real_judge(
    session_factory, seeded
):
    plan = build_plan()

    assert "groundedness" in {
        metric
        for requirement in plan.requirements
        for metric in requirement.required_metrics
    }

    with StubInferenceServer(chat_reply="1.0") as server:
        service = _service(
            session_factory, evaluators=evaluators_from_environment(_environ(server))
        )

        result = service.run(plan, idempotency_key="grounded-ok")

    assert result.outcome == "allowed"
    assert service.completion_barrier_report(result.execution_id).satisfied

    with session_factory() as session:
        scores = {
            row.metric_name: row.score
            for row in session.scalars(select(EvaluationResult))
        }

    # The score came from the judge, not from a default.
    assert scores["groundedness"] == pytest.approx(1.0)


def test_the_judge_is_given_the_retrieved_text_not_the_identifiers(
    session_factory, seeded
):
    """The regression guard for the metric that graded ``doc-1``.

    A groundedness score is only meaningful if the judge can read what was
    retrieved. This asserts the prompt carries the chunk text and that the
    resource ids survive separately for retrieval recall.
    """
    with StubInferenceServer(chat_reply="1.0") as server:
        service = _service(
            session_factory, evaluators=evaluators_from_environment(_environ(server))
        )
        service.run(build_plan(), idempotency_key="grounded-text")

        (payload,) = server.payloads_for("/chat/completions")[:1]

    prompt = payload["messages"][0]["content"]
    context_block = prompt[
        prompt.index("<<<CONTEXT>>>") : prompt.index("<<<END CONTEXT>>>")
    ]

    assert "The answer to the question is 4." in context_block
    assert "The answer to the question is 6." in context_block
    # Identifiers are not context: with text available, the judge never sees
    # "doc-1" in the block it grades.
    assert "doc-1" not in context_block
    assert "doc-2" not in context_block



def test_the_judge_is_asked_once_per_persisted_run(session_factory, seeded):
    invoker = _AnsweringInvoker()

    with StubInferenceServer(chat_reply="0.8") as server:
        service = _service(
            session_factory,
            evaluators=evaluators_from_environment(_environ(server)),
            invoker=invoker,
        )
        service.run(build_plan(), idempotency_key="grounded-calls")

        judge_calls = server.payloads_for("/chat/completions")

    # Two versions x ten cases = twenty runs, each graded once.
    assert len(invoker.calls) == 20
    assert len(judge_calls) == 20


def test_a_partial_judge_score_is_recorded_as_given(session_factory, seeded):
    with StubInferenceServer(chat_reply="0.4") as server:
        service = _service(
            session_factory, evaluators=evaluators_from_environment(_environ(server))
        )
        result = service.run(build_plan(), idempotency_key="grounded-low")

    with session_factory() as session:
        groundedness = [
            row
            for row in session.scalars(select(EvaluationResult))
            if row.metric_name == "groundedness"
        ]

    assert groundedness
    assert all(row.score == pytest.approx(0.4) for row in groundedness)
    # The barrier checks that the metric was measured, not that it was high;
    # the threshold belongs to the policy engine, which decided on its own.
    assert service.completion_barrier_report(result.execution_id).satisfied


# -- it still fails closed ----------------------------------------------


def test_an_agent_that_reports_only_identifiers_blocks_the_release(
    session_factory, seeded
):
    """No retrieved text means no groundedness — and that must block, not pass.

    Before the content contract, this exact shape was measured as if it were
    grounded: the judge was handed ``doc-1`` and whatever it answered was
    recorded as a success.
    """

    class IdentifiersOnlyInvoker(_AnsweringInvoker):
        def invoke(self, *, agent_id, agent_version_id, agent_version, question):
            self.calls.append(question)

            return AgentAnswer(
                content=self.answers.get(question, "unknown"),
                latency_ms=120,
                model_name="stub-model",
                context_resources=("doc-1", "doc-2"),
                citations=("doc-1",),
                # deliberately no context_contents
            )

    with StubInferenceServer(chat_reply="1.0") as server:
        service = _service(
            session_factory,
            evaluators=evaluators_from_environment(_environ(server)),
            invoker=IdentifiersOnlyInvoker(),
        )

        with pytest.raises(CompletionBarrierError) as excinfo:
            service.run(build_plan(), idempotency_key="grounded-ids-only")

        assert server.payloads_for("/chat/completions") == []

    assert (
        f"{CANDIDATE_COMPONENT}.unmeasured:groundedness"
        in excinfo.value.unmet_requirements
    )
    assert _count(session_factory, PolicyDecision) == 0


def test_an_unconfigured_deployment_refuses_the_plan_before_asking_the_agent(
    session_factory, seeded
):
    invoker = _AnsweringInvoker()
    service = _service(
        session_factory, evaluators=evaluators_from_environment({}), invoker=invoker
    )

    # The release service wraps executor failures; the cause stays attached.
    with pytest.raises(ReleaseExecutionError) as excinfo:
        service.run(build_plan(), idempotency_key="grounded-unconfigured")

    assert isinstance(excinfo.value.__cause__, EvaluationConfigurationError)
    message = str(excinfo.value)
    assert "groundedness" in message
    assert "AI_EVAL_JUDGE_MODEL" in message

    # Nothing was invoked and nothing was measured, so nothing can be decided.
    assert invoker.calls == []
    assert _count(session_factory, Run) == 0
    assert _count(session_factory, PolicyDecision) == 0


def test_an_unreadable_judge_reply_blocks_the_release(session_factory, seeded):
    """The judge answered, but not with a score: that is not a pass."""
    with StubInferenceServer(
        chat_reply="The answer appears to be well supported by the context."
    ) as server:
        service = _service(
            session_factory, evaluators=evaluators_from_environment(_environ(server))
        )

        with pytest.raises(CompletionBarrierError) as excinfo:
            service.run(build_plan(), idempotency_key="grounded-prose")

    unmet = excinfo.value.unmet_requirements
    assert f"{CANDIDATE_COMPONENT}.unmeasured:groundedness" in unmet
    assert f"{CANDIDATE_COMPONENT}.metric:groundedness" not in unmet

    assert _count(session_factory, PersistedEvidenceBundle) == 0
    assert _count(session_factory, PolicyDecision) == 0


def test_an_unreachable_judge_blocks_the_release(session_factory, seeded):
    server = StubInferenceServer(chat_reply="1.0").start()
    environ = _environ(server)
    server.stop()

    service = _service(
        session_factory, evaluators=evaluators_from_environment(environ)
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(build_plan(), idempotency_key="grounded-down")

    assert (
        f"{CANDIDATE_COMPONENT}.unmeasured:groundedness"
        in excinfo.value.unmet_requirements
    )
    assert _count(session_factory, PolicyDecision) == 0


def test_an_erroring_judge_endpoint_blocks_the_release(session_factory, seeded):
    with StubInferenceServer(chat_status=500, chat_body="upstream exploded") as server:
        service = _service(
            session_factory, evaluators=evaluators_from_environment(_environ(server))
        )

        with pytest.raises(CompletionBarrierError) as excinfo:
            service.run(build_plan(), idempotency_key="grounded-500")

    assert (
        f"{CANDIDATE_COMPONENT}.unmeasured:groundedness"
        in excinfo.value.unmet_requirements
    )
