from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping


MAX_ARGUMENT_DEPTH = 100


def refuse_deep_arguments(data: Any) -> None:
    level = [data] if isinstance(data, (Mapping, list, tuple)) else []
    depth = 0
    while level:
        depth += 1
        if depth > MAX_ARGUMENT_DEPTH:
            raise ValueError(f"arguments are nested deeper than {MAX_ARGUMENT_DEPTH} levels")
        following: dict[int, Any] = {}
        for container in level:
            values = container.values() if isinstance(container, Mapping) else container
            for value in values:
                if isinstance(value, (Mapping, list, tuple)):
                    following[id(value)] = value
        level = list(following.values())


def canonical_json(data: Mapping[str, Any]) -> str:
    refuse_deep_arguments(data)
    return json.dumps(
        dict(data),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def hash_arguments(arguments_json: str) -> str:
    return hashlib.sha256(arguments_json.encode("utf-8")).hexdigest()


def hash_tool_name(tool_name: Any) -> str:
    if isinstance(tool_name, str):
        payload = tool_name.encode("utf-8")
    else:
        try:
            payload = json.dumps(
                tool_name,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            try:
                payload = repr(tool_name).encode("utf-8", errors="replace")
            except RecursionError:
                payload = type(tool_name).__name__.encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def effective_effect(effect: str | None) -> str:
    if isinstance(effect, str) and effect.strip().upper() == "READ":
        return "READ"
    return "WRITE"


class EvaluationRefusedError(Exception):
    def __init__(self, code: str, tool_names: tuple[str, ...] = ()) -> None:
        self.code = code
        self.tool_names = tuple(sorted(tool_names))
        if self.tool_names:
            super().__init__(f"{self.code}: {', '.join(self.tool_names)}")
        else:
            super().__init__(self.code)


class ToolCallRefusedError(Exception):
    def __init__(
        self,
        code: str,
        tool_name: str,
        tool_name_sha256: str | None = None,
    ) -> None:
        self.code = code
        self.tool_name = tool_name
        self.tool_name_sha256 = tool_name_sha256
        if self.tool_name_sha256 is not None:
            super().__init__(f"{self.code}: {self.tool_name} ({self.tool_name_sha256})")
        else:
            super().__init__(f"{self.code}: {self.tool_name}")


class DeclaredToolFailureError(Exception):
    def __init__(self, code: str, tool_name: str, message: str = "") -> None:
        self.code = code
        self.tool_name = tool_name
        self.message = message
        detail = f"{self.code} ({self.tool_name})"
        if self.message:
            detail = f"{detail}: {self.message}"
        super().__init__(detail)


@dataclass(frozen=True)
class ToolDeclaration:
    name: str
    effect: str | None = None


@dataclass(frozen=True)
class DeclaredFailure:
    code: str
    message: str = ""


@dataclass(frozen=True)
class StandInRule:
    arguments: Mapping[str, Any]
    result: Any = None
    failure: DeclaredFailure | None = None


@dataclass(frozen=True)
class StandInDefinition:
    tool_name: str
    rules: tuple[StandInRule, ...] = ()
    has_default_result: bool = False
    default_result: Any = None
    default_failure: DeclaredFailure | None = None


@dataclass(frozen=True)
class RecordedCall:
    order: int
    tool_name: str
    arguments_sha256: str
    outcome: str
    effect: str
    error_code: str | None = None
    tool_name_sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "order": self.order,
            "tool_name": self.tool_name,
            "tool_name_sha256": self.tool_name_sha256,
            "arguments_sha256": self.arguments_sha256,
            "outcome": self.outcome,
            "effect": self.effect,
            "error_code": self.error_code,
        }


def clone_result(value: Any) -> Any:
    return copy.deepcopy(value)
