from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ai_eval_platform.schemas.events.common import EventType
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
INPUT_SHA256_METADATA_KEY = "input_sha256"
REMOVED_INPUT = "[input removed]"
MIN_REMOVED_LENGTH = 4
MATCHED_START = 12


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


def storable_input_text(data_class: str | None, question: str) -> str | None:
    return question if data_class in INPUT_TEXT_DATA_CLASSES else None


def _written_forms(question: str) -> set[str]:
    return {
        form
        for text in (question, " ".join(question.split()))
        for form in (
            text,
            json.dumps(text)[1:-1],
            json.dumps(text, ensure_ascii=False)[1:-1],
            repr(text)[1:-1],
        )
        if len(form) >= MIN_REMOVED_LENGTH
    }


def _matched_length(text: str, start: int, form: str) -> int:
    length = 0

    for expected, actual in zip(form, text[start : start + len(form)]):
        if expected != actual:
            break
        length += 1

    return length


def without_question(text: str, question: str) -> str:
    forms = _written_forms(question)
    kept: list[str] = []
    position = 0

    while forms:
        found = [
            (start, -_matched_length(text, start, form))
            for form in forms
            if (start := text.find(form[:MATCHED_START], position)) != -1
        ]

        if not found:
            break

        start, length = min(found)
        kept += [text[position:start], REMOVED_INPUT]
        position = start - length

    return "".join(kept) + text[position:]


def recorded_input_hashes(run: Any, events: Iterable[Any]) -> frozenset[str]:
    started = {
        value
        for event in events
        if event.event_type == EventType.RUN_STARTED.value
        and (value := _text(_mapping(event.payload).get("input_sha256"))) is not None
    }

    if started:
        return frozenset(started)

    kept = _text(_mapping(run.metadata_json).get(INPUT_SHA256_METADATA_KEY))
    return frozenset() if kept is None else frozenset({kept})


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
        "input_text": storable_input_text(inputs.data_class, question),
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
    "INPUT_SHA256_METADATA_KEY",
    "MODEL_VERSION_CONFIG_KEY",
    "TOOL_VERSIONS_CONFIG_KEY",
    "RunInputs",
    "recorded_input_hashes",
    "run_started_payload",
    "storable_input_text",
    "without_question",
]
