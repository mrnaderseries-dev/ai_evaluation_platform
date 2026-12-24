from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from ai_eval_platform.evaluation.engines.embedding_similarity import (
    EmbeddingSimilarityEngine,
)
from ai_eval_platform.evaluation.engines.groundedness_judge import (
    GROUNDEDNESS_PROMPT_TEMPLATE,
    PROMPT_TEMPLATE_HASH,
    GroundednessJudge,
)
from ai_eval_platform.evaluation.evaluators.groundedness import (
    GroundednessEvaluator,
)
from ai_eval_platform.evaluation.evaluators.semantic_similarity import (
    SemanticSimilarityEvaluator,
)
from ai_eval_platform.evaluation.manifest import (
    EvaluatorManifest,
    EvaluatorManifestIntegrityError,
    PreprocessingPolicy,
    canonical_json,
    content_hash,
    evaluator_set_hash,
    manifest_for,
    provider_host,
    text_hash,
)
from ai_eval_platform.evaluation.plan_executor import (
    default_evaluators,
    evaluators_from_environment,
    production_evaluators,
)

SRC = Path(__file__).resolve().parents[2] / "src"

SECRET_URL = "https://judge-user:s3cr3t-pass@LLM.Example.test:8443/v1?api_key=tok3n-zz#frag"


class _NamedModel:
    def __init__(self, model: str, host: str | None) -> None:
        self.model = model
        self.provider_host = host

    def generate(self, prompt, *, temperature=0.0, max_tokens=None):
        return "1.0"

    def embed(self, text):
        return (1.0, 0.0)


def _manifest(**overrides) -> EvaluatorManifest:
    fields = dict(
        metric_name="groundedness",
        implementation_version="groundedness/1",
        engine_kind="llm_judge",
        model_id="judge-a",
        provider_host="llm.example.test",
        prompt_template_hash=PROMPT_TEMPLATE_HASH,
        decoding={"temperature": 0.0, "max_tokens": 8},
        preprocessing=PreprocessingPolicy(
            policy_version="groundedness-truncation/1",
            max_context_items=20,
            max_context_chars=6000,
            max_answer_chars=6000,
            normalizations=frozenset({"zeta", "alpha", "mid", "beta", "omega"}),
        ),
        output_schema_version="unit_interval_score/1",
    )
    fields.update(overrides)
    return EvaluatorManifest(**fields)


def test_a_manifest_is_frozen():
    manifest = _manifest()

    with pytest.raises(ValidationError):
        manifest.model_id = "judge-b"


def test_a_manifest_forbids_unknown_fields():
    with pytest.raises(ValidationError):
        _manifest(api_key="nope")

    with pytest.raises(ValidationError):
        PreprocessingPolicy(policy_version="x", surprise=True)


def test_set_like_fields_serialize_as_sorted_lists():
    payload = _manifest().canonical_payload()

    assert payload["preprocessing"]["normalizations"] == [
        "alpha",
        "beta",
        "mid",
        "omega",
        "zeta",
    ]


def test_the_hash_is_sha256_over_compact_sorted_json():
    manifest = _manifest()
    payload = manifest.canonical_payload()
    expected = json.dumps(payload, sort_keys=True, separators=(",", ":"))

    assert canonical_json(payload) == expected
    assert manifest.manifest_hash == content_hash(payload)
    assert len(manifest.manifest_hash) == 64


_SUBPROCESS_HASH = """
from ai_eval_platform.evaluation.manifest import EvaluatorManifest, PreprocessingPolicy
manifest = EvaluatorManifest(
    metric_name="groundedness",
    implementation_version="groundedness/1",
    engine_kind="llm_judge",
    model_id="judge-a",
    provider_host="llm.example.test",
    decoding={"temperature": 0.0, "max_tokens": 8, "a": True},
    preprocessing=PreprocessingPolicy(
        policy_version="p/1",
        normalizations=frozenset({"zeta", "alpha", "mid", "beta", "omega", "kappa"}),
    ),
    output_schema_version="unit_interval_score/1",
)
print(manifest.manifest_hash)
"""


def _hash_in_subprocess(seed: str) -> str:
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = seed
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_HASH],
        capture_output=True,
        text=True,
        env=env,
        check=True,
        timeout=120,
    )
    return completed.stdout.strip()


def test_the_hash_is_stable_across_hash_seeds():
    first = _hash_in_subprocess("1")
    second = _hash_in_subprocess("2")
    third = _hash_in_subprocess("12345")

    assert len(first) == 64
    assert first == second == third


def test_a_dump_and_load_round_trip_keeps_the_hash():
    manifest = _manifest()
    restored = EvaluatorManifest.model_validate(manifest.canonical_payload())
    reparsed = EvaluatorManifest.model_validate_json(
        canonical_json(manifest.canonical_payload())
    )

    assert restored == manifest
    assert restored.manifest_hash == manifest.manifest_hash
    assert reparsed.manifest_hash == manifest.manifest_hash


@pytest.mark.parametrize(
    "overrides",
    [
        {"model_id": "judge-b"},
        {"provider_host": "other.example.test"},
        {"implementation_version": "groundedness/2"},
        {"decoding": {"temperature": 0.2, "max_tokens": 8}},
        {"decoding": {"temperature": 0.0, "max_tokens": 16}},
        {"prompt_template_hash": text_hash(GROUNDEDNESS_PROMPT_TEMPLATE + " ")},
        {"output_schema_version": "unit_interval_score/2"},
        {
            "preprocessing": PreprocessingPolicy(
                policy_version="groundedness-truncation/1",
                max_context_items=20,
                max_context_chars=5000,
                max_answer_chars=6000,
            )
        },
    ],
)
def test_a_material_configuration_change_changes_the_hash(overrides):
    assert _manifest(**overrides).manifest_hash != _manifest().manifest_hash


def test_the_judge_manifest_reflects_its_configuration():
    model = _NamedModel("judge-a", "llm.example.test")
    base = GroundednessJudge(model).manifest

    assert base.model_id == "judge-a"
    assert base.provider_host == "llm.example.test"
    assert base.prompt_template_hash == PROMPT_TEMPLATE_HASH
    assert base.decoding == {"temperature": 0.0, "max_tokens": 8}
    assert base.preprocessing.max_context_chars == 6000
    assert base.preprocessing.max_context_items == 20
    assert base.preprocessing.max_answer_chars == 6000

    for changed in (
        GroundednessJudge(_NamedModel("judge-b", "llm.example.test")).manifest,
        GroundednessJudge(model, temperature=0.3).manifest,
        GroundednessJudge(model, max_tokens=4).manifest,
        GroundednessJudge(model, max_context_chars=100).manifest,
        GroundednessJudge(model, max_context_items=3).manifest,
    ):
        assert changed.manifest_hash != base.manifest_hash


def test_provider_host_keeps_only_host_and_port():
    assert provider_host(SECRET_URL) == "llm.example.test:8443"
    assert provider_host("http://127.0.0.1:11434/v1") == "127.0.0.1:11434"
    assert provider_host("https://api.example.test/v1") == "api.example.test"
    assert provider_host("http://[::1]:8080/v1") == "[::1]:8080"
    assert provider_host("") is None
    assert provider_host(None) is None
    assert provider_host("not a url") is None


def test_the_production_construction_path_names_model_and_host_without_secrets():
    environ = {
        "AI_EVAL_LLM_BASE_URL": SECRET_URL,
        "AI_EVAL_LLM_API_KEY": "sk-should-never-appear",
        "AI_EVAL_JUDGE_MODEL": "judge-model-x",
        "AI_EVAL_EMBEDDING_MODEL": "embedding-model-y",
    }

    manifests = {
        evaluator.metric_name: manifest_for(evaluator)
        for evaluator in evaluators_from_environment(environ)
    }

    judge = manifests["groundedness"]
    embedder = manifests["semantic_similarity"]

    assert judge.engine_kind == "llm_judge"
    assert judge.model_id == "judge-model-x"
    assert judge.provider_host == "llm.example.test:8443"
    assert embedder.engine_kind == "embedding"
    assert embedder.model_id == "embedding-model-y"
    assert embedder.provider_host == "llm.example.test:8443"

    rendered = canonical_json(
        {name: manifest.canonical_payload() for name, manifest in manifests.items()}
    )

    for secret in ("s3cr3t-pass", "judge-user", "tok3n-zz", "sk-should-never-appear", "/v1", "frag"):
        assert secret not in rendered


def test_every_platform_evaluator_declares_an_explicit_manifest():
    evaluators = production_evaluators(
        chat_model=_NamedModel("judge-a", "h"),
        embedder=_NamedModel("embed-a", "h"),
    )

    assert {evaluator.metric_name for evaluator in evaluators} >= {
        evaluator.metric_name for evaluator in default_evaluators()
    } | {"groundedness", "semantic_similarity"}

    for evaluator in evaluators:
        declared = evaluator.manifest
        assert isinstance(declared, EvaluatorManifest)
        assert declared.is_declared
        assert declared.metric_name == evaluator.metric_name
        assert manifest_for(evaluator) == declared

    deterministic = {
        evaluator.metric_name: manifest_for(evaluator)
        for evaluator in default_evaluators()
    }
    for manifest in deterministic.values():
        assert manifest.engine_kind == "deterministic"
        assert manifest.model_id is None
        assert manifest.provider_host is None
        assert manifest.prompt_template_hash is None


def test_an_evaluator_without_a_manifest_gets_an_undeclared_one():
    class Bare:
        metric_name = "custom_metric"

        def evaluate(self, target):
            raise AssertionError("not called")

    manifest = manifest_for(Bare())

    assert manifest.engine_kind == "undeclared"
    assert not manifest.is_declared
    assert manifest.implementation_version.startswith("undeclared:")
    assert manifest.implementation_version.endswith("Bare")


def test_a_groundedness_evaluator_over_an_unnamed_function_is_undeclared():
    class Scorer:
        def evaluate(self, answer, context):
            return 1.0

    assert manifest_for(GroundednessEvaluator(Scorer())).engine_kind == "undeclared"


def test_a_manifest_for_another_metric_is_refused():
    class Mislabelled:
        metric_name = "groundedness"
        manifest = _manifest(metric_name="citation")

    with pytest.raises(EvaluatorManifestIntegrityError):
        manifest_for(Mislabelled())


def test_a_manifest_of_the_wrong_type_is_refused():
    class Wrong:
        metric_name = "groundedness"
        manifest = {"metric_name": "groundedness"}

    with pytest.raises(EvaluatorManifestIntegrityError):
        manifest_for(Wrong())


def test_the_evaluator_set_hash_is_order_independent_and_content_sensitive():
    forward = {"a": "1" * 64, "b": "2" * 64}
    backward = {"b": "2" * 64, "a": "1" * 64}

    assert evaluator_set_hash(forward) == evaluator_set_hash(backward)
    assert evaluator_set_hash(forward) == content_hash(forward)
    assert evaluator_set_hash(forward) != evaluator_set_hash(
        {"a": "1" * 64, "b": "3" * 64}
    )


def test_the_embedding_manifest_follows_the_embedder():
    first = SemanticSimilarityEvaluator(
        EmbeddingSimilarityEngine(_NamedModel("embed-a", "h"))
    ).manifest
    second = SemanticSimilarityEvaluator(
        EmbeddingSimilarityEngine(_NamedModel("embed-b", "h"))
    ).manifest

    assert first.output_schema_version == "cosine_similarity/1"
    assert first.manifest_hash != second.manifest_hash
