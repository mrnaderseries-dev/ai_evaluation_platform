"""Per-metric thresholds: a measured score finally decides something.

Before this rule, the policy engine decided on one number — the pass rate of
cases whose evaluators set ``passed`` — and ``exact_match`` was the only
evaluator that ever set it. ``groundedness`` and ``semantic_similarity`` were
measured, recorded, reported by the completion barrier as *measured*, and then
ignored: a candidate could be completely ungrounded and still be released.

``PolicyRules.metric_thresholds`` closes that path. These tests hold the rule to
the three properties that make it a gate rather than decoration:

* a mean below the threshold blocks;
* a metric the threshold names but that nothing measured also blocks — otherwise
  declaring a threshold would *weaken* the gate by skipping the check;
* a deployment that declares no thresholds keeps its previous behaviour exactly.

The last three tests run the real production path (``ReleaseEvaluationService``
with ``EvaluationPlanExecutor`` and a socket-level judge), because a rule that
only works in a unit test is not a release gate.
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
from ai_eval_platform.policy.engine import (
    ExecutionStatus,
    MetricMeasurement,
    PolicyRules,
    PolicySubject,
    evaluate_release_policy,
)
from ai_eval_platform.release import ReleaseEvaluationService
from ai_eval_platform.storage.models import PolicyDecision

from tests.evaluation.stub_inference_server import StubInferenceServer
from tests.release.conftest import (
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
    with_declared_retrieval_sources,
)

CANDIDATE_COMPONENT = f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}"

# A ruleset with thresholds is a policy change, so it carries its own version.
THRESHOLDED_VERSION = "2.0.0"

# Everything build_plan() declares except the metric under test is explicitly
# waived, so each test isolates one gate. An unwaived release-critical score
# metric is a configuration gap that now blocks (see the last tests).
DECLARED_SCORE_METRICS = frozenset(
    {
        "citation",
        "exact_match",
        "groundedness",
        "retrieval",
        "semantic_similarity",
        "tool_usage",
    }
)


def _rules(**thresholds: float) -> PolicyRules:
    return PolicyRules(
        policy_version=THRESHOLDED_VERSION,
        metric_thresholds=dict(thresholds),
        ungated_metrics=DECLARED_SCORE_METRICS - set(thresholds),
    )


def _measurement(
    metric_name: str = "groundedness",
    *,
    mean_score: float | None = 0.42,
    measured_rows: int = 2,
    total_rows: int = 2,
) -> MetricMeasurement:
    return MetricMeasurement(
        metric_name=metric_name,
        measured_rows=measured_rows,
        total_rows=total_rows,
        mean_score=mean_score,
    )


def _subject(**overrides) -> PolicySubject:
    payload = dict(
        execution_status=ExecutionStatus.COMPLETED,
        candidate_version_id=CANDIDATE_VERSION,
        baseline_version_id=None,
        total_cases=5,
        passed_cases=2,
        failed_cases=0,
        candidate_evidence_count=1,
        baseline_evidence_count=0,
        evidence_version_mismatches=(),
        evidence_validation_status="valid",
        evidence_completeness_status="complete",
        metric_measurements=(_measurement(),),
    )
    payload.update(overrides)
    return PolicySubject(**payload)


# -- the rule itself ------------------------------------------------------


def test_a_low_measured_score_blocks_the_release():
    evaluation = evaluate_release_policy(
        _subject(), 1.0, None, rules=_rules(groundedness=0.7)
    )

    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "metric_below_threshold"
    assert evaluation.missing_requirements == ("metric.threshold:groundedness",)

    (reason,) = evaluation.reasons
    assert "groundedness" in reason
    # The reason states the observed mean, the row count behind it, and the bar.
    assert "0.4200" in reason
    assert "0.7000" in reason
    assert "2 successful measurement(s)" in reason

    observed = evaluation.metrics["metric_thresholds"]["groundedness"]
    assert observed == {
        "threshold": 0.7,
        "mean_score": pytest.approx(0.42),
        "measured_rows": 2,
        "total_rows": 2,
        # The registry's reading of the number travels with the observation, so
        # a decision records what the threshold meant, not just its value.
        "unit": "ratio",
        "direction": "higher_is_better",
    }


def test_a_score_exactly_at_the_threshold_is_allowed():
    evaluation = evaluate_release_policy(
        _subject(metric_measurements=(_measurement(mean_score=0.7),)),
        1.0,
        None,
        rules=_rules(groundedness=0.7),
    )

    assert evaluation.outcome.value == "allowed"
    assert evaluation.rule_id == "all_requirements_satisfied"


def test_rows_that_did_not_succeed_are_not_a_measurement():
    """The metric has rows, but none of them established anything."""
    evaluation = evaluate_release_policy(
        _subject(
            metric_measurements=(
                _measurement(mean_score=None, measured_rows=0, total_rows=2),
            )
        ),
        1.0,
        None,
        rules=_rules(groundedness=0.7),
    )

    assert evaluation.outcome.value == "inconclusive"
    assert evaluation.rule_id == "metric_threshold_not_measured"
    assert evaluation.missing_requirements == ("metric.measured:groundedness",)


def test_a_threshold_for_a_metric_nobody_measured_blocks():
    """A declared threshold that nothing measured is an unenforced gate."""
    evaluation = evaluate_release_policy(
        _subject(metric_measurements=()),
        1.0,
        None,
        rules=_rules(groundedness=0.7),
    )

    assert evaluation.outcome.value == "inconclusive"
    assert evaluation.rule_id == "metric_threshold_not_measured"
    assert "groundedness" in evaluation.reasons[0]


def test_without_a_threshold_the_score_does_not_gate():
    """The default ruleset is unchanged: thresholds are an explicit decision."""
    subject = _subject(metric_measurements=(_measurement(mean_score=0.0),))

    assert evaluate_release_policy(subject, 1.0, None).outcome.value == "allowed"
    assert PolicyRules().metric_thresholds == {}


def test_every_failing_metric_is_named_in_a_stable_order():
    evaluation = evaluate_release_policy(
        _subject(
            metric_measurements=(
                _measurement("semantic_similarity", mean_score=0.2),
                _measurement("groundedness", mean_score=0.3),
            )
        ),
        1.0,
        None,
        rules=_rules(groundedness=0.9, semantic_similarity=0.9),
    )

    assert evaluation.outcome.value == "blocked"
    # Sorted by metric name, not by the order the measurements arrived in.
    assert evaluation.missing_requirements == (
        "metric.threshold:groundedness",
        "metric.threshold:semantic_similarity",
    )
    assert [reason.split("'")[1] for reason in evaluation.reasons] == [
        "groundedness",
        "semantic_similarity",
    ]


def test_the_threshold_rule_cannot_mask_an_evidence_rule():
    evaluation = evaluate_release_policy(
        _subject(
            evidence_validation_status="unknown",
            metric_measurements=(_measurement(mean_score=0.1),),
        ),
        1.0,
        None,
        rules=_rules(groundedness=0.7),
    )

    # Evidence problems are still resolved first: the release is blocked for the
    # reason that makes every later number untrustworthy.
    assert evaluation.rule_id == "evidence_not_validated"


def test_a_low_score_cannot_be_softened_into_review():
    evaluation = evaluate_release_policy(
        _subject(
            failed_cases=1,
            metric_measurements=(_measurement(mean_score=0.1),),
        ),
        1.0,
        None,
        rules=_rules(groundedness=0.7),
    )

    # ``review`` would let a human wave it through; a measured score below the
    # bar is a block, not an opinion request.
    assert evaluation.outcome.value == "blocked"
    assert evaluation.rule_id == "metric_below_threshold"


@pytest.mark.parametrize(
    "thresholds",
    [{"groundedness": 1.5}, {"groundedness": -0.1}, {"": 0.5}, {"   ": 0.5}],
)
def test_a_nonsensical_threshold_is_rejected(thresholds):
    with pytest.raises(ValueError):
        PolicyRules(metric_thresholds=thresholds)


# -- the production path --------------------------------------------------


class _AnsweringInvoker:
    """Two versions x two cases, answering from a table."""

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

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        return AgentAnswer(
            content=self.answers.get(question, "unknown"),
            latency_ms=120,
            model_name="stub-model",
            context_resources=("doc-1", "doc-2"),
            # Text, not identifiers: without it groundedness is unmeasurable.
            context_contents=(
                "The answer to the question is 4.",
                "The answer to the question is 6.",
            ),
            citations=("doc-1",),
        )


def _service(session_factory, *, evaluators, rules: PolicyRules):
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(
            invoker=_AnsweringInvoker(),
            evaluators=with_declared_retrieval_sources(evaluators),
        ),
        rules=rules,
    )


def _environ(server: StubInferenceServer) -> dict[str, str]:
    return {ENV_BASE_URL: server.base_url, ENV_JUDGE_MODEL: "stub-judge"}


def _thresholded_plan():
    """A plan pinned to the thresholded ruleset, as a real deployment would be."""
    return build_plan().model_copy(update={"policy_version": THRESHOLDED_VERSION})


def test_a_low_groundedness_score_blocks_a_real_release(session_factory, seeded):
    with StubInferenceServer(chat_reply="0.4") as server:
        service = _service(
            session_factory,
            evaluators=evaluators_from_environment(_environ(server)),
            rules=_rules(groundedness=0.7),
        )

        result = service.run(_thresholded_plan(), idempotency_key="threshold-low")

    # The barrier is satisfied: the metric *was* measured. The policy is what
    # refuses the release, which is the separation this change creates.
    assert service.completion_barrier_report(result.execution_id).satisfied
    assert result.outcome == "blocked"
    assert result.rule_id == "metric_below_threshold"
    assert "groundedness" in " ".join(result.reasons)

    with session_factory() as session:
        (decision,) = session.scalars(select(PolicyDecision))

    measured = {
        item["metric_name"]: item for item in decision.details["metric_measurements"]
    }

    assert measured["groundedness"]["mean_score"] == pytest.approx(0.4)
    assert measured["groundedness"]["measured_rows"] == 10
    assert decision.details["metric_thresholds"] == {"groundedness": 0.7}


def test_a_high_groundedness_score_allows_a_real_release(session_factory, seeded):
    with StubInferenceServer(chat_reply="0.9") as server:
        service = _service(
            session_factory,
            evaluators=evaluators_from_environment(_environ(server)),
            rules=_rules(groundedness=0.7),
        )

        result = service.run(_thresholded_plan(), idempotency_key="threshold-high")

    assert result.outcome == "allowed"
    assert result.rule_id == "all_requirements_satisfied"


def test_a_threshold_on_a_metric_this_plan_never_measures_blocks(
    session_factory, seeded
):
    """A gate for a metric nothing produces must not become a no-op."""
    with StubInferenceServer(chat_reply="0.9") as server:
        service = _service(
            session_factory,
            evaluators=evaluators_from_environment(_environ(server)),
            rules=_rules(semantic_similarity=0.8),
        )

        result = service.run(_thresholded_plan(), idempotency_key="threshold-absent")

    assert result.outcome == "inconclusive"
    assert result.rule_id == "metric_threshold_not_measured"
    assert "semantic_similarity" in " ".join(result.reasons)

    with session_factory() as session:
        (decision,) = session.scalars(select(PolicyDecision))

    assert "metric.measured:semantic_similarity" in (
        decision.details["missing_requirements"]
    )


def test_a_release_critical_metric_nobody_gated_blocks_a_real_release(
    session_factory, seeded
):
    """Value gating is on, and ``exact_match`` was left undecided.

    The barrier is satisfied — every declared metric *was* measured — and the
    release is still refused, because measuring without saying what "good" means
    is not a gate. The reason names the gap, and a non-score metric is not
    demanded.
    """
    with StubInferenceServer(chat_reply="0.9") as server:
        service = _service(
            session_factory,
            evaluators=evaluators_from_environment(_environ(server)),
            rules=_rules(groundedness=0.7).model_copy(
                update={"ungated_metrics": frozenset()}
            ),
        )

        result = service.run(_thresholded_plan(), idempotency_key="threshold-ungated")

    assert service.completion_barrier_report(result.execution_id).satisfied
    assert result.outcome == "blocked"
    assert result.rule_id == "metric_threshold_missing"

    missing = " ".join(result.reasons)
    assert "exact_match" in missing
    assert "retrieval" in missing
    assert "latency" not in missing

    with session_factory() as session:
        (decision,) = session.scalars(select(PolicyDecision))

    assert decision.rule_id == "metric_threshold_missing"
    assert "metric.threshold_missing:exact_match" in (
        decision.details["missing_requirements"]
    )
    assert "latency" in decision.details["release_critical_metrics"]
    assert decision.details["ungated_metrics"] == []


# -- which persisted field is comparable ----------------------------------


def test_a_score_metric_reads_the_score_column_not_a_count():
    """``citation`` records a count in ``metrics['value']`` and a ratio in score."""

    from ai_eval_platform.release.service import _metric_value

    class _Row:
        metric_name = "citation"
        score = 1.0
        metrics = {"status": "success", "value": 3.0}

    assert _metric_value(_Row()) == 1.0


class _CountedScoreRow:
    metric_name = "tool_usage"
    score = None
    metrics = {"status": "success", "value": 4.0}


def test_a_score_metric_without_a_score_is_not_a_measurement():
    """A tool *count* must never be averaged into a pass ratio."""

    from ai_eval_platform.release.service import _metric_value

    assert _metric_value(_CountedScoreRow()) is None


def test_latency_reads_its_millisecond_value():
    from ai_eval_platform.release.service import _metric_value

    class _LatencyRow:
        metric_name = "latency"
        score = None
        metrics = {"status": "success", "value": 512.0}

    assert _metric_value(_LatencyRow()) == 512.0
