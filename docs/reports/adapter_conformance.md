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
- `tests/conformance/conftest.py` (follow-up: loads the current worktree package)
- `tests/conformance/test_checks_in_process.py` (follow-up: 142 in-process tests)
- `tests/conformance/test_platform_agreement.py` (follow-up: platform completeness agreement including a >1,000-event run; every `READY` fixture line must be validator-valid except documented known differences)
- `tests/conformance/test_plan_executor_conformance.py` (phase 3B and follow-up: real SQLite executor export through `EventValidator`, checker and platform completeness across completed, refused, wrong-answer and failed outcomes)
- `tests/conformance/fixtures/` (31 synthetic fixture files: profiles and JSONL fixtures; phase 3B canonicalized `v3_clean.jsonl`, `defect_duplicate_equal.jsonl`, and `defect_unknown_event_type.jsonl`, and updated `v3_profile.json`)
- `docs/reports/adapter_conformance.md`

The initial implementation modified no existing file; the follow-up and phase 3B changes are confined to `tools/conformance/`, `tests/conformance/`, and this report. The checker uses the platform event validator, event schemas, dependency analysis and limit helpers, without starting a worker or opening a network connection. The executor conformance test uses the platform package, SQLite, the executor, and the checker; no worker runtime is imported. No new dependencies, no code comments, no model calls, no network calls, and no Git commands were used.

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
| Follow-up conformance suite, run 1: `pytest tests/conformance -q --tb=short -rs` | 156 passed, 0 failed in 24.22s (30 original + 124 in-process + 2 platform agreement) | TESTED AND PASSED |
| Follow-up conformance suite, run 2: `pytest tests/conformance -q --tb=short -rs` | 156 passed, 0 failed in 24.18s | TESTED AND PASSED |
| Follow-up stand-ins suite, run 1: `pytest tests/standins -q --tb=short -rs` | 18 passed, 0 failed in 0.11s | TESTED AND PASSED |
| Follow-up stand-ins suite, run 2: `pytest tests/standins -q --tb=short -rs` | 18 passed, 0 failed in 0.10s | TESTED AND PASSED |
| Follow-up combined suite, run 1: `pytest tests/standins tests/conformance -q --tb=short -rs` | 174 passed, 0 failed in 23.97s (18 stand-ins + 156 conformance) | TESTED AND PASSED |
| Follow-up combined suite, run 2: `pytest tests/standins tests/conformance -q --tb=short -rs` | 174 passed, 0 failed in 23.61s | TESTED AND PASSED |
| Phase 3B final combined suite, run 1: `pytest tests/standins tests/conformance -q --tb=short -rs` | 178 passed, 0 failed in 18.78s (18 stand-ins + 160 conformance: 30 CLI + 126 in-process + 3 platform agreement + 1 executor E2E) | TESTED AND PASSED |
| Phase 3B final combined suite, run 2 (after the final code/test edits): `pytest tests/standins tests/conformance -q --tb=short -rs` | 178 passed, 0 failed in 21.97s (18 stand-ins + 160 conformance) | TESTED AND PASSED |
| Phase 3B targeted mutation rerun (6 changed/added conditions; copied worktree, in-memory-equivalent full conformance tests, exact byte restore) | 6/6 caught (`exit 1`), 0 equivalent survivors, 0 timeouts; restored `checks.py` SHA-256 `40c73b61ba21d60c5e01be166082a6e6c101cc0e895ebbb5a562f377706b5faa`, `RESTORED_EXACT=True` | TESTED AND PASSED |
| Follow-up mutation rerun with updated suite (`mutate_run.py`, 4 workers, 191 conditions) | Initial rerun 189 caught, 2 survivors (`042`, `132`), 0 timeouts; added `test_132_repeated_identical_tool_calls_are_counted`; targeted retest of `132` failed as expected (`exit 1`); final 190 caught, 1 explained equivalent survivor (`042`), 0 timeouts | TESTED AND PASSED |
| Platform agreement across all `EventValidator`-accepted fixtures | 8 new fixtures plus the accepted empty fixture; all four completeness values covered; exactly one known disagreement (`defect_lifecycle_missing_end.jsonl` / `run-noend`) | TESTED AND PASSED |
| Follow-up Part B/C targeted new in-process tests | 15 passed, 126 deselected in 3.50s | TESTED AND PASSED |
| Follow-up Part B/C derived-from limit/invalid test | 1 passed in 1.26s | TESTED AND PASSED |
| Follow-up Part B/C platform agreement suite | 6 passed in 7.60s | TESTED AND PASSED |
| Follow-up Part B/C executor conformance suite | 4 passed in 18.84s | TESTED AND PASSED |
| Follow-up Part B/C final combined suite (after final code/test edits): `python -m pytest tests/conformance tests/standins -q --tb=short -rs` | 202 passed, 0 failed in 75.35s (18 stand-ins + 184 conformance: 32 CLI + 142 in-process + 6 platform agreement + 4 executor E2E) | TESTED AND PASSED |
| Follow-up Part B/C collection | 184 conformance tests collected in 3.42s | TESTED AND PASSED |
| Follow-up Part B/C mutation proof (8 rules; baseline probes all rc `0`; each scratch mutation caught by its selected test at rc `1`) | 8/8 `MUTANT_KILLED`, 0 survivors, 0 timeouts; repository untouched; current `checks.py` SHA-256 `cdce732982d5e32356a91b7ecb7913c86d62f5a0e386ec21e8b2addcdeb9c5cc` | TESTED AND PASSED |
| `python -m tools.packaging.import_check` | `314 modules found, 314 imported, 0 failures, 13 scratchpad modules excluded (RESULT: OK)` | TESTED AND PASSED |
| Latest conformance suite after review fixes: `pytest tests/conformance -q --tb=short -rs` | `192 passed` in 62.45s (32 CLI + 142 in-process + 8 platform agreement + 10 executor) | TESTED AND PASSED |
| Latest stand-ins suite after review fixes: `pytest tests/standins -q --tb=short -rs` | `18 passed` in 0.18s | TESTED AND PASSED |
| Latest review mutation proof (10 scratch mutations; baseline probes all `rc=0`) | 10/10 caught (`rc=1`), 0 survivors, 0 timeouts | TESTED AND PASSED |
| Full pytest suite | Intentionally not run per instructions | NOT TESTED |

## Checks Implemented and Verification Status

| # | Check | What is checked | Status |
|---|---|---|---|
| 1 | Envelope | Required existing + new (`producer_id`, `evidence_basis`) fields, optional fields, `extra="forbid"` unknown keys, `schema_version` regex, timezone-aware ISO-8601 `timestamp`, `evidence_basis` enum, `sequence_number` non-negative int (rejecting `bool`), namespaced custom types (`<agent>.<name>`), malformed JSON isolation so one bad line never hides others | TESTED AND PASSED |
| 2 | Identity | Exact duplicate `event_id` (UTC-normalized timestamp comparison) counted once; conflicting duplicate `event_id` with different content recorded as `EVENT_REFUSED` (`EVENT_ID_CONFLICT`) error | TESTED AND PASSED |
| 3 | Sequence per producer | Gaps against `last_sequence`, internal gaps when `last_sequence` is absent, collisions (same producer + same sequence number + different `event_id`) keeping both events and marking `CONTRADICTORY`, multi-producer reuse of the same sequence number allowed | TESTED AND PASSED |
| 4 | Lifecycle | Single `run_started`, single terminal event (`run_completed`/`run_failed`), closed `stop_reason` list, `AGENT_REFUSED`/`COMPLETED` restricted to `run_completed`, `tool_completed` without `tool_called`, duplicate tool completion, impossible same-producer sequence ordering, `UNEXPLAINED_FAILURE` gap | TESTED AND PASSED |
| 4b | Extended lifecycle pairings | `retrieval_completed` without start, `recovery_completed` without attempt, `human_review_completed` without request, `parent_event_id` cycles, `max_events` limit | TESTED AND PASSED (follow-up in-process survivor tests) |
| 5 | Completeness per run | `COMPLETE`, `INCOMPLETE`, `CONTRADICTORY`, `UNKNOWN` with strict precedence `CONTRADICTORY > INCOMPLETE > UNKNOWN > COMPLETE` and section 4 release limits (`ANY`, `REVIEW`, `NOT_ALLOWED`, `counts_as_passed`) | TESTED AND PASSED |
| 6 | Payload fields & model | Section 5 mandatory fields on `tool_completed` (`success`, `error_code`, `latency_ms`), `context_assembled` (`resource_count`, `token_count`), `model_output` (`model_id`/`model_name`, `model_version`, `provider`, tokens), `answering_model_named`, section 4.1 `run_started` fields | TESTED AND PASSED |
| 6b | Extended payload checks | `plan_created`, `plan_changed`, `memory_read`, `memory_written` field validation; `max_payload_bytes` limit; section 9 `reported_totals` mismatch | TESTED AND PASSED (follow-up in-process survivor tests; phase 3B moved `plan_created`/`memory_read` coverage to synthetic in-process events because platform `v3_clean.jsonl` uses retrieval events) |
| 7 | Visibility | Observed level derived from evidence (`NONE`, `V0`, `V1`, `V2`, `V3`), compared with declared profile level, effective level set to `min(declared, observed)`, mismatch and direction reported | TESTED AND PASSED |
| 7b | Under-declared visibility | `declared < observed` case | TESTED AND PASSED (follow-up in-process survivor tests) |
| 8 | Signals (section 10) | Eligibility assessment only (no signal detection implemented) for `loop`, `continued_after_bad_result`, `premature_answer`, `used_weak_source`, `redundant_tools`, `hesitation` returning `CAN_RUN`, `NOT_OBSERVABLE`, `NO_DATA`, or `NOT_APPLICABLE` with reason | TESTED AND PASSED |
| 9 | Tools | Used vs declared tools, undeclared tools treated as `WRITE`, declared tools missing or invalid `effect` treated as `WRITE`, `write_tools_used` list for stand-in planning | TESTED AND PASSED |
| 10 | Coverage gaps & privacy | Closed set of 8 section 8 gap kinds with counts, aggregated entries without line numbers or timestamps from wall clock, no raw payload content, prompts, arguments, results, or invalid raw field values copied into `report.json` or `report.md` | TESTED AND PASSED |
| - | Determinism & shuffling | Shuffled lines in `v3_clean.jsonl` produce byte-for-byte identical `report.json` and `report.md` | TESTED AND PASSED |
| - | Empty input | Empty JSONL file returns `NOT_USABLE` (exit `2`), never `READY` | TESTED AND PASSED |
| - | Unreadable inputs | Missing events file, invalid JSON profile, and non-object JSON profile return exit `3` with no report written | TESTED AND PASSED |
| - | Comment & import audit | PowerShell `Select-String` verified no `#` code comments in `tools/conformance/*.py` or `tests/conformance/*.py` (only Markdown headings inside `report.py` string literals). The checker imports only the standard library plus `EventType`; `test_platform_agreement.py` imports `EventValidator`, `compute_completeness` and `event_from_envelope` solely for the platform-agreement comparison; no worker imports | INSPECTED ONLY |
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

## Follow-up Part 1: Survivor Coverage and Mutation Verification

`tests/conformance/test_checks_in_process.py` adds 124 in-process tests. A mutation rerun over all 191 conditions of `tools/conformance/checks.py` initially produced 189 caught, 0 timeouts, and 2 survivors (`042`, `132`). Index `132` (`count > 1`, line 928) was not equivalent: it controls whether repeated identical tool calls contribute to `repeated_identical_calls`. `test_132_repeated_identical_tool_calls_are_counted` was added, and a targeted mutation of that condition on a copy outside the repository failed it (`1 failed, 123 deselected in 0.54s`, exit `1`); the copy was restored byte-exact. Final mutation result: 190 caught, 1 survived and explained as equivalent, 0 unexplained survivors, 0 timeouts.

| Index | Line | Condition | Outcome |
|---:|---:|---|---|
| 42 | 393 | `0 in seq_to_events` | survived - explained (equivalent: when sequence `0` is present, starting the completeness range at `0` or `1` produces the same missing set because `0` cannot be missing) |

All mutations ran on copies outside the repository with `pytest tests/conformance -x -q --tb=no -p no:cacheprovider`, a 120-second per-mutation timeout, and immediate append-and-flush result files. Restored `tools/conformance/checks.py` SHA-256: `cf46d27e3c1d8f63f94215f9457f2f31a307323f9f38c27ee04118872bacc82a`.

### Full Mutation Table

| Index | Line | Condition | Outcome |
|---:|---:|---|---|
| 1 | 34 | `event_type in CORE_EVENT_TYPES` | caught |
| 2 | 36 | `NAMESPACED_EVENT_TYPE_RE.match(event_type)` | caught |
| 3 | 37 | `event_type in profile.registered_event_types` | caught |
| 4 | 56 | `not line.strip()` | caught |
| 5 | 67 | `not isinstance(raw, dict)` | caught |
| 6 | 76 | `parsed_ts is not None` | caught |
| 7 | 78 | `key not in ALLOWED_ENVELOPE_FIELDS` | caught |
| 8 | 80 | `unknown_field_count > 0` | caught |
| 9 | 89 | `field_name not in raw or raw[field_name] is None` | caught |
| 10 | 100 | `str_field in raw and raw[str_field] is not None and not is_non_empty_str(raw[str_field])` | caught |
| 11 | 104 | `schema_version is not None and ( not isinstance(schema_version, str) or not SCHEMA_VERSION_RE.match(schema_version) )` | caught |
| 12 | 109 | `"timestamp" in raw and raw["timestamp"] is not None and ts_error is not None` | caught |
| 13 | 113 | `evidence_basis is not None and ( not isinstance(evidence_basis, str) or evidence_basis not in EVIDENCE_BASIS_VALUES )` | caught |
| 14 | 119 | `"payload" in raw and raw["payload"] is not None and not isinstance(payload, dict)` | caught |
| 15 | 123 | `seq is not None and not is_non_negative_int(seq)` | caught |
| 16 | 135 | `opt_val is not None and not is_non_empty_str(opt_val)` | caught |
| 17 | 140 | `is_non_empty_str(event_type_val)` | caught |
| 18 | 142 | `event_type_class == "UNNAMESPACED"` | caught |
| 19 | 147 | `line_errors or unknown_field_count > 0` | caught |
| 20 | 149 | `unknown_field_count > 0` | caught |
| 21 | 168 | `event_type_class == "UNREGISTERED"` | caught |
| 22 | 190 | `isinstance(raw.get("parent_event_id"), str)` | caught |
| 23 | 193 | `isinstance(raw.get("correlation_id"), str)` | caught |
| 24 | 196 | `isinstance(raw.get("causation_id"), str)` | caught |
| 25 | 198 | `isinstance(raw.get("step_id"), str)` | caught |
| 26 | 199 | `isinstance(raw.get("trace_id"), str)` | caught |
| 27 | 201 | `isinstance(raw.get("session_id"), str)` | caught |
| 28 | 266 | `len(unique_digests) == 1` | caught |
| 29 | 267 | `len(group) > 1` | caught |
| 30 | 303 | `raw_last is None` | caught |
| 31 | 305 | `not isinstance(raw_last, dict)` | caught |
| 32 | 316 | `not is_non_negative_int(seq_val)` | caught |
| 33 | 326 | `producer_id in declared_last_by_producer and declared_last_by_producer[producer_id] != seq_val` | caught |
| 34 | 350 | `event.sequence_number is None` | caught |
| 35 | 354 | `unseq_count > 0` | caught |
| 36 | 361 | `len(event_ids) > 1` | caught |
| 37 | 376 | `prod_collisions` | caught |
| 38 | 380 | `producer_id in declared_last_by_producer` | caught |
| 39 | 382 | `seq > last_seq` | caught |
| 40 | 383 | `exceeding` | caught |
| 41 | 391 | `not observed_seqs` | caught |
| 42 | 393 | `0 in seq_to_events` | survived - explained (equivalent) |
| 43 | 398 | `seq not in seq_to_events` | caught |
| 44 | 400 | `missing` | caught |
| 45 | 406 | `len(observed_seqs) >= 2` | caught |
| 46 | 410 | `seq not in seq_to_events` | caught |
| 47 | 412 | `internal_missing` | caught |
| 48 | 446 | `current in visited` | caught |
| 49 | 458 | `ev.event_type == "run_started"` | caught |
| 50 | 459 | `ev.event_type == "run_completed"` | caught |
| 51 | 460 | `ev.event_type == "run_failed"` | caught |
| 52 | 469 | `len(start_events) == 0` | caught |
| 53 | 473 | `len(start_events) > 1` | caught |
| 54 | 479 | `len(end_events) == 0` | caught |
| 55 | 483 | `len(end_events) > 1` | caught |
| 56 | 492 | `not is_non_empty_str(raw_stop)` | caught |
| 57 | 495 | `raw_stop not in STOP_REASONS` | caught |
| 58 | 501 | `end_ev.event_type == "run_completed" and stop_reason not in RUN_COMPLETED_STOP_REASONS` | caught |
| 59 | 510 | `end_ev.event_type == "run_failed" and stop_reason not in RUN_FAILED_STOP_REASONS` | caught |
| 60 | 520 | `len(start_events) == 1 and start_events[0].sequence_number is not None` | caught |
| 61 | 524 | `ev.producer_id == start_ev.producer_id and ev.sequence_number is not None and ev.sequence_number < start_ev.sequence_number` | caught |
| 62 | 537 | `len(end_events) == 1 and end_events[0].sequence_number is not None` | caught |
| 63 | 541 | `ev.producer_id == end_ev.producer_id and ev.sequence_number is not None and ev.sequence_number > end_ev.sequence_number` | caught |
| 64 | 561 | `ev.event_type == "tool_called" and is_non_empty_str(ev.payload.get("call_id"))` | caught |
| 65 | 563 | `ev.event_type == "tool_completed"` | caught |
| 66 | 565 | `is_non_empty_str(call_id)` | caught |
| 67 | 576 | `ev.event_type == "retrieval_started" and is_non_empty_str( ev.payload.get("retrieval_id") )` | caught |
| 68 | 580 | `ev.event_type == "recovery_attempted" and is_non_empty_str( ev.payload.get("recovery_id") )` | caught |
| 69 | 584 | `ev.event_type == "human_review_requested" and is_non_empty_str( ev.payload.get("review_id") )` | caught |
| 70 | 591 | `len(completions) > 1` | caught |
| 71 | 602 | `not calls` | caught |
| 72 | 616 | `comp.producer_id == call.producer_id and comp.sequence_number is not None and call.sequence_number is not None and comp.sequence_number < call.sequence_number` | caught |
| 73 | 631 | `ev.event_type == "retrieval_completed"` | caught |
| 74 | 633 | `not is_non_empty_str(rid) or rid not in retrieval_started_ids` | caught |
| 75 | 642 | `ev.event_type == "recovery_completed"` | caught |
| 76 | 644 | `not is_non_empty_str(rid) or rid not in recovery_attempted_ids` | caught |
| 77 | 653 | `ev.event_type == "human_review_completed"` | caught |
| 78 | 655 | `not is_non_empty_str(rid) or rid not in review_requested_ids` | caught |
| 79 | 665 | `_detect_parent_cycle(run_events)` | caught |
| 80 | 671 | `is_strict_int(max_events) and max_events >= 0 and len(run_events) > max_events` | caught |
| 81 | 677 | `len(end_events) == 1 and end_events[0].event_type == "run_failed" and stop_reason != "AGENT_REFUSED"` | caught |
| 82 | 683 | `not has_error and not has_failed_tool` | caught |
| 83 | 714 | `ev.event_type == "model_output"` | caught |
| 84 | 719 | `max_payload_bytes is None` | caught |
| 85 | 725 | `is_strict_int(max_payload_bytes) and max_payload_bytes >= 0 and ev.payload_bytes > max_payload_bytes` | caught |
| 86 | 732 | `ev.event_type == "tool_completed"` | caught |
| 87 | 733 | `not isinstance(payload.get("success"), bool)` | caught |
| 88 | 737 | `"error_code" not in payload` | caught |
| 89 | 741 | `payload["error_code"] is not None and not is_non_empty_str(payload["error_code"])` | caught |
| 90 | 745 | `not is_non_negative_number(payload.get("latency_ms"))` | caught |
| 91 | 750 | `ev.event_type == "context_assembled"` | caught |
| 92 | 751 | `not is_non_negative_int(payload.get("resource_count"))` | caught |
| 93 | 755 | `not is_non_negative_int(payload.get("token_count"))` | caught |
| 94 | 760 | `ev.event_type == "model_output"` | caught |
| 95 | 762 | `not is_known_str(model_name)` | caught |
| 96 | 764 | `not is_known_str(model_name)` | caught |
| 97 | 769 | `not is_known_str(payload.get("model_version"))` | caught |
| 98 | 773 | `not is_known_str(payload.get("provider"))` | caught |
| 99 | 781 | `not has_total and not has_split` | caught |
| 100 | 786 | `ev.event_type == "plan_created"` | caught |
| 101 | 787 | `not is_non_empty_str(payload.get("plan_id"))` | caught |
| 102 | 791 | `not isinstance(payload.get("steps"), list)` | caught |
| 103 | 796 | `ev.event_type == "plan_changed"` | caught |
| 104 | 797 | `not is_non_empty_str(payload.get("plan_id"))` | caught |
| 105 | 812 | `not has_diff` | caught |
| 106 | 816 | `not is_known_str(payload.get("reason"))` | caught |
| 107 | 821 | `ev.event_type == "memory_read"` | caught |
| 108 | 822 | `"memory_key" in payload` | caught |
| 109 | 823 | `not is_non_empty_str(mem_key)` | caught |
| 110 | 831 | `not has_age` | caught |
| 111 | 835 | `not is_known_str(payload.get("source"))` | caught |
| 112 | 839 | `not isinstance(payload.get("found"), bool)` | caught |
| 113 | 844 | `ev.event_type == "memory_written"` | caught |
| 114 | 845 | `"memory_key" in payload` | caught |
| 115 | 846 | `not is_non_empty_str(mem_key)` | caught |
| 116 | 850 | `not is_known_str(payload.get("source"))` | caught |
| 117 | 854 | `not isinstance(payload.get("replaced"), bool)` | caught |
| 118 | 859 | `ev.event_type == "run_started"` | caught |
| 119 | 860 | `"input" not in payload or payload["input"] is None or ( isinstance(payload["input"], str) and not is_known_str(payload["input"]) )` | caught |
| 120 | 867 | `req_model is None` | caught |
| 121 | 869 | `req_model is None` | caught |
| 122 | 871 | `not is_known_str(req_model)` | caught |
| 123 | 876 | `prompt_ver is None` | caught |
| 124 | 878 | `not is_known_str(prompt_ver)` | caught |
| 125 | 882 | `not isinstance(payload.get("settings"), dict)` | caught |
| 126 | 886 | `not isinstance(payload.get("tool_versions"), dict)` | caught |
| 127 | 890 | `profile.capabilities.get("memory") == "YES"` | caught |
| 128 | 892 | `snap is None or (isinstance(snap, str) and not is_known_str(snap))` | caught |
| 129 | 910 | `ev.event_type == "tool_called"` | caught |
| 130 | 911 | `ev.event_type == "tool_completed"` | caught |
| 131 | 916 | `is_non_empty_str(ev.payload.get("tool_name"))` | caught |
| 132 | 928 | `count > 1` | caught (retested after adding `test_132_repeated_identical_tool_calls_are_counted`; exit `1`) |
| 133 | 929 | `ev.payload.get("success") is False` | caught |
| 134 | 930 | `ev.event_type == "model_output"` | caught |
| 135 | 933 | `is_non_negative_int(ev.payload.get("total_tokens"))` | caught |
| 136 | 938 | `is_non_negative_int(inp)` | caught |
| 137 | 940 | `is_non_negative_int(out)` | caught |
| 138 | 945 | `ev.event_type == "context_assembled" and is_non_negative_int(ev.payload.get("resource_count"))` | caught |
| 139 | 960 | `ev.event_type in {"run_completed", "run_failed"}` | caught |
| 140 | 962 | `isinstance(reported, dict)` | caught |
| 141 | 964 | `key in derived and reported[key] != derived[key]` | caught |
| 142 | 979 | `not has_answer` | caught |
| 143 | 982 | `ev.event_type == "tool_called"` | caught |
| 144 | 983 | `ev.event_type == "tool_completed"` | caught |
| 145 | 984 | `ev.event_type == "model_output"` | caught |
| 146 | 988 | `ev.event_type not in {"run_started", "run_completed", "run_failed"}` | caught |
| 147 | 997 | `not supports_v1` | caught |
| 148 | 1021 | `not (all_steps_ordered and tool_inputs_present and tool_results_present and model_details_present)` | caught |
| 149 | 1022 | `not all_steps_ordered` | caught |
| 150 | 1024 | `not tool_inputs_present` | caught |
| 151 | 1026 | `not tool_results_present` | caught |
| 152 | 1028 | `not model_details_present` | caught |
| 153 | 1052 | `not (real_times_ok and parents_ok and plan_or_memory_ok)` | caught |
| 154 | 1053 | `unknown_time_basis` | caught |
| 155 | 1055 | `len(step_events) >= 2 and len(distinct_step_times) < 2` | caught |
| 156 | 1057 | `not parents_ok` | caught |
| 157 | 1059 | `not plan_or_memory_ok` | caught |
| 158 | 1079 | `ev.event_type in {"run_completed", "run_failed"}` | caught |
| 159 | 1098 | `flags[status]` | caught |
| 160 | 1131 | `not runs` | caught |
| 161 | 1149 | `VISIBILITY_ORDER[declared] > VISIBILITY_ORDER[observed]` | caught |
| 162 | 1151 | `VISIBILITY_ORDER[declared] < VISIBILITY_ORDER[observed]` | caught |
| 163 | 1174 | `ev.event_type in {"tool_called", "tool_completed"}` | caught |
| 164 | 1176 | `not is_non_empty_str(name)` | caught |
| 165 | 1178 | `is_non_empty_str(name)` | caught |
| 166 | 1181 | `name not in profile.tools` | caught |
| 167 | 1183 | `tool.defaulted_to_write` | caught |
| 168 | 1186 | `tool.invalid_effect` | caught |
| 169 | 1190 | `name in profile.tools` | caught |
| 170 | 1196 | `effective_effects.get(name) == "WRITE"` | caught |
| 171 | 1199 | `name not in used_tools` | caught |
| 172 | 1249 | `tools_cap == "NO"` | caught |
| 173 | 1251 | `eff_order < VISIBILITY_ORDER["V2"]` | caught |
| 174 | 1253 | `not has_tool_called` | caught |
| 175 | 1258 | `tools_cap == "NO"` | caught |
| 176 | 1262 | `eff_order < VISIBILITY_ORDER["V2"]` | caught |
| 177 | 1266 | `not has_tool_completed` | caught |
| 178 | 1280 | `tools_cap == "NO" or not profile.required_tools` | caught |
| 179 | 1289 | `eff_order < VISIBILITY_ORDER["V1"]` | caught |
| 180 | 1291 | `not has_answer` | caught |
| 181 | 1298 | `tools_cap == "NO" and retrieval_cap == "NO"` | caught |
| 182 | 1307 | `eff_order < VISIBILITY_ORDER["V2"]` | caught |
| 183 | 1309 | `not has_trust_or_age_rule` | caught |
| 184 | 1318 | `not has_source_event` | caught |
| 185 | 1327 | `tools_cap == "NO"` | caught |
| 186 | 1329 | `eff_order < VISIBILITY_ORDER["V3"]` | caught |
| 187 | 1331 | `not has_purpose_group` | caught |
| 188 | 1335 | `not has_tool_completed` | caught |
| 189 | 1347 | `eff_order < VISIBILITY_ORDER["V2"]` | caught |
| 190 | 1349 | `not has_hesitation_event` | caught |
| 191 | 1356 | `status == "NOT_OBSERVABLE"` | caught |

## Follow-up Part 2: Platform Completeness Agreement

`tests/conformance/test_platform_agreement.py` validates every fixture line with `EventValidator`; fixtures rejected by the validator are skipped. For every accepted fixture it derives storage rows with `event_from_envelope`, groups by `run_id`, computes platform completeness with `compute_completeness`, and compares it with the checker completeness from `evaluate_conformance` under `v3_profile.json`.

The 8 new schema `1.1` fixtures cover all four platform completeness values and validator-accepted lifecycle variants:

| Fixture | Platform completeness | Checker completeness |
|---|---|---|
| `platform_complete.jsonl` | `COMPLETE` | `COMPLETE` |
| `platform_incomplete.jsonl` | `INCOMPLETE` | `INCOMPLETE` |
| `platform_unknown.jsonl` | `UNKNOWN` | `UNKNOWN` |
| `platform_contradictory_sequence.jsonl` | `CONTRADICTORY` | `CONTRADICTORY` |
| `platform_duplicate_end.jsonl` | `CONTRADICTORY` | `CONTRADICTORY` |
| `platform_failed.jsonl` | `COMPLETE` | `COMPLETE` |
| `platform_orphan_completion.jsonl` | `CONTRADICTORY` | `CONTRADICTORY` |
| `platform_duplicate_start.jsonl` | `CONTRADICTORY` | `CONTRADICTORY` |
| `defect_lifecycle_missing_end.jsonl` (`run-noend`) | `None` | `INCOMPLETE` (known disagreement) |

`defect_empty.jsonl` is also accepted by `EventValidator`; it has no run or completeness status in either implementation and produces no disagreement. The current known-disagreement set is exactly `defect_lifecycle_missing_end.jsonl` / `run-noend`: platform `None`, checker `INCOMPLETE`. The agreement test fails if a new disagreement appears or this documented missing-end disagreement disappears.

## Phase 3B: Platform Schema Alignment, Valid Fixtures and Executor E2E

### Checker and fixture alignment

The checker now validates payload names that the platform schemas actually define, and the fixtures contain only platform-validator-accepted events except for one explicitly documented event-type exception.

| Discrepancy found | Platform schema fact | Phase 3B resolution |
|---|---|---|
| `run_started` legacy aliases | `RunStartedPayload` requires canonical values for `input_data_class`, `evaluation_case_id`, `dataset_version_id`, `requested_model_name`, `requested_model_version`, `requested_model_provider`, `prompt_version`, `code_hash`, `run_settings` (object), `tool_versions` (object), and `input_sha256`; `input_text` is optional and `unknown_fields` is declared nullable. | Checker validates these canonical fields only; `input_sha256` must be a 64-character lowercase hexadecimal string (`SHA256_RE`), and missing/null fields are reported as `FIELD_MISSING:run_started.<field>` gaps using `RUN_STARTED_REQUIRED_FIELDS`, not as envelope errors or `EVENT_REFUSED`. |
| `run_started` legacy fallbacks | Platform has no `input`, `requested_model`, `model_version`, `provider`, `settings`, `prompt_hash`, or `memory_snapshot` compatibility fields on `RunStartedPayload`; those names do not satisfy the canonical requirements. | Removed all fallback lookups: `input` no longer substitutes for required `input_sha256`; `model_id`/`model_name` no longer substitute for `requested_model_name`; `prompt_hash` no longer substitutes for `prompt_version`; `settings` no longer substitutes for object `run_settings`; `memory_snapshot` is no longer conditional or required even when profile planning/memory capabilities are `YES`. |
| `run_started` declared unknown fields | `unknown_fields` may list a field that the payload cannot supply (for example, a platform schema version without that field). | A declared missing field with `unknown_fields` is a completeness gap (`FIELD_MISSING`, `error_count == 0`, verdict `USABLE_WITH_GAPS`), not an error or refusal (`test_200_declared_unknown_run_started_field_is_gap_not_error`). |
| `model_output` model name | `ModelOutputPayload` has `model_id`, not `model_name`; the contract prose says “model name”. | Checker requires known non-empty canonical `model_id` and emits `FIELD_MISSING:model_output.model_id`; legacy `model_name` does not substitute (`test_095_legacy_model_name_does_not_substitute_for_model_id`). |
| Visibility model identity | Visibility must be based on platform `model_id` evidence, not the legacy `model_name` alias. | `_assess_run_visibility` uses `model_id` only; `test_153_model_name_does_not_substitute_for_model_id_in_visibility` proves a `model_name`-only output does not raise observed visibility to `V3`. |
| Custom namespaced event types | The platform `EventType` enum is locked to core event types, while schema `1.1` accepts namespaced custom types through the unregistered event path; schema `1.0` refuses them. | Retained checker custom-event coverage: schema `1.1` namespaced unregistered types are accepted, recorded as `UNREGISTERED`, and produce an `EVENT_UNREGISTERED` gap without refusal; profile-registered namespaced types are `REGISTERED_CUSTOM` with no unregistered gap; schema `1.0` namespaced unregistered types are refused as `INVALID_ENVELOPE`. `KNOWN_UNSUPPORTED_READY_EVENT_TYPES` is empty and `defect_unknown_event_type.jsonl` validates. |
| `run_completed.reported_totals` | Platform `RunCompletedPayload` has `stop_reason`, `last_sequence`, optional `answering_models`, and `unknown_fields`; it has no `reported_totals`. | Kept as an intentional checker-only contract-section-9 mismatch check; platform fixtures omit `reported_totals`. This remains a documented platform/checker difference rather than a fixture defect. |
| `model_output` token shape | Platform uses `input_tokens`, `output_tokens`, and `total_tokens`; contract section 5 accepts split or total token counts. | Checker accepts either non-negative `total_tokens` or both non-negative split counts, matching the existing ambiguity note. |

Fixture changes:

- `v3_clean.jsonl` is schema `1.1` and uses platform-valid canonical `run_started`, retrieval start/completion, context, answer, model output, tool, and `run_completed` payloads; it contains no `plan_created` or `memory_read` events. It remains `READY` / `V3` under `v3_profile.json` and keeps the secret-exclusion assertions.
- `defect_duplicate_equal.jsonl` is schema `1.1` with canonical payloads while preserving the exact duplicate event identity needed for the duplicate test.
- `defect_unknown_event_type.jsonl` is schema `1.1` with canonical payloads while preserving the custom namespaced event line as the known platform unsupported-type disagreement.
- `v3_profile.json` declares planning and memory capabilities `NO`; synthetic in-process helpers inject `plan_created`/`memory_read` only for checker coverage.

### Platform agreement and executor E2E

- `test_platform_agreement.py` now has 6 tests, including `test_every_ready_fixture_line_is_platform_valid_except_known_event_types` and `test_more_than_1000_event_run_agrees_with_platform_completeness`: every line of every `READY` fixture must pass `EventValidator` (no unsupported event-type exception remains).
- `test_plan_executor_conformance.py` executes `EvaluationPlanExecutor` against an in-memory SQLite store with a scripted invoker reporting `tool_calls` and `model_calls`. Its four tests cover completed passing runs, `AGENT_REFUSED` runs, wrong answers, and a `STEP_LIMIT` failure: persisted `Event` rows are exported to JSONL, validated by `EventValidator`, checked by the conformance checker, and every real-executor run's completeness status is compared with platform `compute_completeness`.

### Phase 3B verification

- Historical combined verification: `178 passed` (18 stand-ins + 160 conformance; 160 conformance = 30 CLI + 126 in-process + 3 platform agreement + 1 executor E2E), status labels `TESTED AND PASSED` for that revision.
- Historical targeted mutation verification: six mutations covering the changed/added conditions were caught at `exit 1`; the copied `checks.py` was restored byte-for-byte. Current verification after Part B/C edits is 202 passed (18 stand-ins + 184 conformance) and 8/8 new mutation rules caught; see the Verification Summary.
- Full repository suite: intentionally not run per instructions (`NOT TESTED`); `tools.packaging.import_check` was not re-run after Part B/C edits (`INSPECTED ONLY`, stale).

## Follow-up Part B/C: Alignment, Diagnostics, Limits and Agreement

### Checker changes

- `tools/conformance/checks.py`:
  - `derived_from` missing sources and cycles are diagnostics under `run["dependencies"]`; they no longer add `RUN_CONTRADICTORY` gaps or affect completeness, verdict or release limits.
  - Unified envelope field allowance comes from `AIEvent.model_fields` (includes `derived_from`); `tools/conformance/models.py` optional envelope fields now include `derived_from`.
  - `blocking_refused_line_count` and `refused_line_count` count every refused line; the unreachable `UNREGISTERED_NOT_YET_SUPPORTED` exclusion branch has been removed.
- `tools/conformance/checks.py` envelope and payload behavior verified against current platform:
  - Registered namespaced types are `REGISTERED_CUSTOM` without an unregistered gap.
  - Unregistered namespaced schema `1.1` types are accepted and produce an `EVENT_UNREGISTERED` gap; schema `1.0` and >150-character names are refused as `INVALID_ENVELOPE` without an unregistered gap; 150 characters is accepted.
  - `plan_changed` requires current platform fields `plan_id`, `added_steps`, `removed_step_ids`, `reordered_step_ids`, `reason`; `memory_read` with `found: false` permits null `source` and `age_seconds`; null fields in plan/memory payloads require `unknown_fields` declaration.
  - `derived_from` is ordered in event identity: absent and null are equal, null and `[]` conflict, order differences conflict; 50 entries accepted; 51, self-reference, duplicates, and schema `1.0` refused.
  - `max_events` and payload limits exclude worker lifecycle events; equality at a limit is accepted; 1,001 counted events is accepted at limit 1,001 and 1,002 is refused without truncation.
- `tools/conformance/models.py`: added `derived_from` to optional envelope fields.

### Tests and verification

- Added 16 in-process tests bringing `test_checks_in_process.py` to 142 tests; added one >1,000-event platform-agreement test bringing that file to 6 tests; expanded `test_plan_executor_conformance.py` to 4 tests (completed, `AGENT_REFUSED`, wrong answers, `STEP_LIMIT` failure), each comparing every real-executor run's checker completeness with platform `compute_completeness`.
- Initial current baseline before Part B/C edits: `182 passed`; targeted platform agreement: `5 passed`.
- Current final combined run: `python -m pytest tests/conformance tests/standins -q --tb=short -rs` -> `202 passed` in 75.35s (`18` stand-ins + `184` conformance = `32` CLI + `142` in-process + `6` platform agreement + `4` executor E2E); `TESTED AND PASSED`.
- Current 8-rule mutation proof, run in a scratch copy outside the repository with baseline probes all passing (`rc=0`), each rule in turn breaking its selected test (`rc=1`): registered custom classification; unregistered gap only for accepted schema-`1.1` namespaced events; `plan_changed` current fields; `memory_read` `found: false` nullable source/age; `derived_from` in identity; `derived_from` dependencies diagnostics-only; `max_events` excludes worker lifecycle; payload limit excludes worker lifecycle. Result: `8/8 MUTANT_KILLED`, `0` survivors, `0` timeouts; repository source/tests were not mutated.
- Preserved the single known platform completeness disagreement: `defect_lifecycle_missing_end.jsonl` / `run-noend` -> platform `None`, checker `INCOMPLETE`.

## Latest Review Follow-up: Deep JSON, Platform Completeness, Refusals and Executor Events

### Implemented changes

- `tools/conformance/checks.py`:
  - Both raw JSON parsing paths (`check_envelopes` and `_refused_event_counts`) catch `RecursionError` alongside `json.JSONDecodeError`, so deeply nested invalid lines are isolated as refused lines rather than internal errors.
  - `_platform_events` filters to platform-accepted events, deduplicates by `event_id`, and fills missing sequence numbers using storage-like `max(previous)+1` allocation per `(run_id, producer_id)` starting from `1` in input order.
  - `_refused_event_counts` counts every validation-refused line whose raw JSON is a top-level object with a stripped, non-empty string `run_id`; counts are not limited to schema-only failures.
  - `_platform_assessments` applies `assess_completeness` to the normalized accepted events and exposes `platform_completeness` as `{value, causes}` with sorted causes.
  - Each run exposes `refused_event_count`; a refused count downgrades `COMPLETE`/`UNKNOWN` to `INCOMPLETE`, preserves stronger statuses, forces `counts_as_passed=False`, and keeps the refusal diagnostic.
  - Removed the unreachable `UNREGISTERED_NOT_YET_SUPPORTED` exclusion branch; every refused line is counted and blocks release limits uniformly.
- `tools/conformance/report.py`: passes `valid_envelope_events` and refused counts by run into `check_runs`.
- `tests/conformance/test_conformance.py`: deep nesting regression raised to `100000` levels while preserving the refusal/isolation assertions.
- `tests/conformance/test_checks_in_process.py`: tests 067-069 now expect `INCOMPLETE` with `refused_event_count == 2` for refused-line scenarios; in-process suite remains 142 tests.
- `tests/conformance/test_platform_agreement.py`:
  - Platform completeness helper mirrors accepted-event deduplication, storage-like sequence allocation, and `assess_completeness` causes.
  - Exhaustive single-change mutation test covers the requested remove/repeat events, repeat/conflicting `event_id`, sequence change/reuse, producer change, naive timestamp, parent removal/cycle/missing parent, missing/self `derived_from`, unregistered type, and payload-field removal.
  - Agreement assertions enforce checker never softer than platform under `COMPLETE`, `UNKNOWN`, then `INCOMPLETE`/`CONTRADICTORY`/`null`; stricter checker status is permitted only for refused events or lifecycle/cause codes `MISSING_RUN_STARTED`, `MISSING_RUN_END`, `PARENT_CYCLE`, `RETRIEVAL_COMPLETED_WITHOUT_START`.
  - Added missing-sequence normalization agreement coverage (`e7` -> `COMPLETE`, `e1` -> `CONTRADICTORY`/`SEQUENCE_REUSED`) and assertion of refused counts/status/non-passing results. File now has 8 tests.
- `tests/conformance/test_plan_executor_conformance.py`:
  - `_export_event` includes `derived_from` when not `None`, preserving `[]` distinct from absent.
  - Platform status helper deduplicates by `event_id` and assigns storage-like missing sequences.
  - Added `EventsAgentInvoker` plus parametrized scenarios `healthy`, `repeated_calls`, `failed_tool`, `refusal`, and `unregistered_type`; added a one-run >1,000-event execution case. File now has 10 tests.

### Verification

- `python -m pytest tests/conformance -q --tb=short -rs` -> `192 passed in 60.91s`; `TESTED AND PASSED`.
- `python -m pytest tests/standins -q --tb=short -rs` -> `18 passed in 0.18s`; `TESTED AND PASSED`.
- `python -m tools.packaging.import_check` -> `314 modules found in src`, `314 modules imported from the wheel`, `0 import failures`, `13 scratchpad modules excluded`, `RESULT: OK`; `TESTED AND PASSED`.
- Scratch-copy mutation proof (`C:\Users\user\AppData\Local\Temp\opencode\review_mutation_proof.py`; baseline probes all `rc=0`; repository untouched):
  - `M1` remove deep-JSON `RecursionError` catches -> failed `test_deeply_nested_json_reported_as_invalid_line_without_crash` (`rc=1`, internal error).
  - `M2` include refused events in platform completeness -> failed exhaustive agreement (`rc=1`).
  - `M3` remove accepted-event `event_id` deduplication -> failed exhaustive agreement (`rc=1`).
  - `M4` assign wrong missing sequence number -> failed missing-sequence normalization test (`rc=1`).
  - `M5` drop platform completeness causes -> failed missing-sequence normalization test (`rc=1`).
  - `M6` count only schema-refused lines -> failed exhaustive agreement on naive timestamp (`rc=1`).
  - `M7` remove refused-status downgrade -> failed exhaustive agreement (`rc=1`).
  - `M8` remove refusal status/count handling -> failed exhaustive agreement (`rc=1`); the standalone `counts_as_passed` guard is redundant with the status downgrade, so its removal alone is an equivalent mutant.
  - `M9` omit `derived_from` from executor export field list -> failed executor `healthy` scenario (`rc=1`, `KeyError`).
  - `M10` export `derived_from` only when truthy -> failed executor `healthy` scenario (`rc=1`, `[]` lost).
  - Result: `10/10` caught, `0` survivors, `0` timeouts; all restored to scratch originals.
- Static check after edits: an occurrence search finds `UNREGISTERED_NOT_YET_SUPPORTED` only in this report's history; no occurrence remains under `tools/` or `tests/`; `INSPECTED ONLY`.
- Known disagreement remains exactly `defect_lifecycle_missing_end.jsonl` / `run-noend`: platform `None`, checker `INCOMPLETE`.


