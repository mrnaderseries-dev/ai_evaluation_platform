# Write-Tool Stand-Ins Report

Contract reference: `docs/contracts/agent_event_contract_v1.md` (draft 7, section 7).
Worktree: `C:\Users\user\aep-conformance`.
Interpreter: `C:/Users/user/AppData/Local/Programs/Python/Python312/python.exe`.

## Note on Prior Conformance Fixes

No "five conformance fixes" request was received in this session, and no files in `tools/conformance/` or `tests/conformance/` were modified after the initial conformance checker task. The existing conformance test suite (`tests/conformance`) was re-run unchanged alongside `tests/standins` and passed 24/24.

## Files Created

- `tools/standins/__init__.py`
- `tools/standins/models.py`
- `tools/standins/router.py`
- `tests/standins/test_standins.py`
- `docs/reports/tool_standins.md`

No files in `src/` were imported or edited. Standard library only (plus `pytest` in tests). No Git commands, no code comments, no placeholders.

## Verification Summary

| Check | Result | Status |
|---|---|---|
| Initial run: `pytest tests/standins -v` (before implementation) | Collection failed with `ModuleNotFoundError: No module named 'tools.standins'` | TESTED AND FAILED (expected tests-first failure) |
| Post-implementation: `pytest tests/standins -v` | 11 passed, 0 failed in 0.15s | TESTED AND PASSED |
| Mutation checks (9 mutations across behaviours 1–7) | 9/9 exited non-zero (`rc=1`) and restored byte-for-byte (`RESTORED_EXACT=True`) | TESTED AND PASSED |
| First combined run: `pytest tests/standins tests/conformance -v` | 35 passed, 0 failed in 18.50s (11 stand-ins + 24 conformance) | TESTED AND PASSED |
| Part B tests-first run: `pytest tests/standins -v` | 5 failed, 13 passed in 0.94s (undeclared name leaked, `RecursionError` on deep args and deep rule, `TypeError` on non-string tool name, missing `READ` callable not refused at preflight) | TESTED AND FAILED (expected tests-first failure) |
| Combined final run: `pytest tests/standins tests/conformance -v` | 46 passed, 0 failed in 20.41s (18 stand-ins + 28 conformance) | TESTED AND PASSED |
| Comment & `src/` import audit (`Select-String` on `tools/standins/*.py`, `tests/standins/*.py`) | 0 matches for `#`, `ai_eval_platform`, or `src` | INSPECTED ONLY |
| Full repository test suite | Not run per instructions | NOT TESTED |
| Duplicate declaration (`EVALUATION_REFUSED_DUPLICATE_DECLARATION`) | Dedicated test added and passing | TESTED AND PASSED |
| Duplicate rule (`EVALUATION_REFUSED_DUPLICATE_RULE`) | Dedicated test added and passing | TESTED AND PASSED |
| Invalid arguments (non-mapping and `NaN`, no secret leak) | Dedicated test added and passing | TESTED AND PASSED |
| Deeply nested arguments (5000 levels) | Refused with `TOOL_CALL_INVALID_ARGUMENTS` and leaves exactly one record with its order number | TESTED AND PASSED |
| Non-string tool name (list containing secret) | Refused with `TOOL_CALL_REFUSED_UNDECLARED`, replaced with `UNDECLARED` + SHA-256 of name, leaves exactly one record with its order number | TESTED AND PASSED |
| Deeply nested rule argument (5000 levels) | Refuses evaluation at preflight with `EVALUATION_REFUSED_INVALID_RULE` | TESTED AND PASSED |
| Missing `READ` callable at preflight | Refuses whole evaluation before any tool runs with `EVALUATION_REFUSED_MISSING_READ_CALLABLE` and sorted tool names | TESTED AND PASSED |

## Behaviours and Status

| # | Behaviour | Status |
|---|---|---|
| 1 | Input: declarations (`ToolDeclaration`), real callables, stand-in definitions (`StandInDefinition` with `StandInRule` and `DeclaredFailure`) | TESTED AND PASSED |
| 2 | Missing or unknown effect is treated as `WRITE` | TESTED AND PASSED |
| 3 | `READ` tools invoke real callable; `WRITE` tools never do (spies fail if called) | TESTED AND PASSED |
| 4 | Preflight checks all declarations before any tool runs; missing `WRITE` stand-in refuses the whole evaluation with `EVALUATION_REFUSED_MISSING_STANDIN` and sorted tool names; undeclared tool call refused with `TOOL_CALL_REFUSED_UNDECLARED` | TESTED AND PASSED |
| 5 | Exact-argument rule matches, optional declared failures (`DeclaredToolFailureError`), default result (including `None` via `has_default_result`), and explicit refusal `STANDIN_NO_MATCH` when nothing matches | TESTED AND PASSED |
| 6 | Call records hold `order`, `tool_name`, SHA-256 of canonical JSON arguments, `outcome`, `effect`, `error_code`; raw arguments never stored and never printed in router/stand-in errors | TESTED AND PASSED |
| 7 | 8-thread concurrent calls get unique, gap-free order numbers `1..200`; deep copies on both compile and return prevent mutation from affecting future calls | TESTED AND PASSED |

## Mutation Test Results

Each mutation was applied one at a time, `pytest tests/standins -q --tb=no` was executed, and exact original file contents were restored immediately afterward (`RESTORED_EXACT=True`).

| Mutation | Behaviour | Exit Code | Result | Failing Tests |
|---|---|---:|---|---|
| `B1_canonical_json_unsorted_keys` | 1 / 6 (canonical JSON sorting) | 1 | TESTED AND FAILED (caught) | 3 failed, 8 passed (`test_read_tool_calls_real_callable_and_records_hash`, `test_write_tool_never_calls_real_callable_and_returns_declared_result`, `test_exact_argument_match_and_declared_failure`) |
| `B2_missing_or_unknown_effect_treated_as_read` | 2 (missing/unknown effect -> WRITE) | 1 | TESTED AND FAILED (caught) | 2 failed, 9 passed (`test_missing_effect_and_unknown_effect_are_treated_as_write`, `test_missing_standin_refuses_whole_evaluation_before_any_tool_runs`) |
| `B3_write_tool_calls_real_callable` | 3 (WRITE never calls real callable) | 1 | TESTED AND FAILED (caught) | 8 failed, 3 passed (all WRITE tests failed on spy assertion) |
| `B4a_preflight_skip_missing_standin_refusal` | 4 (preflight refusal on missing stand-in) | 1 | TESTED AND FAILED (caught) | 1 failed, 10 passed (`test_missing_standin_refuses_whole_evaluation_before_any_tool_runs`) |
| `B4b_undeclared_tool_calls_real_callable` | 4 (undeclared tool refused) | 1 | TESTED AND FAILED (caught) | 2 failed, 9 passed (`test_undeclared_tool_call_is_refused_and_never_calls_real_callable`, `test_secret_in_arguments_never_appears_in_records_or_errors`) |
| `B5_no_match_returns_invented_result` | 5 (no match refuses, never invents) | 1 | TESTED AND FAILED (caught) | 2 failed, 9 passed (`test_no_matching_rule_returns_explicit_refusal_never_invented_result`, `test_secret_in_arguments_never_appears_in_records_or_errors`) |
| `B6_leak_raw_arguments_in_refusal_error` | 6 (no raw arguments in errors) | 1 | TESTED AND FAILED (caught) | 2 failed, 9 passed (`test_undeclared_tool_call_is_refused_and_never_calls_real_callable`, `test_secret_in_arguments_never_appears_in_records_or_errors`) |
| `B7a_order_numbers_not_gap_free` | 7 (unique gap-free order numbers) | 1 | TESTED AND FAILED (caught) | 1 failed, 10 passed (`test_eight_threads_receive_unique_gap_free_order_numbers`) |
| `B7b_result_not_deep_copied` | 7 (result mutation isolation) | 1 | TESTED AND FAILED (caught) | 1 failed, 10 passed (`test_mutating_returned_result_does_not_affect_next_call`) |

## Choices Where the Contract Is Unclear

1. **Order number starting index**: Chose 1-based integers (`1, 2, ..., N`), allocated under `threading.Lock` before executing the tool so `READ` callables still run concurrently while order numbers remain unique and gap-free even on exceptions.
2. **Distinguishing declared `None` from "no default"**: Added an explicit `has_default_result: bool = False` flag on `StandInDefinition` so returning `None` intentionally is distinct from `STANDIN_NO_MATCH`.
3. **Rule precedence**: Exact-argument match rules in `StandInDefinition.rules` are checked before `default_failure` and `default_result`. Duplicate exact-argument rules inside one stand-in refuse evaluation at preflight (`EVALUATION_REFUSED_DUPLICATE_RULE`).
4. **Effect string normalization**: Treated `effect.strip().upper() == "READ"` as `READ`, and everything else (`None`, empty, `"WRITE"`, or any unknown value) as `WRITE`.
5. **Refusal codes**: Section 7 does not name specific refusal codes, so stable uppercase codes were defined: `EVALUATION_REFUSED_MISSING_STANDIN`, `EVALUATION_REFUSED_MISSING_READ_CALLABLE`, `EVALUATION_REFUSED_INVALID_DECLARATION`, `EVALUATION_REFUSED_DUPLICATE_DECLARATION`, `EVALUATION_REFUSED_STANDIN_NAME_MISMATCH`, `EVALUATION_REFUSED_INVALID_RULE`, `EVALUATION_REFUSED_DUPLICATE_RULE`, `TOOL_CALL_REFUSED_UNDECLARED`, `TOOL_CALL_INVALID_ARGUMENTS`, `READ_CALLABLE_MISSING`, and `STANDIN_NO_MATCH`.
6. **Missing callable for a `READ` tool**: Updated per Part B to refuse the whole evaluation at preflight (`EVALUATION_REFUSED_MISSING_READ_CALLABLE` with sorted tool names) before any tool can run.
7. **Undeclared and non-string tool names**: Replaced in both `RecordedCall` and `ToolCallRefusedError` with `tool_name="UNDECLARED"` and `tool_name_sha256` (SHA-256 of UTF-8 string name, canonical JSON for JSON-serializable non-strings, or fallback `repr`/type name).
8. **Duplicate tool declarations**: Refused at preflight (`EVALUATION_REFUSED_DUPLICATE_DECLARATION`) instead of allowing a later declaration to overwrite an earlier `WRITE` declaration.
9. **Exceptions raised by `READ` callables**: `RecordedCall` stores only `type(exc).__name__` in `error_code` and never stores `str(exc)` (which could contain raw arguments). The original exception is re-raised to the caller of the `READ` tool.
10. **Non-JSON-serializable, non-mapping, or too-deep arguments**: Refused with `TOOL_CALL_INVALID_ARGUMENTS` without printing `repr(arguments)`, recording `sha256("")` as the digest placeholder and preserving the allocated order number. Too-deep rule arguments fail preflight with `EVALUATION_REFUSED_INVALID_RULE`.
11. **Canonical JSON rules**: Used `json.dumps(dict(data), sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`, which normalizes key order and distinguishes booleans from integers (`true` vs `1`).
12. **Deep-copy on both compile and return**: Cloned declared results both when compiling `StandInDefinition` (protecting against caller mutation of inputs after construction) and on every return (protecting against caller mutation of returned values).
