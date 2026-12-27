from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from .models import (
    DeclaredFailure,
    DeclaredToolFailureError,
    EvaluationRefusedError,
    RecordedCall,
    StandInDefinition,
    ToolCallRefusedError,
    ToolDeclaration,
    canonical_json,
    clone_result,
    effective_effect,
    hash_arguments,
    hash_tool_name,
)


@dataclass(frozen=True)
class _CompiledRule:
    result: Any
    failure: DeclaredFailure | None


@dataclass(frozen=True)
class _CompiledStandIn:
    rules_by_json: dict[str, _CompiledRule]
    has_default_result: bool
    default_result: Any
    default_failure: DeclaredFailure | None


class StandInRouter:
    def __init__(
        self,
        declarations: Sequence[ToolDeclaration],
        real_callables: Mapping[str, Callable[..., Any]],
        standins: Mapping[str, StandInDefinition],
    ) -> None:
        self._lock = threading.Lock()
        self._next_order = 1
        self._records: dict[int, RecordedCall] = {}
        self._effects: dict[str, str] = {}
        self._real_callables: dict[str, Callable[..., Any]] = dict(real_callables)
        self._standins: dict[str, _CompiledStandIn] = {}

        duplicates: set[str] = set()
        invalid_names = False
        for decl in declarations:
            if not isinstance(decl.name, str) or not decl.name.strip():
                invalid_names = True
                continue
            name = decl.name.strip()
            if name in self._effects:
                duplicates.add(name)
                continue
            self._effects[name] = effective_effect(decl.effect)

        if invalid_names:
            raise EvaluationRefusedError("EVALUATION_REFUSED_INVALID_DECLARATION")
        if duplicates:
            raise EvaluationRefusedError(
                "EVALUATION_REFUSED_DUPLICATE_DECLARATION",
                tuple(sorted(duplicates)),
            )

        missing_standins: list[str] = []
        missing_read_callables: list[str] = []
        for name, eff in sorted(self._effects.items()):
            if eff == "WRITE":
                definition = standins.get(name)
                if definition is None:
                    missing_standins.append(name)
                else:
                    self._standins[name] = self._compile_standin(name, definition)
            else:
                real_fn = self._real_callables.get(name)
                if real_fn is None or not callable(real_fn):
                    missing_read_callables.append(name)

        if missing_standins:
            raise EvaluationRefusedError(
                "EVALUATION_REFUSED_MISSING_STANDIN",
                tuple(sorted(missing_standins)),
            )
        if missing_read_callables:
            raise EvaluationRefusedError(
                "EVALUATION_REFUSED_MISSING_READ_CALLABLE",
                tuple(sorted(missing_read_callables)),
            )

    def _compile_standin(
        self,
        tool_name: str,
        definition: StandInDefinition,
    ) -> _CompiledStandIn:
        if definition.tool_name != tool_name:
            raise EvaluationRefusedError(
                "EVALUATION_REFUSED_STANDIN_NAME_MISMATCH",
                (tool_name,),
            )
        rules_by_json: dict[str, _CompiledRule] = {}
        for rule in definition.rules:
            if not isinstance(rule.arguments, Mapping):
                raise EvaluationRefusedError(
                    "EVALUATION_REFUSED_INVALID_RULE",
                    (tool_name,),
                )
            try:
                args_json = canonical_json(rule.arguments)
            except (TypeError, ValueError, RecursionError) as exc:
                raise EvaluationRefusedError(
                    "EVALUATION_REFUSED_INVALID_RULE",
                    (tool_name,),
                ) from exc
            if args_json in rules_by_json:
                raise EvaluationRefusedError(
                    "EVALUATION_REFUSED_DUPLICATE_RULE",
                    (tool_name,),
                )
            rules_by_json[args_json] = _CompiledRule(
                result=clone_result(rule.result),
                failure=rule.failure,
            )
        return _CompiledStandIn(
            rules_by_json=rules_by_json,
            has_default_result=definition.has_default_result,
            default_result=clone_result(definition.default_result),
            default_failure=definition.default_failure,
        )

    def _allocate_order(self) -> int:
        with self._lock:
            order = self._next_order
            self._next_order += 1
            return order

    def _store_record(self, record: RecordedCall) -> None:
        with self._lock:
            self._records[record.order] = record

    def records(self) -> tuple[RecordedCall, ...]:
        with self._lock:
            return tuple(self._records[order] for order in sorted(self._records))

    def call(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> Any:
        order = self._allocate_order()
        raw_args = {} if arguments is None else arguments
        args_json: str | None = None
        if isinstance(raw_args, Mapping):
            try:
                args_json = canonical_json(raw_args)
            except (TypeError, ValueError, RecursionError):
                args_json = None
        args_digest = hash_arguments(args_json if args_json is not None else "")

        if not isinstance(tool_name, str) or tool_name not in self._effects:
            name_sha = hash_tool_name(tool_name)
            self._store_record(
                RecordedCall(
                    order=order,
                    tool_name="UNDECLARED",
                    tool_name_sha256=name_sha,
                    arguments_sha256=args_digest,
                    outcome="REFUSED_UNDECLARED_TOOL",
                    effect="UNDECLARED",
                    error_code="TOOL_CALL_REFUSED_UNDECLARED",
                )
            )
            raise ToolCallRefusedError(
                "TOOL_CALL_REFUSED_UNDECLARED",
                "UNDECLARED",
                tool_name_sha256=name_sha,
            )

        effect = self._effects[tool_name]
        if args_json is None:
            self._store_record(
                RecordedCall(
                    order=order,
                    tool_name=tool_name,
                    arguments_sha256=args_digest,
                    outcome="REFUSED_INVALID_ARGUMENTS",
                    effect=effect,
                    error_code="TOOL_CALL_INVALID_ARGUMENTS",
                )
            )
            raise ToolCallRefusedError("TOOL_CALL_INVALID_ARGUMENTS", tool_name)

        if effect == "READ":
            real_fn = self._real_callables.get(tool_name)
            if real_fn is None:
                self._store_record(
                    RecordedCall(
                        order=order,
                        tool_name=tool_name,
                        arguments_sha256=args_digest,
                        outcome="REFUSED_MISSING_READ_CALLABLE",
                        effect="READ",
                        error_code="READ_CALLABLE_MISSING",
                    )
                )
                raise ToolCallRefusedError("READ_CALLABLE_MISSING", tool_name)
            try:
                result = real_fn(**dict(raw_args))
            except BaseException as exc:
                self._store_record(
                    RecordedCall(
                        order=order,
                        tool_name=tool_name,
                        arguments_sha256=args_digest,
                        outcome="READ_FAILED",
                        effect="READ",
                        error_code=type(exc).__name__,
                    )
                )
                raise
            self._store_record(
                RecordedCall(
                    order=order,
                    tool_name=tool_name,
                    arguments_sha256=args_digest,
                    outcome="READ_EXECUTED",
                    effect="READ",
                )
            )
            return result

        compiled = self._standins[tool_name]
        matched_rule = compiled.rules_by_json.get(args_json)
        if matched_rule is not None:
            if matched_rule.failure is not None:
                self._store_record(
                    RecordedCall(
                        order=order,
                        tool_name=tool_name,
                        arguments_sha256=args_digest,
                        outcome="STANDIN_DECLARED_FAILURE",
                        effect="WRITE",
                        error_code=matched_rule.failure.code,
                    )
                )
                raise DeclaredToolFailureError(
                    code=matched_rule.failure.code,
                    tool_name=tool_name,
                    message=matched_rule.failure.message,
                )
            self._store_record(
                RecordedCall(
                    order=order,
                    tool_name=tool_name,
                    arguments_sha256=args_digest,
                    outcome="STANDIN_RETURNED",
                    effect="WRITE",
                )
            )
            return clone_result(matched_rule.result)

        if compiled.default_failure is not None:
            self._store_record(
                RecordedCall(
                    order=order,
                    tool_name=tool_name,
                    arguments_sha256=args_digest,
                    outcome="STANDIN_DECLARED_FAILURE",
                    effect="WRITE",
                    error_code=compiled.default_failure.code,
                )
            )
            raise DeclaredToolFailureError(
                code=compiled.default_failure.code,
                tool_name=tool_name,
                message=compiled.default_failure.message,
            )

        if compiled.has_default_result:
            self._store_record(
                RecordedCall(
                    order=order,
                    tool_name=tool_name,
                    arguments_sha256=args_digest,
                    outcome="STANDIN_RETURNED",
                    effect="WRITE",
                )
            )
            return clone_result(compiled.default_result)

        self._store_record(
            RecordedCall(
                order=order,
                tool_name=tool_name,
                arguments_sha256=args_digest,
                outcome="STANDIN_NO_MATCH",
                effect="WRITE",
                error_code="STANDIN_NO_MATCH",
            )
        )
        raise ToolCallRefusedError("STANDIN_NO_MATCH", tool_name)
