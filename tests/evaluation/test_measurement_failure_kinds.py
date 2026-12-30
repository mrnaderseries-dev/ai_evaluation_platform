from __future__ import annotations

import socket
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager, suppress

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.domain import (
    Citation,
    ContextSource,
    EvaluationContext,
    EvaluationCriteria,
    EvaluationMeasurement,
    EvaluationStatus,
    EvaluationTarget,
    LatencyPhase,
)
from ai_eval_platform.evaluation.engines.embedding_similarity import (
    EmbeddingSimilarityEngine,
)
from ai_eval_platform.evaluation.engines.groundedness_judge import (
    GroundednessJudge,
)
from ai_eval_platform.evaluation.engines.openai_compatible import (
    OpenAICompatibleChatModel,
    OpenAICompatibleEmbedder,
)
from ai_eval_platform.evaluation.engines.protocols import (
    EngineResponseError,
    EngineTransportError,
)
from ai_eval_platform.evaluation.evaluators.citation import CitationEvaluator
from ai_eval_platform.evaluation.evaluators.exact_match import ExactMatchEvaluator
from ai_eval_platform.evaluation.evaluators.groundedness import (
    GroundednessEvaluator,
)
from ai_eval_platform.evaluation.evaluators.latency import LatencyEvaluator
from ai_eval_platform.evaluation.evaluators.retrieval import RetrievalEvaluator
from ai_eval_platform.evaluation.evaluators.semantic_similarity import (
    SemanticSimilarityEvaluator,
)
from ai_eval_platform.evaluation.evaluators.tool_usage import ToolUsageEvaluator
from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from ai_eval_platform.evaluation.result_mapper import measurement_to_result
from ai_eval_platform.evaluation.service import EvaluationService
from ai_eval_platform.storage.models import EvaluationResult, EvaluatorManifestRecord

from tests.evaluation.stub_inference_server import StubInferenceServer

Kind = MeasurementFailureKind

CONTEXT = ContextSource(
    source="retrieval",
    items=("doc-1",),
    contents=("Paris is the capital of France.",),
)


def _target(
    *,
    output: str | None = "Paris.",
    context_source: ContextSource | None = CONTEXT,
    criteria: EvaluationCriteria | None = None,
    latency_ms=None,
    latency_phases=(),
    citations=(),
) -> EvaluationTarget:
    return EvaluationTarget(
        run_id="run-1",
        context=EvaluationContext(
            input="q",
            output=output,
            context_source=context_source,
            latency_ms=latency_ms,
            latency_phases=latency_phases,
            citations=citations,
        ),
        criteria=criteria,
    )


def _assert_not_a_judgment(
    measurement: EvaluationMeasurement,
    target: EvaluationTarget,
    *,
    status: EvaluationStatus,
    kind: MeasurementFailureKind,
) -> None:
    assert measurement.status is status
    assert measurement.failure_kind is kind
    assert measurement.score is None
    assert measurement.passed is None

    result = measurement_to_result(measurement, target)

    assert result.metrics["status"] == status.value
    assert result.metrics["failure_kind"] == kind.value
    assert result.score is None
    assert result.passed is None


class _Model:
    def __init__(self, reply=None, error: Exception | None = None) -> None:
        self.reply = reply
        self.error = error

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        if self.error is not None:
            raise self.error
        return self.reply


def _groundedness(model) -> GroundednessEvaluator:
    return GroundednessEvaluator(GroundednessJudge(model))


@contextmanager
def _silent_server():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    accepted: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        listener.settimeout(0.1)
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except OSError:
                continue
            accepted.append(connection)

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()

    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}/v1"
    finally:
        stop.set()
        with suppress(OSError):
            listener.shutdown(socket.SHUT_RDWR)
        thread.join(timeout=2)
        for connection in accepted:
            connection.close()
        listener.close()
        assert not thread.is_alive(), "the test server thread did not stop"


def test_provider_error_from_an_http_failure():
    target = _target()

    with StubInferenceServer(chat_status=503, chat_body="overloaded") as server:
        model = OpenAICompatibleChatModel(base_url=server.base_url, model="m")
        measurement = _groundedness(model).evaluate(target)

    _assert_not_a_judgment(
        measurement, target, status=EvaluationStatus.ERROR, kind=Kind.PROVIDER_ERROR
    )
    assert measurement.error_type == "EngineTransportError"


def test_provider_error_from_an_unreachable_embedding_endpoint():
    target = _target(criteria=EvaluationCriteria(expected_output="Paris"))

    with StubInferenceServer(embedding_status=500, embedding_body="down") as server:
        embedder = OpenAICompatibleEmbedder(base_url=server.base_url, model="m")
        measurement = SemanticSimilarityEvaluator(
            EmbeddingSimilarityEngine(embedder)
        ).evaluate(target)

    _assert_not_a_judgment(
        measurement, target, status=EvaluationStatus.ERROR, kind=Kind.PROVIDER_ERROR
    )


def test_timeout_from_a_real_endpoint_that_never_answers():
    target = _target()

    with _silent_server() as base_url:
        model = OpenAICompatibleChatModel(base_url=base_url, model="m", timeout=0.3)
        measurement = _groundedness(model).evaluate(target)

    _assert_not_a_judgment(
        measurement, target, status=EvaluationStatus.ERROR, kind=Kind.TIMEOUT
    )
    assert measurement.error_type == "EngineTransportError"


@pytest.mark.parametrize(
    "raised",
    [
        TimeoutError("timed out"),
        socket.timeout("timed out"),
        urllib.error.URLError(TimeoutError("timed out")),
    ],
)
def test_timeout_is_classified_for_every_timeout_shape(monkeypatch, raised):
    def fake_urlopen(*args, **kwargs):
        raise raised

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    model = OpenAICompatibleChatModel(base_url="http://127.0.0.1:9/v1", model="m")

    with pytest.raises(EngineTransportError) as caught:
        model.generate("prompt")

    assert caught.value.failure_kind is Kind.TIMEOUT


def test_a_refused_connection_is_a_provider_error_not_a_timeout(monkeypatch):
    def fake_urlopen(*args, **kwargs):
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    model = OpenAICompatibleChatModel(base_url="http://127.0.0.1:9/v1", model="m")

    with pytest.raises(EngineTransportError) as caught:
        model.generate("prompt")

    assert caught.value.failure_kind is Kind.PROVIDER_ERROR


@pytest.mark.parametrize(
    "model",
    [
        _Model(reply="no number here"),
        _Model(reply="7"),
        _Model(reply="nan"),
        _Model(error=EngineResponseError("chat completion contained no choices")),
    ],
)
def test_invalid_output_from_the_judge(model):
    target = _target()

    measurement = _groundedness(model).evaluate(target)

    _assert_not_a_judgment(
        measurement, target, status=EvaluationStatus.ERROR, kind=Kind.INVALID_OUTPUT
    )


def test_invalid_output_from_an_empty_chat_completion():
    target = _target()

    with StubInferenceServer(chat_body='{"choices": []}') as server:
        model = OpenAICompatibleChatModel(base_url=server.base_url, model="m")
        measurement = _groundedness(model).evaluate(target)

    _assert_not_a_judgment(
        measurement, target, status=EvaluationStatus.ERROR, kind=Kind.INVALID_OUTPUT
    )


def test_invalid_output_from_mismatched_embedding_dimensions():
    class Mismatched:
        def embed(self, text):
            return (1.0, 0.0) if text == "Paris." else (1.0, 0.0, 0.0)

    target = _target(criteria=EvaluationCriteria(expected_output="Paris"))

    measurement = SemanticSimilarityEvaluator(
        EmbeddingSimilarityEngine(Mismatched())
    ).evaluate(target)

    _assert_not_a_judgment(
        measurement, target, status=EvaluationStatus.ERROR, kind=Kind.INVALID_OUTPUT
    )
    assert measurement.error_type == "ValueError"


@pytest.mark.parametrize("phase_duration", [float("nan"), -1])
def test_invalid_output_from_malformed_latency(phase_duration):
    total = _target(latency_ms=-5)
    phase = _target(
        latency_ms=100,
        latency_phases=(LatencyPhase("llm", phase_duration, {}),),
    )

    for target in (total, phase):
        _assert_not_a_judgment(
            LatencyEvaluator().evaluate(target),
            target,
            status=EvaluationStatus.ERROR,
            kind=Kind.INVALID_OUTPUT,
        )


def test_missing_input_for_every_evaluator_that_needs_it():
    no_output = _target(output=None)
    blank_output = _target(output="")
    no_criteria = _target()
    no_expected = _target(criteria=EvaluationCriteria(expected_output=None))

    cases = [
        (_groundedness(_Model(reply="1")), blank_output),
        (
            SemanticSimilarityEvaluator(EmbeddingSimilarityEngine(_Embedder())),
            blank_output,
        ),
        (
            SemanticSimilarityEvaluator(EmbeddingSimilarityEngine(_Embedder())),
            no_criteria,
        ),
        (
            SemanticSimilarityEvaluator(EmbeddingSimilarityEngine(_Embedder())),
            no_expected,
        ),
        (ExactMatchEvaluator(), no_output),
        (ExactMatchEvaluator(), no_expected),
        (LatencyEvaluator(), _target(latency_ms=None)),
        (ToolUsageEvaluator(), _target()),
        (
            ToolUsageEvaluator(),
            _target(
                criteria=EvaluationCriteria(
                    required_tools=("search",), forbidden_tools=("search",)
                )
            ),
        ),
        (RetrievalEvaluator(), _target()),
        (CitationEvaluator(), _target()),
    ]

    for evaluator, target in cases:
        _assert_not_a_judgment(
            evaluator.evaluate(target),
            target,
            status=EvaluationStatus.UNAVAILABLE,
            kind=Kind.MISSING_INPUT,
        )


def test_missing_input_when_the_judge_has_only_whitespace_to_grade():
    class Scorer:
        manifest = None

        def judge(self, answer, context):
            return GroundednessJudge(_Model(reply="1")).judge("   ", context)

    target = _target()

    _assert_not_a_judgment(
        GroundednessEvaluator(Scorer()).evaluate(target),
        target,
        status=EvaluationStatus.ERROR,
        kind=Kind.MISSING_INPUT,
    )


class _Embedder:
    def embed(self, text):
        return (1.0, 0.5)


def test_unavailable_context_for_every_evaluator_that_needs_it():
    no_source = _target(context_source=None)
    ids_only = _target(context_source=ContextSource(source="r", items=("doc-1",)))
    no_items = _target(
        context_source=ContextSource(source="r"),
        citations=(Citation(source="doc-1"),),
    )
    cited_without_source = _target(
        context_source=None, citations=(Citation(source="doc-1"),)
    )

    cases = [
        (_groundedness(_Model(reply="1")), no_source),
        (_groundedness(_Model(reply="1")), ids_only),
        (RetrievalEvaluator(), no_source),
        (CitationEvaluator(), no_items),
        (CitationEvaluator(), cited_without_source),
    ]

    for evaluator, target in cases:
        _assert_not_a_judgment(
            evaluator.evaluate(target),
            target,
            status=EvaluationStatus.UNAVAILABLE,
            kind=Kind.UNAVAILABLE_CONTEXT,
        )


def test_whitespace_only_context_text_is_unavailable_context_from_the_judge():
    target = _target(
        context_source=ContextSource(source="r", items=("doc-1",), contents=("  \t ",))
    )

    _assert_not_a_judgment(
        _groundedness(_Model(reply="1")).evaluate(target),
        target,
        status=EvaluationStatus.ERROR,
        kind=Kind.UNAVAILABLE_CONTEXT,
    )


def test_a_successful_measurement_cannot_carry_a_failure_kind():
    with pytest.raises(ValueError):
        EvaluationMeasurement(
            metric_name="m",
            status=EvaluationStatus.SUCCESS,
            score=1.0,
            failure_kind=Kind.TIMEOUT,
        )


class _TimingOutEvaluator:
    metric_name = "groundedness"

    def evaluate(self, target):
        raise EngineTransportError(
            "request timed out", failure_kind=Kind.TIMEOUT
        )


class _NoInputEvaluator:
    metric_name = "exact_match"

    def evaluate(self, target):
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.UNAVAILABLE,
            failure_kind=Kind.MISSING_INPUT,
        )


def test_the_failure_kind_and_manifest_are_persisted_by_the_service(
    seeded, session_factory
):
    service = EvaluationService(
        session_factory=session_factory,
        evaluators=[_TimingOutEvaluator(), _NoInputEvaluator()],
    )

    measurements = service.evaluate_run("run-1")

    assert {m.metric_name: m.failure_kind for m in measurements} == {
        "groundedness": Kind.TIMEOUT,
        "exact_match": Kind.MISSING_INPUT,
    }

    with session_factory() as session:
        rows = {
            row.metric_name: row
            for row in session.scalars(select(EvaluationResult))
        }
        manifests = {
            row.manifest_hash
            for row in session.scalars(select(EvaluatorManifestRecord))
        }

    timeout_row = rows["groundedness"]
    assert timeout_row.metrics["status"] == "error"
    assert timeout_row.metrics["failure_kind"] == "timeout"
    assert timeout_row.failure_category == "EngineTransportError"
    assert timeout_row.score is None and timeout_row.passed is None

    missing_row = rows["exact_match"]
    assert missing_row.metrics["status"] == "unavailable"
    assert missing_row.metrics["failure_kind"] == "missing_input"
    assert missing_row.score is None and missing_row.passed is None

    assert {row.evaluator_manifest_hash for row in rows.values()} == manifests
    assert None not in manifests
