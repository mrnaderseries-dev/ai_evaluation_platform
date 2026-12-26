from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ai_eval_platform.schemas.events.lifecycle_events import (
    INPUT_TEXT_DATA_CLASSES,
    RUN_INPUT_FIELDS,
    RUN_SETTING_NAMES,
    input_sha256,
    run_setting_value_is_recordable,
)

DATA_CLASS_METADATA_KEY = "data_class"
MODEL_VERSION_CONFIG_KEY = "model_version"
TOOL_VERSIONS_CONFIG_KEY = "tool_versions"
MAX_DATA_CLASS_LENGTH = 64


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _run_settings(config: Mapping[str, Any]) -> dict[str, Any] | None:
    settings = {
        name: config[name]
        for name in sorted(RUN_SETTING_NAMES)
        if name in config and run_setting_value_is_recordable(config[name])
    }
    return settings or None


def _tool_versions(config: Mapping[str, Any]) -> dict[str, str] | None:
    raw = config.get(TOOL_VERSIONS_CONFIG_KEY)

    if not isinstance(raw, Mapping):
        return None

    versions: dict[str, str] = {}

    for name, version in raw.items():
        if _text(name) is None or _text(version) is None:
            return None
        versions[name] = version

    return versions


def _data_class(metadata: Mapping[str, Any]) -> str | None:
    value = _text(metadata.get(DATA_CLASS_METADATA_KEY))
    return value if value is not None and len(value) <= MAX_DATA_CLASS_LENGTH else None


@dataclass(frozen=True)
class RunInputs:
    dataset_version_id: str | None = None
    data_class: str | None = None
    requested_model_name: str | None = None
    requested_model_version: str | None = None
    requested_model_provider: str | None = None
    prompt_version: str | None = None
    code_hash: str | None = None
    run_settings: Mapping[str, Any] | None = None
    tool_versions: Mapping[str, str] | None = None

    @classmethod
    def from_rows(cls, agent_version: Any, dataset_version: Any) -> "RunInputs":
        config = _mapping(getattr(agent_version, "config", None))
        metadata = _mapping(getattr(dataset_version, "metadata_json", None))

        return cls(
            dataset_version_id=_text(
                getattr(dataset_version, "dataset_version_id", None)
            ),
            data_class=_data_class(metadata),
            requested_model_name=_text(getattr(agent_version, "model_name", None)),
            requested_model_version=_text(config.get(MODEL_VERSION_CONFIG_KEY)),
            requested_model_provider=_text(
                getattr(agent_version, "model_provider", None)
            ),
            prompt_version=_text(getattr(agent_version, "prompt_version", None)),
            code_hash=_text(getattr(agent_version, "code_hash", None)),
            run_settings=_run_settings(config),
            tool_versions=_tool_versions(config),
        )


def run_started_payload(
    inputs: RunInputs,
    *,
    agent_id: str,
    agent_version_id: str,
    case_id: str | None,
    question: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "agent_id": agent_id,
        "agent_version_id": agent_version_id,
        "input_sha256": input_sha256(question),
        "input_text": (
            question if inputs.data_class in INPUT_TEXT_DATA_CLASSES else None
        ),
        "input_data_class": inputs.data_class,
        "evaluation_case_id": _text(case_id),
        "dataset_version_id": inputs.dataset_version_id,
        "requested_model_name": inputs.requested_model_name,
        "requested_model_version": inputs.requested_model_version,
        "requested_model_provider": inputs.requested_model_provider,
        "prompt_version": inputs.prompt_version,
        "code_hash": inputs.code_hash,
        "run_settings": (
            dict(inputs.run_settings) if inputs.run_settings is not None else None
        ),
        "tool_versions": (
            dict(inputs.tool_versions) if inputs.tool_versions is not None else None
        ),
    }
    payload["unknown_fields"] = [
        name for name in RUN_INPUT_FIELDS if payload[name] is None
    ]
    return payload


__all__ = [
    "DATA_CLASS_METADATA_KEY",
    "MODEL_VERSION_CONFIG_KEY",
    "TOOL_VERSIONS_CONFIG_KEY",
    "RunInputs",
    "run_started_payload",
]
