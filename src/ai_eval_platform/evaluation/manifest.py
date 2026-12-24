from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_serializer

MANIFEST_SCHEMA_VERSION = "evaluator-manifest/1"
EVALUATOR_SET_METRICS_KEY = "evaluator_set"

EngineKind = Literal["deterministic", "llm_judge", "embedding", "undeclared"]

DecodingValue = str | int | float | bool | None


class EvaluatorManifestIntegrityError(ValueError):
    pass


class PreprocessingPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_version: str = Field(default="none", min_length=1)
    max_context_items: int | None = Field(default=None, gt=0)
    max_context_chars: int | None = Field(default=None, gt=0)
    max_answer_chars: int | None = Field(default=None, gt=0)
    normalizations: frozenset[str] = frozenset()

    @field_serializer("normalizations")
    def _serialize_normalizations(self, value: frozenset[str]) -> list[str]:
        return sorted(value)


class EvaluatorManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest_schema_version: Literal["evaluator-manifest/1"] = (
        MANIFEST_SCHEMA_VERSION
    )
    metric_name: str = Field(min_length=1)
    implementation_version: str = Field(min_length=1)
    engine_kind: EngineKind
    model_id: str | None = None
    provider_host: str | None = None
    prompt_template_hash: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    decoding: Mapping[str, DecodingValue] = Field(default_factory=dict)
    preprocessing: PreprocessingPolicy = PreprocessingPolicy()
    output_schema_version: str = Field(min_length=1)

    @field_serializer("decoding")
    def _serialize_decoding(
        self, value: Mapping[str, DecodingValue]
    ) -> dict[str, DecodingValue]:
        return {key: value[key] for key in sorted(value)}

    def canonical_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @property
    def manifest_hash(self) -> str:
        return content_hash(self.canonical_payload())

    @property
    def is_declared(self) -> bool:
        return self.engine_kind != "undeclared"


def canonical_json(payload: Any) -> str:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def content_hash(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def provider_host(url: object) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None

    try:
        parts = urlsplit(url.strip())
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        return None

    if not hostname:
        return None

    host = hostname.lower()

    if ":" in host:
        host = f"[{host}]"

    return f"{host}:{port}" if port is not None else host


def model_identity(model: object) -> tuple[str | None, str | None]:
    raw_model = getattr(model, "model", None)
    model_id = raw_model.strip() if isinstance(raw_model, str) else None
    raw_host = getattr(model, "provider_host", None)
    host = raw_host if isinstance(raw_host, str) and raw_host else None

    return (model_id or None, host)


def undeclared_manifest(evaluator: object) -> EvaluatorManifest:
    cls = type(evaluator)

    return EvaluatorManifest(
        metric_name=str(getattr(evaluator, "metric_name")),
        implementation_version=f"undeclared:{cls.__module__}.{cls.__qualname__}",
        engine_kind="undeclared",
        output_schema_version="undeclared",
    )


def manifest_for(evaluator: object) -> EvaluatorManifest:
    declared = getattr(evaluator, "manifest", None)

    if declared is None:
        return undeclared_manifest(evaluator)

    if not isinstance(declared, EvaluatorManifest):
        raise EvaluatorManifestIntegrityError(
            f"Evaluator for metric '{getattr(evaluator, 'metric_name', '?')}' "
            "declares a manifest that is not an EvaluatorManifest."
        )

    if declared.metric_name != getattr(evaluator, "metric_name", None):
        raise EvaluatorManifestIntegrityError(
            f"Evaluator for metric '{getattr(evaluator, 'metric_name', '?')}' "
            f"declares a manifest for metric '{declared.metric_name}'."
        )

    return declared


def evaluator_set(manifests: Mapping[str, EvaluatorManifest]) -> dict[str, str]:
    return {
        metric_name: manifests[metric_name].manifest_hash
        for metric_name in sorted(manifests)
    }


def evaluator_set_hash(composition: Mapping[str, str]) -> str:
    return content_hash({key: composition[key] for key in sorted(composition)})


__all__ = [
    "EVALUATOR_SET_METRICS_KEY",
    "EngineKind",
    "EvaluatorManifest",
    "EvaluatorManifestIntegrityError",
    "MANIFEST_SCHEMA_VERSION",
    "PreprocessingPolicy",
    "canonical_json",
    "content_hash",
    "evaluator_set",
    "evaluator_set_hash",
    "manifest_for",
    "model_identity",
    "provider_host",
    "text_hash",
    "undeclared_manifest",
]
