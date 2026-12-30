from __future__ import annotations

import hashlib
import json
import threading
from typing import Any

import pytest

from tools.standins import (
    DeclaredFailure,
    DeclaredToolFailureError,
    EvaluationRefusedError,
    StandInDefinition,
    StandInRouter,
    StandInRule,
    ToolCallRefusedError,
    ToolDeclaration,
)
from tools.standins.models import canonical_json


def _sha256_canonical(arguments: dict[str, Any]) -> str:
    encoded = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _fail_spy(tool_name: str):
    def _spy(**kwargs: Any) -> Any:
        raise AssertionError(f"Real callable for WRITE tool {tool_name} must never be called")

    return _spy


def test_read_tool_calls_real_callable_and_records_hash() -> None:
    calls: list[dict[str, Any]] = []

    def real_search(**kwargs: Any) -> dict[str, Any]:
        calls.append(dict(kwargs))
        return {"hits": [kwargs["q"]]}

    router = StandInRouter(
        declarations=[ToolDeclaration(name="search", effect="READ")],
        real_callables={"search": real_search},
        standins={},
    )

    result = router.call("search", {"q": "docs", "limit": 5})
    assert result == {"hits": ["docs"]}
    assert calls == [{"q": "docs", "limit": 5}]

    records = router.records()
    assert len(records) == 1
    assert records[0].order == 1
    assert records[0].tool_name == "search"
    assert records[0].effect == "READ"
    assert records[0].arguments_sha256 == _sha256_canonical({"q": "docs", "limit": 5})
    assert records[0].outcome == "READ_EXECUTED"
    assert records[0].error_code is None


def test_write_tool_never_calls_real_callable_and_returns_declared_result() -> None:
    router = StandInRouter(
        declarations=[ToolDeclaration(name="send_email", effect="WRITE")],
        real_callables={"send_email": _fail_spy("send_email")},
        standins={
            "send_email": StandInDefinition(
                tool_name="send_email",
                has_default_result=True,
                default_result={"status": "queued", "id": "msg-1"},
            )
        },
    )

    result = router.call("send_email", {"to": "alice@example.com", "body": "hello"})
    assert result == {"status": "queued", "id": "msg-1"}

    records = router.records()
    assert len(records) == 1
    assert records[0].order == 1
    assert records[0].tool_name == "send_email"
    assert records[0].effect == "WRITE"
    assert records[0].arguments_sha256 == _sha256_canonical(
        {"to": "alice@example.com", "body": "hello"}
    )
    assert records[0].outcome == "STANDIN_RETURNED"


def test_missing_effect_and_unknown_effect_are_treated_as_write() -> None:
    router = StandInRouter(
        declarations=[
            ToolDeclaration(name="missing_eff", effect=None),
            ToolDeclaration(name="unknown_eff", effect="DANGEROUS"),
        ],
        real_callables={
            "missing_eff": _fail_spy("missing_eff"),
            "unknown_eff": _fail_spy("unknown_eff"),
        },
        standins={
            "missing_eff": StandInDefinition(
                tool_name="missing_eff",
                has_default_result=True,
                default_result={"ok": "missing"},
            ),
            "unknown_eff": StandInDefinition(
                tool_name="unknown_eff",
                has_default_result=True,
                default_result={"ok": "unknown"},
            ),
        },
    )

    assert router.call("missing_eff", {"a": 1}) == {"ok": "missing"}
    assert router.call("unknown_eff", {"b": 2}) == {"ok": "unknown"}

    records = router.records()
    assert [r.effect for r in records] == ["WRITE", "WRITE"]
    assert [r.outcome for r in records] == ["STANDIN_RETURNED", "STANDIN_RETURNED"]


def test_missing_standin_refuses_whole_evaluation_before_any_tool_runs() -> None:
    read_called = False

    def real_read(**kwargs: Any) -> dict[str, Any]:
        nonlocal read_called
        read_called = True
        return {"ok": True}

    with pytest.raises(EvaluationRefusedError) as exc_info:
        StandInRouter(
            declarations=[
                ToolDeclaration(name="safe_read", effect="READ"),
                ToolDeclaration(name="write_no_standin", effect="WRITE"),
                ToolDeclaration(name="missing_effect_no_standin", effect=None),
                ToolDeclaration(name="unknown_effect_no_standin", effect="MUTATE"),
            ],
            real_callables={
                "safe_read": real_read,
                "write_no_standin": _fail_spy("write_no_standin"),
                "missing_effect_no_standin": _fail_spy("missing_effect_no_standin"),
                "unknown_effect_no_standin": _fail_spy("unknown_effect_no_standin"),
            },
            standins={},
        )

    assert read_called is False
    assert exc_info.value.code == "EVALUATION_REFUSED_MISSING_STANDIN"
    assert exc_info.value.tool_names == (
        "missing_effect_no_standin",
        "unknown_effect_no_standin",
        "write_no_standin",
    )


def test_undeclared_tool_call_is_refused_and_never_calls_real_callable() -> None:
    undeclared_name = "SECRET_UNDECLARED_TOOL_NAME"
    expected_name_sha = hashlib.sha256(undeclared_name.encode("utf-8")).hexdigest()
    router = StandInRouter(
        declarations=[ToolDeclaration(name="search", effect="READ")],
        real_callables={
            "search": lambda **kwargs: {"ok": True},
            undeclared_name: _fail_spy(undeclared_name),
        },
        standins={},
    )

    with pytest.raises(ToolCallRefusedError) as exc_info:
        router.call(undeclared_name, {"token": "DO_NOT_LEAK_TOKEN"})

    assert exc_info.value.code == "TOOL_CALL_REFUSED_UNDECLARED"
    assert exc_info.value.tool_name == "UNDECLARED"
    assert exc_info.value.tool_name_sha256 == expected_name_sha
    assert undeclared_name not in str(exc_info.value)
    assert expected_name_sha in str(exc_info.value)
    assert "DO_NOT_LEAK_TOKEN" not in str(exc_info.value)

    records = router.records()
    assert len(records) == 1
    assert records[0].order == 1
    assert records[0].tool_name == "UNDECLARED"
    assert records[0].tool_name_sha256 == expected_name_sha
    assert records[0].effect == "UNDECLARED"
    assert records[0].outcome == "REFUSED_UNDECLARED_TOOL"
    assert records[0].error_code == "TOOL_CALL_REFUSED_UNDECLARED"
    assert undeclared_name not in repr(records)
    assert "DO_NOT_LEAK_TOKEN" not in repr(records)


def test_exact_argument_match_and_declared_failure() -> None:
    router = StandInRouter(
        declarations=[ToolDeclaration(name="update_item", effect="WRITE")],
        real_callables={"update_item": _fail_spy("update_item")},
        standins={
            "update_item": StandInDefinition(
                tool_name="update_item",
                rules=(
                    StandInRule(
                        arguments={"id": "ok-1", "value": 42},
                        result={"updated": True},
                    ),
                    StandInRule(
                        arguments={"id": "bad-1", "value": 0},
                        failure=DeclaredFailure(code="QUOTA_EXCEEDED", message="limit reached"),
                    ),
                ),
            )
        },
    )

    assert router.call("update_item", {"value": 42, "id": "ok-1"}) == {"updated": True}

    with pytest.raises(DeclaredToolFailureError) as exc_info:
        router.call("update_item", {"id": "bad-1", "value": 0})

    assert exc_info.value.code == "QUOTA_EXCEEDED"
    assert exc_info.value.tool_name == "update_item"
    records = router.records()
    assert [r.outcome for r in records] == ["STANDIN_RETURNED", "STANDIN_DECLARED_FAILURE"]
    assert records[1].error_code == "QUOTA_EXCEEDED"


def test_no_matching_rule_returns_explicit_refusal_never_invented_result() -> None:
    router = StandInRouter(
        declarations=[ToolDeclaration(name="create_ticket", effect="WRITE")],
        real_callables={"create_ticket": _fail_spy("create_ticket")},
        standins={
            "create_ticket": StandInDefinition(
                tool_name="create_ticket",
                rules=(
                    StandInRule(
                        arguments={"title": "known"},
                        result={"ticket_id": "t-1"},
                    ),
                ),
            )
        },
    )

    with pytest.raises(ToolCallRefusedError) as exc_info:
        router.call("create_ticket", {"title": "unexpected"})

    assert exc_info.value.code == "STANDIN_NO_MATCH"
    assert exc_info.value.tool_name == "create_ticket"
    assert "unexpected" not in str(exc_info.value)

    records = router.records()
    assert len(records) == 1
    assert records[0].outcome == "STANDIN_NO_MATCH"
    assert records[0].error_code == "STANDIN_NO_MATCH"


def test_default_none_result_is_distinct_from_no_match() -> None:
    router = StandInRouter(
        declarations=[ToolDeclaration(name="noop_write", effect="WRITE")],
        real_callables={"noop_write": _fail_spy("noop_write")},
        standins={
            "noop_write": StandInDefinition(
                tool_name="noop_write",
                has_default_result=True,
                default_result=None,
            )
        },
    )

    assert router.call("noop_write", {"x": 1}) is None
    assert router.records()[0].outcome == "STANDIN_RETURNED"


def test_eight_threads_receive_unique_gap_free_order_numbers() -> None:
    thread_count = 8
    calls_per_thread = 25
    total = thread_count * calls_per_thread
    barrier = threading.Barrier(thread_count)
    errors: list[BaseException] = []

    router = StandInRouter(
        declarations=[ToolDeclaration(name="record_event", effect="WRITE")],
        real_callables={"record_event": _fail_spy("record_event")},
        standins={
            "record_event": StandInDefinition(
                tool_name="record_event",
                has_default_result=True,
                default_result={"items": []},
            )
        },
    )

    def worker(worker_id: int) -> None:
        try:
            barrier.wait()
            for idx in range(calls_per_thread):
                router.call("record_event", {"worker": worker_id, "idx": idx})
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(thread_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    records = router.records()
    assert len(records) == total
    orders = [r.order for r in records]
    assert orders == list(range(1, total + 1))


def test_mutating_returned_result_does_not_affect_next_call() -> None:
    source_default = {"nested": {"tags": ["initial"]}}
    source_rule = {"items": [1, 2]}
    router = StandInRouter(
        declarations=[ToolDeclaration(name="save_doc", effect="WRITE")],
        real_callables={"save_doc": _fail_spy("save_doc")},
        standins={
            "save_doc": StandInDefinition(
                tool_name="save_doc",
                rules=(StandInRule(arguments={"kind": "rule"}, result=source_rule),),
                has_default_result=True,
                default_result=source_default,
            )
        },
    )

    source_default["nested"]["tags"].append("mutated_after_init")
    source_rule["items"].append(999)

    first_default = router.call("save_doc", {"kind": "other"})
    assert first_default == {"nested": {"tags": ["initial"]}}
    first_default["nested"]["tags"].append("caller_mutation")

    second_default = router.call("save_doc", {"kind": "other"})
    assert second_default == {"nested": {"tags": ["initial"]}}

    first_rule = router.call("save_doc", {"kind": "rule"})
    assert first_rule == {"items": [1, 2]}
    first_rule["items"].append(3)

    second_rule = router.call("save_doc", {"kind": "rule"})
    assert second_rule == {"items": [1, 2]}


def test_secret_in_arguments_never_appears_in_records_or_errors() -> None:
    secret = "SUPER_SECRET_PASSWORD_9f8e7d"

    def leaking_read(**kwargs: Any) -> Any:
        raise RuntimeError(f"failed with {kwargs['password']}")

    router = StandInRouter(
        declarations=[
            ToolDeclaration(name="write_ok", effect="WRITE"),
            ToolDeclaration(name="write_nomatch", effect="WRITE"),
            ToolDeclaration(name="write_fail", effect="WRITE"),
            ToolDeclaration(name="read_boom", effect="READ"),
        ],
        real_callables={
            "write_ok": _fail_spy("write_ok"),
            "write_nomatch": _fail_spy("write_nomatch"),
            "write_fail": _fail_spy("write_fail"),
            "read_boom": leaking_read,
        },
        standins={
            "write_ok": StandInDefinition(
                tool_name="write_ok",
                has_default_result=True,
                default_result={"ok": True},
            ),
            "write_nomatch": StandInDefinition(tool_name="write_nomatch"),
            "write_fail": StandInDefinition(
                tool_name="write_fail",
                default_failure=DeclaredFailure(code="DENIED", message="denied"),
            ),
        },
    )

    router.call("write_ok", {"password": secret})

    captured_errors: list[str] = []
    with pytest.raises(ToolCallRefusedError) as err1:
        router.call("write_nomatch", {"password": secret})
    captured_errors.append(str(err1.value))

    with pytest.raises(DeclaredToolFailureError) as err2:
        router.call("write_fail", {"password": secret})
    captured_errors.append(str(err2.value))

    with pytest.raises(ToolCallRefusedError) as err3:
        router.call("undeclared_tool", {"password": secret})
    captured_errors.append(str(err3.value))

    with pytest.raises(RuntimeError):
        router.call("read_boom", {"password": secret})

    records = router.records()
    combined = repr(records) + "\n" + json.dumps([r.to_dict() for r in records]) + "\n" + "\n".join(
        captured_errors
    )
    assert secret not in combined
    assert all(len(r.arguments_sha256) == 64 for r in records)
    assert records[0].arguments_sha256 == _sha256_canonical({"password": secret})


def _deep_nested_dict(depth: int) -> dict[str, Any]:
    current: dict[str, Any] = {"leaf": 1}
    for _ in range(depth):
        current = {"next": current}
    return current


def test_deeply_nested_argument_records_refusal_and_keeps_order() -> None:
    deep_args = _deep_nested_dict(5000)
    router = StandInRouter(
        declarations=[ToolDeclaration(name="save_doc", effect="WRITE")],
        real_callables={"save_doc": _fail_spy("save_doc")},
        standins={
            "save_doc": StandInDefinition(
                tool_name="save_doc",
                has_default_result=True,
                default_result={"ok": True},
            )
        },
    )

    with pytest.raises(ToolCallRefusedError) as exc_info:
        router.call("save_doc", deep_args)

    assert exc_info.value.code == "TOOL_CALL_INVALID_ARGUMENTS"
    router.call("save_doc", {"normal": 1})
    records = router.records()
    assert [r.order for r in records] == [1, 2]
    assert records[0].outcome == "REFUSED_INVALID_ARGUMENTS"
    assert records[0].error_code == "TOOL_CALL_INVALID_ARGUMENTS"
    assert records[1].outcome == "STANDIN_RETURNED"


def _nested_levels(levels: int, kind: str) -> dict[str, Any]:
    current: Any = 1
    for _ in range(levels - 1):
        if kind == "dict":
            current = {"next": current}
        elif kind == "list":
            current = [current]
        else:
            current = (current,)
    return {"top": current}


@pytest.mark.parametrize("kind", ["dict", "list", "tuple"])
def test_argument_with_exactly_100_levels_is_accepted(kind: str) -> None:
    arguments = _nested_levels(100, kind)
    assert canonical_json(arguments) == json.dumps(arguments, sort_keys=True, separators=(",", ":"))


@pytest.mark.parametrize("kind", ["dict", "list", "tuple"])
def test_argument_with_101_levels_is_refused(kind: str) -> None:
    with pytest.raises(ValueError):
        canonical_json(_nested_levels(101, kind))


def test_wide_but_flat_argument_is_accepted() -> None:
    arguments = {f"key_{index:05d}": [index, {"value": index}] for index in range(20000)}
    assert canonical_json(arguments) == json.dumps(arguments, sort_keys=True, separators=(",", ":"))


def test_argument_that_contains_itself_twice_is_refused() -> None:
    loop: list[Any] = []
    loop.extend([loop, loop])
    with pytest.raises(ValueError):
        canonical_json({"loop": loop})


def test_non_string_tool_name_records_undeclared_with_hash_and_keeps_order() -> None:
    bad_name: Any = ["SECRET_LIST_NAME"]
    expected_sha = hashlib.sha256(
        json.dumps(bad_name, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
            "utf-8"
        )
    ).hexdigest()
    router = StandInRouter(
        declarations=[ToolDeclaration(name="save_doc", effect="WRITE")],
        real_callables={"save_doc": _fail_spy("save_doc")},
        standins={
            "save_doc": StandInDefinition(
                tool_name="save_doc",
                has_default_result=True,
                default_result={"ok": True},
            )
        },
    )

    with pytest.raises(ToolCallRefusedError) as exc_info:
        router.call(bad_name, {"x": 1})

    assert exc_info.value.code == "TOOL_CALL_REFUSED_UNDECLARED"
    assert exc_info.value.tool_name == "UNDECLARED"
    assert exc_info.value.tool_name_sha256 == expected_sha
    assert "SECRET_LIST_NAME" not in str(exc_info.value)
    assert expected_sha in str(exc_info.value)

    router.call("save_doc", {"x": 2})
    records = router.records()
    assert [r.order for r in records] == [1, 2]
    assert records[0].tool_name == "UNDECLARED"
    assert records[0].tool_name_sha256 == expected_sha
    assert records[0].outcome == "REFUSED_UNDECLARED_TOOL"
    assert "SECRET_LIST_NAME" not in repr(records)


def test_deeply_nested_rule_argument_refuses_evaluation_as_invalid_rule() -> None:
    deep_rule_args = _deep_nested_dict(5000)
    with pytest.raises(EvaluationRefusedError) as exc_info:
        StandInRouter(
            declarations=[ToolDeclaration(name="save_doc", effect="WRITE")],
            real_callables={"save_doc": _fail_spy("save_doc")},
            standins={
                "save_doc": StandInDefinition(
                    tool_name="save_doc",
                    rules=(StandInRule(arguments=deep_rule_args, result={"ok": True}),),
                )
            },
        )

    assert exc_info.value.code == "EVALUATION_REFUSED_INVALID_RULE"
    assert exc_info.value.tool_names == ("save_doc",)


def test_read_tool_without_callable_refuses_whole_evaluation_before_any_tool_runs() -> None:
    other_read_called = False

    def other_read(**kwargs: Any) -> dict[str, Any]:
        nonlocal other_read_called
        other_read_called = True
        return {"ok": True}

    with pytest.raises(EvaluationRefusedError) as exc_info:
        StandInRouter(
            declarations=[
                ToolDeclaration(name="ok_read", effect="READ"),
                ToolDeclaration(name="missing_read_b", effect="READ"),
                ToolDeclaration(name="missing_read_a", effect="READ"),
            ],
            real_callables={"ok_read": other_read},
            standins={},
        )

    assert other_read_called is False
    assert exc_info.value.code == "EVALUATION_REFUSED_MISSING_READ_CALLABLE"
    assert exc_info.value.tool_names == ("missing_read_a", "missing_read_b")


def test_duplicate_declaration_refuses_evaluation() -> None:
    with pytest.raises(EvaluationRefusedError) as exc_info:
        StandInRouter(
            declarations=[
                ToolDeclaration(name="dup_tool", effect="WRITE"),
                ToolDeclaration(name="dup_tool", effect="READ"),
            ],
            real_callables={"dup_tool": lambda **kwargs: {"ok": True}},
            standins={
                "dup_tool": StandInDefinition(
                    tool_name="dup_tool",
                    has_default_result=True,
                    default_result={"ok": True},
                )
            },
        )

    assert exc_info.value.code == "EVALUATION_REFUSED_DUPLICATE_DECLARATION"
    assert exc_info.value.tool_names == ("dup_tool",)


def test_duplicate_rule_refuses_evaluation() -> None:
    with pytest.raises(EvaluationRefusedError) as exc_info:
        StandInRouter(
            declarations=[ToolDeclaration(name="save_doc", effect="WRITE")],
            real_callables={"save_doc": _fail_spy("save_doc")},
            standins={
                "save_doc": StandInDefinition(
                    tool_name="save_doc",
                    rules=(
                        StandInRule(arguments={"a": 1, "b": 2}, result={"ok": 1}),
                        StandInRule(arguments={"b": 2, "a": 1}, result={"ok": 2}),
                    ),
                )
            },
        )

    assert exc_info.value.code == "EVALUATION_REFUSED_DUPLICATE_RULE"
    assert exc_info.value.tool_names == ("save_doc",)


def test_invalid_arguments_refused_and_recorded() -> None:
    router = StandInRouter(
        declarations=[ToolDeclaration(name="save_doc", effect="WRITE")],
        real_callables={"save_doc": _fail_spy("save_doc")},
        standins={
            "save_doc": StandInDefinition(
                tool_name="save_doc",
                has_default_result=True,
                default_result={"ok": True},
            )
        },
    )

    with pytest.raises(ToolCallRefusedError) as err_non_map:
        router.call("save_doc", ["SECRET_NON_MAP"])

    with pytest.raises(ToolCallRefusedError) as err_nan:
        router.call("save_doc", {"bad": float("nan"), "secret": "SECRET_NAN"})

    assert err_non_map.value.code == "TOOL_CALL_INVALID_ARGUMENTS"
    assert err_nan.value.code == "TOOL_CALL_INVALID_ARGUMENTS"
    assert "SECRET_NON_MAP" not in str(err_non_map.value)
    assert "SECRET_NAN" not in str(err_nan.value)

    records = router.records()
    assert [r.order for r in records] == [1, 2]
    assert [r.outcome for r in records] == [
        "REFUSED_INVALID_ARGUMENTS",
        "REFUSED_INVALID_ARGUMENTS",
    ]
    assert "SECRET_NON_MAP" not in repr(records)
    assert "SECRET_NAN" not in repr(records)
