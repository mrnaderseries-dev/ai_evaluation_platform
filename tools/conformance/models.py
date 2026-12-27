from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.lifecycle_events import (
    COMPLETED_STOP_REASONS,
    FAILED_STOP_REASONS,
    RUN_INPUT_FIELDS,
    StopReason,
)
from ai_eval_platform.schemas.events.unregistered_events import (
    NAMESPACED_EVENT_TYPE_PATTERN,
    UNREGISTERED,
    is_namespaced_event_type,
    names_unregistered_type,
)
from ai_eval_platform.storage.event_limits import (
    EVENT_LIMIT_CODE,
    PAYLOAD_LIMIT_CODE,
    payload_size,
)

LIFECYCLE_EVENT_TYPES: frozenset[str] = frozenset(
    {
        EventType.RUN_STARTED.value,
        EventType.RUN_COMPLETED.value,
        EventType.RUN_FAILED.value,
    }
)

NEW_CONTRACT_EVENT_TYPES: frozenset[str] = frozenset(
    {
        EventType.PLAN_CREATED.value,
        EventType.PLAN_CHANGED.value,
        EventType.MEMORY_READ.value,
        EventType.MEMORY_WRITTEN.value,
    }
)

CORE_EVENT_TYPES: frozenset[str] = frozenset(item.value for item in EventType)

REQUIRED_ENVELOPE_FIELDS: tuple[str, ...] = (
    "event_id",
    "schema_version",
    "system_id",
    "system_version",
    "run_id",
    "event_type",
    "timestamp",
    "payload",
    "producer_id",
    "evidence_basis",
)

OPTIONAL_ENVELOPE_FIELDS: tuple[str, ...] = (
    "sequence_number",
    "parent_event_id",
    "correlation_id",
    "causation_id",
    "step_id",
    "trace_id",
    "session_id",
    "derived_from",
)

ALLOWED_ENVELOPE_FIELDS: frozenset[str] = frozenset(
    REQUIRED_ENVELOPE_FIELDS + OPTIONAL_ENVELOPE_FIELDS
)

EVIDENCE_BASIS_VALUES: frozenset[str] = frozenset({"OBSERVED", "CLAIMED"})

STOP_REASONS: frozenset[str] = frozenset(item.value for item in StopReason)

RUN_COMPLETED_STOP_REASONS: frozenset[str] = frozenset(
    item.value for item in COMPLETED_STOP_REASONS
)

RUN_FAILED_STOP_REASONS: frozenset[str] = frozenset(
    item.value for item in FAILED_STOP_REASONS
)

VISIBILITY_ORDER: dict[str, int] = {
    "NONE": -1,
    "V0": 0,
    "V1": 1,
    "V2": 2,
    "V3": 3,
}

GAP_KINDS: tuple[str, ...] = (
    "EVENT_REFUSED",
    "EVENT_UNREGISTERED",
    "FIELD_MISSING",
    "NOT_OBSERVABLE",
    "RUN_INCOMPLETE",
    "EVALUATION_REFUSED",
    "RUN_CONTRADICTORY",
    "UNEXPLAINED_FAILURE",
)

COMPLETENESS_PRECEDENCE: tuple[str, ...] = (
    "CONTRADICTORY",
    "INCOMPLETE",
    "UNKNOWN",
    "COMPLETE",
)

RELEASE_LIMITS: dict[str, dict[str, Any]] = {
    "COMPLETE": {
        "analysis_mode": "NORMAL",
        "release_limit": "ANY",
        "counts_as_passed": True,
    },
    "UNKNOWN": {
        "analysis_mode": "NORMAL_WITH_LIMITATION",
        "release_limit": "REVIEW",
        "counts_as_passed": True,
    },
    "INCOMPLETE": {
        "analysis_mode": "DIAGNOSIS_ONLY",
        "release_limit": "NOT_ALLOWED",
        "counts_as_passed": False,
    },
    "CONTRADICTORY": {
        "analysis_mode": "DIAGNOSIS_ONLY",
        "release_limit": "NOT_ALLOWED",
        "counts_as_passed": False,
    },
}

SCHEMA_VERSION_RE = re.compile(r"^\d+\.\d+$")
NAMESPACED_EVENT_TYPE_RE = re.compile(NAMESPACED_EVENT_TYPE_PATTERN)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RUN_STARTED_REQUIRED_FIELDS = RUN_INPUT_FIELDS
UNREGISTERED_REGISTRATION = UNREGISTERED


class InputReadError(Exception):
    pass


def is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_non_negative_int(value: Any) -> bool:
    return is_strict_int(value) and value >= 0


def is_non_negative_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and value >= 0


def is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and len(value.strip()) > 0


def is_known_str(value: Any) -> bool:
    return is_non_empty_str(value) and value.strip().upper() != "UNKNOWN"


def parse_tz_timestamp(value: Any) -> tuple[datetime | None, str | None]:
    if not is_non_empty_str(value):
        return None, "ENVELOPE_INVALID_TIMESTAMP"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None, "ENVELOPE_INVALID_TIMESTAMP"
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None, "ENVELOPE_NAIVE_TIMESTAMP"
    return parsed.astimezone(timezone.utc), None


def canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


@dataclass(frozen=True)
class ToolProfile:
    name: str
    purpose_group: str | None
    declared_effect: str | None
    effective_effect: str
    defaulted_to_write: bool
    invalid_effect: bool
    trust_level: Any
    max_age_seconds: Any


@dataclass(frozen=True)
class AgentProfile:
    agent_id: str
    agent_version: str
    profile_version: str
    adapter_version: str
    visibility_level: str
    capabilities: dict[str, str]
    tools: dict[str, ToolProfile]
    required_tools: tuple[str, ...]
    limits: dict[str, Any]
    registered_event_types: frozenset[str]
    fixed_settings: dict[str, Any]


@dataclass(frozen=True)
class ParsedEvent:
    event_id: str
    schema_version: str
    system_id: str
    system_version: str
    run_id: str
    event_type: str
    event_type_class: str
    timestamp: datetime
    timestamp_utc: str
    producer_id: str
    evidence_basis: str
    payload: dict[str, Any]
    sequence_number: int | None
    parent_event_id: str | None
    correlation_id: str | None
    causation_id: str | None
    step_id: str | None
    trace_id: str | None
    session_id: str | None
    canonical_digest: str
    payload_bytes: int
    derived_from: tuple[str, ...] | None = None
    platform_accepted: bool = True
    registration: str | None = None


@dataclass
class GapAccumulator:
    agent_version: str
    profile_version: str
    adapter_version: str
    _entries: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)

    def add(
        self,
        kind: str,
        code: str,
        stage: str,
        timestamp_utc: str | None = None,
        count: int = 1,
    ) -> None:
        if kind not in GAP_KINDS:
            raise ValueError(f"Unsupported gap kind: {kind}")
        key = (kind, code, stage)
        existing = self._entries.get(key)
        if existing is None:
            self._entries[key] = {
                "kind": kind,
                "code": code,
                "stage": stage,
                "agent_version": self.agent_version,
                "profile_version": self.profile_version,
                "adapter_version": self.adapter_version,
                "first_seen": timestamp_utc,
                "last_seen": timestamp_utc,
                "count": count,
                "resolution": None,
            }
            return
        existing["count"] += count
        if timestamp_utc is not None:
            if existing["first_seen"] is None or timestamp_utc < existing["first_seen"]:
                existing["first_seen"] = timestamp_utc
            if existing["last_seen"] is None or timestamp_utc > existing["last_seen"]:
                existing["last_seen"] = timestamp_utc

    def export(self) -> dict[str, Any]:
        counts_by_kind = {kind: 0 for kind in GAP_KINDS}
        entries = [self._entries[key] for key in sorted(self._entries)]
        for entry in entries:
            counts_by_kind[entry["kind"]] += entry["count"]
        return {
            "counts_by_kind": counts_by_kind,
            "entries": entries,
        }


def load_profile(path: Path) -> AgentProfile:
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise InputReadError(f"Unable to read profile file: {path}") from exc
    try:
        data = json.loads(raw_text)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise InputReadError(f"Profile file is not valid JSON: {path}") from exc
    if not isinstance(data, dict):
        raise InputReadError("Profile JSON must be an object")

    agent_id = data.get("agent_id")
    agent_id_str = agent_id.strip() if is_non_empty_str(agent_id) else "unknown"
    agent_version = data.get("agent_version")
    agent_version_str = agent_version.strip() if is_non_empty_str(agent_version) else "unknown"
    profile_version = data.get("profile_version")
    profile_version_str = (
        profile_version.strip() if is_non_empty_str(profile_version) else "unknown"
    )
    adapter_version = data.get("adapter_version")
    adapter_version_str = (
        adapter_version.strip() if is_non_empty_str(adapter_version) else "unknown"
    )

    raw_visibility = data.get("visibility_level")
    if isinstance(raw_visibility, str) and raw_visibility.strip().upper() in {
        "V0",
        "V1",
        "V2",
        "V3",
    }:
        visibility_level = raw_visibility.strip().upper()
    else:
        raise InputReadError("Profile visibility_level must be one of V0, V1, V2, V3")

    raw_caps = data.get("capabilities", {})
    if not isinstance(raw_caps, dict):
        raise InputReadError("Profile capabilities must be an object")
    capabilities: dict[str, str] = {}
    for cap_name in (
        "tools",
        "retrieval",
        "planning",
        "memory",
        "multi_turn",
        "multi_agent",
    ):
        raw_val = raw_caps.get(cap_name, "UNKNOWN")
        if isinstance(raw_val, str) and raw_val.strip().upper() in {"YES", "NO", "UNKNOWN"}:
            capabilities[cap_name] = raw_val.strip().upper()
        else:
            capabilities[cap_name] = "UNKNOWN"

    raw_tools = data.get("tools", [])
    if not isinstance(raw_tools, list):
        raise InputReadError("Profile tools must be a list")
    tools: dict[str, ToolProfile] = {}
    for item in raw_tools:
        if not isinstance(item, dict) or not is_non_empty_str(item.get("name")):
            raise InputReadError("Each profile tool must be an object with a non-empty name")
        name = item["name"].strip()
        raw_effect = item.get("effect")
        if raw_effect is None or (isinstance(raw_effect, str) and not raw_effect.strip()):
            declared_effect = None
            effective_effect = "WRITE"
            defaulted_to_write = True
            invalid_effect = False
        elif isinstance(raw_effect, str) and raw_effect.strip().upper() in {"READ", "WRITE"}:
            declared_effect = raw_effect.strip().upper()
            effective_effect = declared_effect
            defaulted_to_write = False
            invalid_effect = False
        else:
            declared_effect = None
            effective_effect = "WRITE"
            defaulted_to_write = True
            invalid_effect = True
        purpose_raw = item.get("purpose_group")
        purpose_group = purpose_raw.strip() if is_non_empty_str(purpose_raw) else None
        max_age = item.get("max_age_seconds")
        if max_age is None:
            max_age = item.get("max_age")
        if max_age is None:
            max_age = item.get("max_data_age_seconds")
        tools[name] = ToolProfile(
            name=name,
            purpose_group=purpose_group,
            declared_effect=declared_effect,
            effective_effect=effective_effect,
            defaulted_to_write=defaulted_to_write,
            invalid_effect=invalid_effect,
            trust_level=item.get("trust_level"),
            max_age_seconds=max_age,
        )

    raw_required = data.get("required_tools", [])
    if not isinstance(raw_required, list):
        raise InputReadError("Profile required_tools must be a list")
    required_names: set[str] = set()
    for item in raw_required:
        if is_non_empty_str(item):
            required_names.add(item.strip())
        elif isinstance(item, dict) and is_non_empty_str(item.get("name")):
            required_names.add(item["name"].strip())

    raw_limits = data.get("limits", {})
    if not isinstance(raw_limits, dict):
        raise InputReadError("Profile limits must be an object")

    raw_registered = data.get("registered_event_types")
    if raw_registered is None:
        raw_registered = data.get("registered_namespaced_event_types", [])
    if not isinstance(raw_registered, list):
        raise InputReadError("Profile registered_event_types must be a list")
    registered_event_types = frozenset(
        item.strip() for item in raw_registered if is_non_empty_str(item)
    )

    raw_fixed = data.get("fixed_settings", {})
    if not isinstance(raw_fixed, dict):
        raise InputReadError("Profile fixed_settings must be an object")

    return AgentProfile(
        agent_id=agent_id_str,
        agent_version=agent_version_str,
        profile_version=profile_version_str,
        adapter_version=adapter_version_str,
        visibility_level=visibility_level,
        capabilities=capabilities,
        tools=tools,
        required_tools=tuple(sorted(required_names)),
        limits=dict(raw_limits),
        registered_event_types=registered_event_types,
        fixed_settings=dict(raw_fixed),
    )


def read_events_lines(path: Path) -> list[str]:
    try:
        raw_text = path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise InputReadError(f"Unable to read events file: {path}") from exc
    return [line[:-1] if line.endswith("\r") else line for line in raw_text.split("\n")]
