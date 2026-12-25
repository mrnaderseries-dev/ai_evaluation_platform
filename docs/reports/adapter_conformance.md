# Adapter Conformance Checker Report

Contract checked: `docs/contracts/agent_event_contract_v1.md` (Status: draft 7, for owner approval).
Worktree: `C:\Users\user\aep-conformance`.
Interpreter: `C:\Users\user\AppData\Local\Programs\Python\Python312\python.exe`.

## Files Created

- `tools/conformance/__init__.py`
- `tools/conformance/__main__.py`
- `tools/conformance/models.py`
- `tools/conformance/checks.py`
- `tools/conformance/report.py`
- `tools/conformance/cli.py`
- `tests/conformance/test_conformance.py`
- `tests/conformance/fixtures/` (22 synthetic JSON/JSONL fixture files)
- `docs/reports/adapter_conformance.md`

No existing file was modified. No database, worker, or ingestion module is imported; the checker uses only the Python standard library plus `ai_eval_platform.schemas.events.common.EventType`. No new dependencies, no code comments, no model calls, no network calls, and no Git commands were used.

## CLI Usage

```powershell
C:\Users\user\AppData\Local\Programs\Python\Python312\python.exe -m tools.conformance --events FILE --profile FILE --out DIR
```

Outputs `DIR/report.json` and `DIR/report.md`.
Exit codes: `0` (`READY`), `1` (`USABLE_WITH_GAPS`), `2` (`NOT_USABLE`), `3` (unreadable or invalid input file/profile or output write error; no verdict written), `4` (unexpected internal error; no verdict written).

## Verification Summary

| Command | Result | Status |
|---|---|---|
| Initial run: `python -m pytest tests/conformance -v` (before implementation) | 24 failed (`No module named tools.conformance`) | TESTED AND FAILED (expected tests-first failure) |
| First post-implementation run: `python -m pytest tests/conformance -v` | 22 passed, 2 failed (`_assess_run_visibility` treated non-tool runs with `model_output` as `V0`) | TESTED AND FAILED |
| Initial complete run: `python -m pytest tests/conformance -v` | 24 passed, 0 failed in 34.23s | TESTED AND PASSED |
| Part A tests-first run: `pytest tests/conformance -k "deeply_nested or internal_crash or utf8_bom or unknown_envelope_field" -v` | 4 failed, 24 deselected in 5.65s (`RecursionError`, uncaught `RuntimeError`, BOM rejected with exit `3`, unknown key name leaked) | TESTED AND FAILED (expected tests-first failure) |
| Part A post-fix run: `pytest tests/conformance -k "deeply_nested or internal_crash or utf8_bom or unknown_envelope_field" -v` | 4 passed, 24 deselected in 3.78s | TESTED AND PASSED |
| Part A mutation checks (4 mutations, restored byte-for-byte with `RESTORED_EXACT=True`) | 4/4 failed (`rc=1`) | TESTED AND PASSED |
| Combined final run: `pytest tests/standins tests/conformance -v` | 46 passed, 0 failed in 20.41s (28 conformance + 18 stand-ins) | TESTED AND PASSED |
| `python -m tools.packaging.import_check` | 290 found, 290 imported, 0 failures, 13 excluded scratchpad modules (`RESULT: OK`) — not re-run after Part A edits | INSPECTED ONLY (stale after Part A; previously TESTED AND PASSED) |
| Full pytest suite | Intentionally not run per instructions | NOT TESTED |

## Checks Implemented and Verification Status

| # | Check | What is checked | Status |
|---|---|---|---|
| 1 | Envelope | Required existing + new (`producer_id`, `evidence_basis`) fields, optional fields, `extra="forbid"` unknown keys, `schema_version` regex, timezone-aware ISO-8601 `timestamp`, `evidence_basis` enum, `sequence_number` non-negative int (rejecting `bool`), namespaced custom types (`<agent>.<name>`), malformed JSON isolation so one bad line never hides others | TESTED AND PASSED |
| 2 | Identity | Exact duplicate `event_id` (UTC-normalized timestamp comparison) counted once; conflicting duplicate `event_id` with different content recorded as `EVENT_REFUSED` (`EVENT_ID_CONFLICT`) error | TESTED AND PASSED |
| 3 | Sequence per producer | Gaps against `last_sequence`, internal gaps when `last_sequence` is absent, collisions (same producer + same sequence number + different `event_id`) keeping both events and marking `CONTRADICTORY`, multi-producer reuse of the same sequence number allowed | TESTED AND PASSED |
| 4 | Lifecycle | Single `run_started`, single terminal event (`run_completed`/`run_failed`), closed `stop_reason` list, `AGENT_REFUSED`/`COMPLETED` restricted to `run_completed`, `tool_completed` without `tool_called`, duplicate tool completion, impossible same-producer sequence ordering, `UNEXPLAINED_FAILURE` gap | TESTED AND PASSED |
| 4b | Extended lifecycle pairings | `retrieval_completed` without start, `recovery_completed` without attempt, `human_review_completed` without request, `parent_event_id` cycles, `max_events` limit | NOT TESTED (implemented, no dedicated fixture) |
| 5 | Completeness per run | `COMPLETE`, `INCOMPLETE`, `CONTRADICTORY`, `UNKNOWN` with strict precedence `CONTRADICTORY > INCOMPLETE > UNKNOWN > COMPLETE` and section 4 release limits (`ANY`, `REVIEW`, `NOT_ALLOWED`, `counts_as_passed`) | TESTED AND PASSED |
| 6 | Payload fields & model | Section 5 mandatory fields on `tool_completed` (`success`, `error_code`, `latency_ms`), `context_assembled` (`resource_count`, `token_count`), `model_output` (`model_id`/`model_name`, `model_version`, `provider`, tokens), `answering_model_named`, section 4.1 `run_started` fields | TESTED AND PASSED |
| 6b | Extended payload checks | `plan_created`, `plan_changed`, `memory_read`, `memory_written` field validation; `max_payload_bytes` limit; section 9 `reported_totals` mismatch | NOT TESTED (`plan_created` and `memory_read` valid cases exercised in `v3_clean.jsonl`; defect cases not individually tested) |
| 7 | Visibility | Observed level derived from evidence (`NONE`, `V0`, `V1`, `V2`, `V3`), compared with declared profile level, effective level set to `min(declared, observed)`, mismatch and direction reported | TESTED AND PASSED |
| 7b | Under-declared visibility | `declared < observed` case | NOT TESTED (implemented, no dedicated fixture) |
| 8 | Signals (section 10) | Eligibility assessment only (no signal detection implemented) for `loop`, `continued_after_bad_result`, `premature_answer`, `used_weak_source`, `redundant_tools`, `hesitation` returning `CAN_RUN`, `NOT_OBSERVABLE`, `NO_DATA`, or `NOT_APPLICABLE` with reason | TESTED AND PASSED |
| 9 | Tools | Used vs declared tools, undeclared tools treated as `WRITE`, declared tools missing or invalid `effect` treated as `WRITE`, `write_tools_used` list for stand-in planning | TESTED AND PASSED |
| 10 | Coverage gaps & privacy | Closed set of 8 section 8 gap kinds with counts, aggregated entries without line numbers or timestamps from wall clock, no raw payload content, prompts, arguments, results, or invalid raw field values copied into `report.json` or `report.md` | TESTED AND PASSED |
| - | Determinism & shuffling | Shuffled lines in `v3_clean.jsonl` produce byte-for-byte identical `report.json` and `report.md` | TESTED AND PASSED |
| - | Empty input | Empty JSONL file returns `NOT_USABLE` (exit `2`), never `READY` | TESTED AND PASSED |
| - | Unreadable inputs | Missing events file, invalid JSON profile, and non-object JSON profile return exit `3` with no report written | TESTED AND PASSED |
| - | Comment & import audit | PowerShell `Select-String` verified no `#` code comments (only Markdown headings inside `report.py` string literals) and no database, worker, or ingestion imports in `tools/conformance/*.py` or `tests/conformance/*.py` | INSPECTED ONLY |
| A1 | Deeply nested JSON (5000 levels) | Reported as `EVENT_REFUSED` / `INVALID_JSON` (count 1) without crashing; valid lines still processed (`exit 2`, `NOT_USABLE`) | TESTED AND PASSED |
| A2 | Internal crash exit code | Unexpected `Exception` inside `evaluate_conformance` exits with code `4` (distinct from `0`, `1`, `2`, `3`) and writes no `report.json` | TESTED AND PASSED |
| A3 | UTF-8 BOM support | `read_events_lines` and `load_profile` decode using `utf-8-sig`; BOM input gives byte-for-byte identical `report.json` and `report.md` | TESTED AND PASSED |
| A4 | Unknown envelope field name privacy | Unknown top-level field names are never copied into reports; emits `ENVELOPE_UNKNOWN_FIELD` with exact count and `envelope.unknown_field_lines` (`line_number`, `unknown_field_count`) | TESTED AND PASSED |

## Part A Mutation Test Results

Each Part A check was disabled one at a time, its dedicated test was executed with `pytest tests/conformance -k <test> -q --tb=no`, and exact original file contents were restored immediately afterward (`RESTORED_EXACT=True`).

| Mutation | Check Disabled | Exit Code | Result | Failing Test |
|---|---|---:|---|---|
| `A1_disable_deep_json_recursion_catch` | Catch `RecursionError` on `json.loads` | 1 | TESTED AND FAILED (caught) | `test_deeply_nested_json_reported_as_invalid_line_without_crash` (1 failed, 27 deselected in 0.82s) |
| `A2_disable_internal_crash_exit_code_4` | Return `4` on internal crash (mutated to `3`) | 1 | TESTED AND FAILED (caught) | `test_internal_crash_returns_distinct_exit_code` (1 failed, 27 deselected in 0.16s) |
| `A3_disable_utf8_bom_events_and_profile` | Decode with `utf-8-sig` (mutated to `utf-8`) | 1 | TESTED AND FAILED (caught) | `test_utf8_bom_gives_same_verdict_as_without_bom` (1 failed, 27 deselected in 1.48s) |
| `A4_leak_unknown_field_name_in_gap_code` | Omit unknown key name from gap code | 1 | TESTED AND FAILED (caught) | `test_unknown_envelope_field_reports_line_and_count_without_name` (1 failed, 27 deselected in 0.99s) |

## Contract Ambiguities and Choices Made

1. **`tool_completed.error_code` vs existing schema (`execution_events.py`)**
   - Ambiguity: Contract draft 7 section 5 requires `error_code` on `tool_completed`, while `src/ai_eval_platform/schemas/events/execution_events.py` defines `error_message: str | None` and has no `error_code` field.
   - Choice: Enforced `error_code` key presence per contract draft 7 section 5 (`None` allowed when `success` is `true`, non-empty string otherwise).

2. **`model_output` model field name**
   - Ambiguity: Contract draft 7 section 5 asks for "model name, model version, provider and tokens", while `ModelOutputPayload` in `execution_events.py` uses `model_id` and split `input_tokens`/`output_tokens`/`total_tokens`.
   - Choice: Accepted either `model_id` or `model_name` (non-empty and not `"UNKNOWN"`), and accepted either non-negative `total_tokens` or both non-negative `input_tokens` and `output_tokens`.

3. **Zero-based vs one-based `sequence_number` when checking gaps against `last_sequence`**
   - Ambiguity: `AIEvent.sequence_number` allows `>= 0`, but draft 7 does not state whether adapters must start at `0` or `1`.
   - Choice: If `0` is observed for a producer (or the producer has no observed events and `last_sequence` is declared), expected sequence starts at `0`; otherwise if observed sequences start at `>= 1`, expected sequence starts at `1`.

4. **Internal sequence gaps without `last_sequence`**
   - Ambiguity: Section 4 defines `UNKNOWN` as "The agent did not report `last_sequence`" and `INCOMPLETE` as "A number is missing", with `INCOMPLETE` taking precedence.
   - Choice: If `last_sequence` is absent and an internal gap is provably present between observed sequence numbers, the run is marked `INCOMPLETE`; otherwise missing `last_sequence` marks completeness `UNKNOWN`.

5. **Duplicate `event_id` timestamp equivalence**
   - Ambiguity: Two redeliveries may format the same instant differently (e.g. `Z` vs `+00:00`).
   - Choice: Parsed timestamps are normalized to UTC ISO-8601 before canonical equality comparison. On conflict (same `event_id`, different content), `EVENT_ID_CONFLICT` is recorded and the lexicographically smallest canonical representation is kept deterministically so shuffling never changes the report.

6. **Custom event types: registered vs unregistered namespaced vs unnamespaced**
   - Ambiguity: Section 5 says agent-specific types use `<agent>.<name>` and unknown types are stored as `UNREGISTERED` without stopping the run, while check 1 enforces namespaced custom types.
   - Choice: A properly namespaced unknown type (`<agent>.<name>` not in profile `registered_event_types`) is accepted as a valid envelope, emits `EVENT_UNREGISTERED`, and does not trigger an error or prevent `READY`. An unnamespaced non-core type fails check 1 (`EVENT_REFUSED` with `ENVELOPE_UNNAMESPACED_EVENT_TYPE`) and also records `EVENT_UNREGISTERED:unnamespaced`.

7. **`run_started` / `run_completed` / `run_failed` producer identity**
   - Ambiguity: Section 4 says `worker` writes lifecycle events, while this tool checks JSONL exported from a single adapter.
   - Choice: Required a non-empty `producer_id` on lifecycle events without rejecting non-`worker` producer IDs.

8. **Visibility level criteria for `V1`/`V2`/`V3`**
   - Ambiguity: Section 6 describes visibility levels qualitatively (e.g., "`V3`: `V2` plus real times, parents, and plan or memory operations").
   - Choice:
     - `V0`: final answer or completed run only (no named tools and no `model_output`).
     - `V1`: `V0` plus named tool calls or `model_output` step events.
     - `V2`: `V1` plus ordering (`sequence_number` or `parent_event_id`) on step events and required tool/model input/result/error fields.
     - `V3`: `V2` plus no `time_basis == "UNKNOWN"`, at least two distinct timestamps when multiple step events exist, valid `parent_event_id` links on step events, and plan/memory events whenever declared capability is `YES` (or at least one plan/memory event unless both capabilities are `NO`).

9. **Missing gap kinds in section 8 for undeclared tools and totals mismatch**
   - Ambiguity: Section 7 says undeclared tools are treated as `WRITE` and section 9 says reported totals mismatches are recorded as a gap, but section 8's closed list of 8 gap kinds has no dedicated `TOOL_UNDECLARED` or `TOTALS_MISMATCH` kind.
   - Choice: Kept `gaps.counts_by_kind` strictly limited to the 8 section 8 kinds, surfaced undeclared tools in `report["tools"]` and totals mismatches in `run["derived_measures"]["totals_mismatches"]`, and forced `USABLE_WITH_GAPS` in verdict rules when either occurs.

10. **Verdict mapping between `NOT_USABLE` and `USABLE_WITH_GAPS`**
    - Ambiguity: The prompt specifies `READY (V2 or higher, model named, no errors)`, `USABLE_WITH_GAPS`, or `NOT_USABLE`, leaving the exact boundary between `USABLE_WITH_GAPS` and `NOT_USABLE` for partial defects to implementation.
    - Choice: `NOT_USABLE` (exit `2`) for empty/no valid runs, effective visibility `NONE`/`V0`, any `RUN_CONTRADICTORY`, `EVENT_ID_CONFLICT`, `EVENT_REFUSED`, or `EVALUATION_REFUSED`. `USABLE_WITH_GAPS` (exit `1`) for `V1`, missing answering model, `RUN_INCOMPLETE`, `UNKNOWN` completeness, missing section 5 or 4.1 fields, visibility mismatch, undeclared or missing-effect tools, `UNEXPLAINED_FAILURE`, `NOT_OBSERVABLE` signals, missing `stop_reason`, or totals mismatch. `READY` (exit `0`) when none of those apply.

11. **Profile JSON schema details**
    - Ambiguity: Section 7 specifies profile fields conceptually without fixed JSON key names.
    - Choice: Accepted `registered_event_types` (or `registered_namespaced_event_types`), `max_age_seconds` (or `max_age` / `max_data_age_seconds`), `max_payload_bytes` (or `max_payload_size`), and `required_tools` entries as either strings or `{"name": ...}` objects. Unparseable profile files, non-object JSON, or missing/invalid `visibility_level` exit with code `3`.

12. **Shuffle-invariant report vs line numbers**
    - Ambiguity: Including input line numbers in reports breaks identical output under shuffled JSONL delivery.
    - Choice: Omitted line numbers and wall-clock timestamps from `report.json` and `report.md`, and canonically sorted all lists, keys, gaps, runs, and reasons.

13. **`answering_model_named` when no `model_output` events exist**
    - Ambiguity: Section 5 requires `model_output` to name the model that actually answered.
    - Choice: `answering_model_named` is `true` only if at least one `model_output` event exists in the run and every `model_output` event provides a known non-empty model name.

## Verdict Check on Synthetic Clean V3 and V0 Fixtures

- `v3_clean.jsonl` + `v3_profile.json`: `READY` (exit `0`), all 6 signals `CAN_RUN`, `COMPLETE`, `V3`, zero gaps, zero secret strings leaked.
- `v0_answer_only.jsonl` + `v0_profile.json`: `NOT_USABLE` (exit `2`), `V0`, `answering_model_named: false`, signals `NOT_OBSERVABLE`.
