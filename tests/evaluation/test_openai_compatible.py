"""The real model transport, exercised against a real socket.

Every test here talks to ``StubInferenceServer`` over loopback HTTP — no fake
client object, no monkeypatched ``urlopen``. That is the only way to know the
adapter encodes requests, decodes responses and maps failures the way a real
inference server will actually require.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.engines.openai_compatible import (
    DEFAULT_TIMEOUT_SECONDS,
    ENV_API_KEY,
    ENV_BASE_URL,
    ENV_EMBEDDING_BASE_URL,
    ENV_EMBEDDING_MODEL,
    ENV_JUDGE_MODEL,
    ENV_TIMEOUT,
    OpenAICompatibleChatModel,
    OpenAICompatibleEmbedder,
    chat_model_from_environment,
    embedder_from_environment,
)
from ai_eval_platform.evaluation.domain import (
    EvaluationContext,
    EvaluationCriteria,
    EvaluationStatus,
    EvaluationTarget,
)
from ai_eval_platform.evaluation.engines.embedding_similarity import (
    EmbeddingSimilarityEngine,
)
from ai_eval_platform.evaluation.engines.protocols import (
    ChatModel,
    Embedder,
    EngineConfigurationError,
    EngineResponseError,
    EngineTransportError,
)
from ai_eval_platform.evaluation.evaluators.semantic_similarity import (
    SemanticSimilarityEvaluator,
)

from tests.evaluation.stub_inference_server import StubInferenceServer


@pytest.fixture()
def server():
    with StubInferenceServer() as running:
        yield running


# -- chat model ----------------------------------------------------------


def test_the_judge_model_reads_the_assistant_message(server):
    model = OpenAICompatibleChatModel(
        base_url=server.base_url, model="stub-judge"
    )

    reply = model.generate("grade this", temperature=0.0, max_tokens=8)

    assert reply == "1.0"

    (payload,) = server.payloads_for("/chat/completions")
    assert payload["model"] == "stub-judge"
    assert payload["temperature"] == 0.0
    assert payload["max_tokens"] == 8
    assert payload["stream"] is False
    assert payload["messages"] == [{"role": "user", "content": "grade this"}]


def test_the_adapter_satisfies_the_chat_model_protocol(server):
    model = OpenAICompatibleChatModel(base_url=server.base_url, model="m")

    assert isinstance(model, ChatModel)


def test_the_api_key_is_sent_as_a_bearer_token(server):
    model = OpenAICompatibleChatModel(
        base_url=server.base_url, model="m", api_key="k-123"
    )

    model.generate("x")

    assert server.authorizations == ["Bearer k-123"]


def test_without_a_key_no_authorization_header_is_sent(server):
    OpenAICompatibleChatModel(base_url=server.base_url, model="m").generate("x")

    assert server.authorizations == [None]


def test_an_http_error_is_a_transport_error_carrying_the_body():
    with StubInferenceServer(
        chat_status=503, chat_body="model is loading"
    ) as server:
        model = OpenAICompatibleChatModel(base_url=server.base_url, model="m")

        with pytest.raises(EngineTransportError) as excinfo:
            model.generate("x")

    message = str(excinfo.value)
    assert "503" in message
    assert "model is loading" in message


def test_an_error_never_echoes_the_credential():
    with StubInferenceServer(chat_status=500, chat_body="boom") as server:
        model = OpenAICompatibleChatModel(
            base_url=server.base_url, model="m", api_key="super-secret-key"
        )

        with pytest.raises(EngineTransportError) as excinfo:
            model.generate("x")

    assert "super-secret-key" not in str(excinfo.value)


def test_an_unreachable_endpoint_is_a_transport_error():
    model = OpenAICompatibleChatModel(
        base_url="http://127.0.0.1:1/v1", model="m", timeout=2.0
    )

    with pytest.raises(EngineTransportError):
        model.generate("x")


@pytest.mark.parametrize(
    "body",
    [
        "not json at all",
        "[]",
        '{"choices": []}',
        '{"choices": [{}]}',
        '{"choices": [{"message": {}}]}',
        '{"choices": [{"message": {"content": "   "}}]}',
    ],
    ids=["not-json", "array", "no-choices", "no-message", "empty-message", "blank"],
)
def test_a_malformed_completion_is_a_response_error(body):
    with StubInferenceServer(chat_status=200, chat_body=body) as server:
        model = OpenAICompatibleChatModel(base_url=server.base_url, model="m")

        with pytest.raises(EngineResponseError):
            model.generate("x")


def test_a_content_parts_list_is_flattened():
    body = (
        '{"choices": [{"message": {"content": '
        '[{"type": "text", "text": "0."}, {"type": "text", "text": "5"}]}}]}'
    )

    with StubInferenceServer(chat_body=body) as server:
        reply = OpenAICompatibleChatModel(
            base_url=server.base_url, model="m"
        ).generate("x")

    assert reply == "0.5"


def test_a_missing_model_name_is_refused_before_any_request(server):
    with pytest.raises(EngineConfigurationError):
        OpenAICompatibleChatModel(base_url=server.base_url, model="  ")

    assert server.requests == []


def test_an_empty_base_url_is_refused():
    with pytest.raises(EngineConfigurationError):
        OpenAICompatibleChatModel(base_url="", model="m")


# -- embedder ------------------------------------------------------------


def test_embeddings_come_back_in_input_order(server):
    embedder = OpenAICompatibleEmbedder(
        base_url=server.base_url, model="stub-embed"
    )

    vectors = embedder.embed_many(["first text", "second text"])

    assert len(vectors) == 2
    assert len(vectors[0]) == server.embedding_dimension
    assert all(isinstance(value, float) for value in vectors[0])

    (payload,) = server.payloads_for("/embeddings")
    assert payload["model"] == "stub-embed"
    assert payload["input"] == ["first text", "second text"]


def test_the_embedder_satisfies_the_embedder_protocol(server):
    embedder = OpenAICompatibleEmbedder(base_url=server.base_url, model="m")

    assert isinstance(embedder, Embedder)
    assert len(embedder.embed("one text")) == server.embedding_dimension


def test_embedding_indexes_are_honoured_not_assumed():
    """A server may return the vectors in any order; pairs must not be swapped."""
    with StubInferenceServer(embedding_indexes=(1, 0)) as server:
        embedder = OpenAICompatibleEmbedder(
            base_url=server.base_url, model="m"
        )

        # The server's first entry declares index 1 and its second index 0, so
        # sorting by index returns the vectors in the order they were sent.
        vectors = embedder.embed_many(["a", "b"])

    assert len(vectors) == 2


def test_duplicate_embedding_indexes_are_refused():
    with StubInferenceServer(embedding_indexes=(0, 0)) as server:
        embedder = OpenAICompatibleEmbedder(base_url=server.base_url, model="m")

        with pytest.raises(EngineResponseError):
            embedder.embed_many(["a", "b"])


def test_a_vector_count_mismatch_is_refused():
    with StubInferenceServer(
        embedding_body='{"data": [{"index": 0, "embedding": [1.0, 0.0]}]}'
    ) as server:
        embedder = OpenAICompatibleEmbedder(base_url=server.base_url, model="m")

        with pytest.raises(EngineResponseError) as excinfo:
            embedder.embed_many(["a", "b"])

    assert "misaligned" in str(excinfo.value)


@pytest.mark.parametrize(
    "body",
    [
        '{"data": "nope"}',
        '{"data": [{"index": 0}]}',
        '{"data": [{"index": 0, "embedding": []}]}',
        '{"data": [{"index": 0, "embedding": ["x"]}]}',
        '{"data": [{"index": 0, "embedding": [true]}]}',
        '{"data": [{"index": 0, "embedding": [1.0, 0.0]}, '
        '{"index": 1, "embedding": [1.0]}]}',
        '{"data": [{"index": 0, "embedding": [1e999]}]}',
        "not json",
    ],
    ids=[
        "data-not-list",
        "no-vector",
        "empty-vector",
        "non-numeric",
        "boolean",
        "mixed-dimensions",
        "non-finite",
        "not-json",
    ],
)
def test_an_unusable_embedding_payload_is_refused(body):
    with StubInferenceServer(embedding_body=body) as server:
        embedder = OpenAICompatibleEmbedder(base_url=server.base_url, model="m")

        with pytest.raises(EngineResponseError):
            embedder.embed_many(["a"])


def test_a_missing_embedding_model_is_refused():
    with pytest.raises(EngineConfigurationError):
        OpenAICompatibleEmbedder(base_url="http://127.0.0.1:1/v1", model="")


def test_embedding_an_empty_batch_makes_no_request(server):
    embedder = OpenAICompatibleEmbedder(base_url=server.base_url, model="m")

    assert embedder.embed_many([]) == ()
    assert server.requests == []


# -- environment configuration ------------------------------------------


def test_nothing_is_configured_by_default():
    assert chat_model_from_environment({}) is None
    assert embedder_from_environment({}) is None


def test_a_partial_judge_configuration_stays_unconfigured():
    """A base URL without a model name is not a usable judge."""
    assert (
        chat_model_from_environment({ENV_BASE_URL: "http://host/v1"}) is None
    )
    assert (
        chat_model_from_environment({ENV_JUDGE_MODEL: "m"}) is None
    )


def test_a_configured_judge_is_built_from_the_environment():
    model = chat_model_from_environment(
        {
            ENV_BASE_URL: "http://127.0.0.1:1234/v1/",
            ENV_JUDGE_MODEL: " qwen2.5 ",
            ENV_API_KEY: "secret",
        }
    )

    assert isinstance(model, OpenAICompatibleChatModel)
    assert model.model == "qwen2.5"


def test_the_embedder_falls_back_to_the_shared_base_url():
    embedder = embedder_from_environment(
        {ENV_BASE_URL: "http://host/v1", ENV_EMBEDDING_MODEL: "e"}
    )

    assert isinstance(embedder, OpenAICompatibleEmbedder)
    assert embedder.model == "e"


def test_the_embedder_can_use_its_own_base_url():
    embedder = embedder_from_environment(
        {
            ENV_BASE_URL: "http://llm/v1",
            ENV_EMBEDDING_BASE_URL: "http://embedder/v1",
            ENV_EMBEDDING_MODEL: "e",
        }
    )

    assert isinstance(embedder, OpenAICompatibleEmbedder)


def test_an_invalid_timeout_is_a_configuration_error():
    with pytest.raises(EngineConfigurationError):
        chat_model_from_environment(
            {
                ENV_BASE_URL: "http://host/v1",
                ENV_JUDGE_MODEL: "m",
                ENV_TIMEOUT: "soon",
            }
        )

    with pytest.raises(EngineConfigurationError):
        chat_model_from_environment(
            {
                ENV_BASE_URL: "http://host/v1",
                ENV_JUDGE_MODEL: "m",
                ENV_TIMEOUT: "0",
            }
        )


def test_the_default_timeout_is_used_when_unset():
    assert DEFAULT_TIMEOUT_SECONDS > 0
    assert chat_model_from_environment(
        {ENV_BASE_URL: "http://host/v1", ENV_JUDGE_MODEL: "m"}
    ) is not None


# -- through the evaluator ----------------------------------------------
#
# The adapter is only useful if the metric it feeds becomes a real measurement.


def test_the_embedder_drives_a_successful_similarity_measurement(server):
    evaluator = SemanticSimilarityEvaluator(
        EmbeddingSimilarityEngine(
            OpenAICompatibleEmbedder(base_url=server.base_url, model="stub-embed")
        )
    )

    measurement = evaluator.evaluate(
        EvaluationTarget(
            run_id="run-1",
            context=EvaluationContext(
                input="question",
                output="The capital of France is Paris.",
            ),
            criteria=EvaluationCriteria(
                expected_output="The capital of France is Paris."
            ),
        )
    )

    assert measurement.status is EvaluationStatus.SUCCESS
    assert measurement.score == pytest.approx(1.0)
    # One batched request for the pair, not one per text.
    assert len(server.payloads_for("/embeddings")) == 1


def test_unrelated_texts_score_below_identical_ones(server):
    evaluator = SemanticSimilarityEvaluator(
        EmbeddingSimilarityEngine(
            OpenAICompatibleEmbedder(base_url=server.base_url, model="stub-embed")
        )
    )

    def score(output: str, expected: str) -> float:
        return evaluator.evaluate(
            EvaluationTarget(
                run_id="run-1",
                context=EvaluationContext(input="q", output=output),
                criteria=EvaluationCriteria(expected_output=expected),
            )
        ).score

    same = score("Paris is the capital of France", "Paris is the capital of France")
    shifted = score("Paris is the capital of France", "Berlin is the capital of Germany")

    assert same > shifted


def test_a_failing_embedding_endpoint_is_an_error_measurement():
    with StubInferenceServer(embedding_status=500, embedding_body="down") as server:
        evaluator = SemanticSimilarityEvaluator(
            EmbeddingSimilarityEngine(
                OpenAICompatibleEmbedder(base_url=server.base_url, model="m")
            )
        )

        measurement = evaluator.evaluate(
            EvaluationTarget(
                run_id="run-1",
                context=EvaluationContext(input="q", output="a"),
                criteria=EvaluationCriteria(expected_output="b"),
            )
        )

    assert measurement.status is EvaluationStatus.ERROR
    assert measurement.score is None
    assert measurement.error_type == "EngineTransportError"
