# Phase 4: Stored events to behavior RunInput

Status: pure event mapper implemented at `src/ai_eval_platform/monitoring/behavior/from_events.py`; rule version is `1.4.0`; 14 mapper tests pass; the full behavior suite passes twice (`172 passed in 25.65s` and `172 passed in 31.24s`).

Created files:

- `src/ai_eval_platform/monitoring/behavior/from_events.py`
- `tests/monitoring/behavior/test_from_events.py`
- `docs/reports/behavior_event_mapper.md`

Files updated for the `1.4.0` unreported-arguments fix:

- `src/ai_eval_platform/monitoring/behavior/models.py` — `RunStep.arguments_reported` defaults to `True`; `RULE_VERSION` is `1.4.0`.
- `src/ai_eval_platform/monitoring/behavior/canonical.py` — `step_key` includes `arguments_reported` for deterministic deduplication.
- `src/ai_eval_platform/monitoring/behavior/rules.py` — loop excludes steps whose arguments were not reported and lists them as unresolved.
- `src/ai_eval_platform/monitoring/behavior/from_events.py` — sets `arguments_reported` to `False` for missing, ambiguous or unreported arguments.
- `tests/monitoring/behavior/test_rule_loop.py` — adds default, exclusion and signal-with-unresolved tests.
- `tests/monitoring/behavior/test_from_events.py` — asserts `arguments_reported`, adds the three-unreported-search regression and adds deterministic conflicting-duplicate coverage.
- `tests/monitoring/behavior/test_defects_1_2_3.py` and `tests/monitoring/behavior/test_review_fixes.py` — only the rule-version pin tests were renamed and updated.
- `docs/reports/behavior_signals.md` and `docs/reports/behavior_event_mapper.md` — updated with `1.4.0` behavior and exact verification numbers.

The mapper does not open a database, read a clock, use randomness, call Kafka/network services, log, or add runtime wiring. `from_events` is imported from its submodule and was not added to `behavior/__init__.py`, keeping existing package files unchanged in that respect.

## Mapper contract

`from_events(events, *, profile, visibility)` accepts stored/detached event objects and returns a `MappedRun` with:

- `run_input`: a frozen Pydantic `RunInput` (`run_id`, ordered `steps`, `final_answer`, `stop_reason`, `visibility`, `profile`).
- `limitations`: a sorted list of event-id-bearing mapper limitations.
- `unmapped_event_ids`: a sorted list of unique ids whose `event_type` is not a known `EventType` member.

The mapper is input-order independent and repeated-event safe:

- Events are deduplicated by `event_id`, choosing the lexicographically smallest canonical tuple of run id, producer, sequence, event id, parent, event type and canonical payload. `occurred_at` is not used.
- Final/context/answer selection and mapped step order are deterministic, ignoring delivery order and timestamps.
- Conflicting events sharing an id resolve deterministically rather than depending on the last delivery; `test_conflicting_duplicate_event_id_resolves_deterministically` covers this.

Refusal codes (message is only the code, so payload content is never exposed):

| Condition | `MappingError.code` |
|---|---|
| Events come from more than one `run_id` | `MIXED_RUNS` |
| No unique final event (`run_completed` or `run_failed`) | `NO_FINAL_EVENT` |
| More than one unique final event | `MULTIPLE_FINAL_EVENTS` |
| Final event has no or null `stop_reason` | `MISSING_STOP_REASON` |
| Final event has a non-`StopReason` value | `INVALID_STOP_REASON` |

Step mapping:

- Preserves `event_id`, producer (`producer_id`, or `legacy` through `producer_of`), `sequence_number` as `sequence`, and `parent_event_id` as `parent` exactly.
- Maps `tool_called` and `tool_completed` to tool steps; maps `verification_attempted`, `counter_evidence_requested`, `answer_revised` and `abstention` to their matching `HesitationKind`. Final, answer and context events are consumed for run metadata rather than emitted as steps. Other known `EventType` values are ignored without appearing in `unmapped_event_ids`; unknown event types are listed there and are never fatal.
- `tool_called` supplies `arguments` only when the field is present, not null, and not named in `unknown_fields`. It records `arguments_reported=True` in that case and `arguments_reported=False` otherwise (`arguments=None`).
- `tool_completed` receives `arguments` only from the unique `tool_called` with the same `call_id`. Missing, multiple or unreported matching calls produce `{}`, `arguments_reported=False` and, respectively, `<completed_event_id>:tool_completed.arguments_missing`, `<completed_event_id>:tool_completed.arguments_ambiguous`, or `<completed_event_id>:tool_completed.arguments_unreported`. Only a unique reported match sets `arguments_reported=True`.
- Any payload field named in `unknown_fields` is suppressed. The mapper never reads `error_message` into a step or limitation. Null result/success/error code are unreported; explicit `false` success is reported and explicit `""`, `[]` and `{}` results are reported.
- `answer_generated` supplies `final_answer.event_id` (preferring the final event's answer parent when it is an answer event, otherwise the single answer, otherwise a deterministic choice). `cited_source_ids` comes only from `context_assembled.payload.citations`: absent/unreported gives `None`, explicit `[]` gives `()`, and string or `{"source": ...}` entries are stripped, deduplicated and kept in first-seen order.

## Rule version 1.4.0: unreported arguments never equal

`RunStep.arguments_reported` is a boolean defaulting to `True` so existing direct callers and builders keep their meaning. The mapper sets it to `False` when arguments are missing, ambiguous or unreported (including hidden by `unknown_fields`). `canonical.step_key` includes the flag so deduplicating otherwise-conflicting steps stays deterministic.

`behavior.loop` never groups a step whose `arguments_reported` is `False`; it appends `{event_id, tool_name, reason: "arguments not reported"}` to `unresolved` instead. Three searches with unreported arguments and identical results therefore yield `NO_DATA` with three unresolved items and zero signals, rather than a false `SIGNAL`. If other steps with reported arguments prove a loop, the report remains `SIGNAL` and still lists the unreported step in `details["unresolved"]`.

Arguments are compared only by `behavior.loop` through `outcome_digests`. No other rule compares arguments. `step_key` includes canonical arguments only for deterministic deduplication, not for a behavior verdict.

Tests added for this change:

- `test_run_step_arguments_reported_defaults_true`
- `test_unreported_arguments_are_unresolved_and_do_not_signal`
- `test_reported_loop_still_signals_alongside_unreported_arguments`
- `test_three_searches_with_unreported_arguments_map_to_no_loop_signal`
- `test_conflicting_duplicate_event_id_resolves_deterministically`
- Existing mapper argument test now asserts `arguments_reported` for unique, missing, ambiguous, redelivered and hidden calls/completions.
- Version-pinning tests `test_defects_1_2_3.py::test_version_is_1_4_0` and `test_review_fixes.py::test_version_is_1_4_0` were the only tests updated solely for the version bump.

## Can each rule be answered from today's stored events?

| Rule (minimum visibility) | Stored facts used through the mapper | Missing or limiting facts | Answerable today? |
|---|---|---|---|
| `behavior.loop` (V2) | Tool call/completion pairing by `call_id`, arguments, result, success, error code, `arguments_reported` and outcome reported flags, sequence/parent, poll-tool profile and `RuleConfig` | Completed events do not carry arguments; they depend on a unique matching call. Missing, ambiguous or `unknown_fields`-hidden arguments yield a limitation, `arguments_reported=False` and empty args. Unreported arguments are never grouped. | Yes for unique reported call/complete pairs; constrained when pairing or argument fields are unreported. |
| `behavior.continued_after_bad_result` (V2) | Bad-result detection from `success`, `error_code`, result presence/emptiness, reported flags; recovery candidates from tool names, purpose groups and ordered/unordered relations; `answer_generated` event id; `abstention` maps to hesitation kind; stop reason | No stored event or mapped payload field populates structured `Acknowledgement.ADMITTED`/`DENIED`; the mapper leaves `acknowledgement` unset. Recovery and admission semantics still need the profile/tool purpose groups. | Partially: bad results, recovery, answer cut and abstention are answerable; structured admission/denial is not representable from mapped stored events. |
| `behavior.premature_answer` (V1) | Answer event id, tool names from calls/completions before the answer, hesitation events, reported tool failure/result flags, citations, stop reason, profile required tools/conditions | Richer or undeclared conditions remain `UNKNOWN`; condition semantics require the caller's profile. Unknown results are distinguished by reported flags. | Yes, subject to profile conditions; genuinely unknown conditions correctly remain `NO_DATA`/unresolved. |
| `behavior.used_weak_source` (V2) | Citation source ids from `context_assembled.citations`; tool declarations/trust/max age come from the profile | No mapped stored step fields provide provenance `source_ids`, explicit `used_source_ids`, or `data_age`; `tool_completed` has latency but no data age and `context_assembled` resources are not tied to a producing tool step. The mapper leaves steps with empty sources, no explicit usage and no data age. | Not fully: citations are answerable, but provenance, usage and source age are missing from today's mapped events, so weak-source findings are generally unresolved/`NO_DATA` unless another source provides them. |
| `behavior.redundant_tools` (V3) | Tool names, success/report flags, and `parent_event_id` preserved on steps | Needs a non-null parent on completed tool steps. The schema/storage can hold parents, but the current executor attaches `parent` only to the first agent document of a run, leaving later tool steps parentless; such runs are `NOT_OBSERVABLE`. Actual parent semantics also depend on the producer supplying them. | Conditionally: answerable when stored events contain tool-step parents, not from current executor-produced runs lacking those links. |
| `behavior.hesitation` (V2 capability gate) | The four stored hesitation event types map directly to all four `HesitationKind` values; event ids and order are preserved; profile declares capabilities/reported kinds | Only structured events are visible; no natural-language hesitation exists as a field, and implicit agent behavior without a stored event cannot be observed. | Yes for structured stored hesitation events; undeclared/unobserved distinctions come from the profile. |

Cross-rule fields absent from today's mapped event path: `RunStep.source_ids`, `RunStep.used_source_ids`, `RunStep.data_age`, and `RunStep.acknowledgement`. These are the main coverage gaps for `used_weak_source` and `continued_after_bad_result`; the mapper does not invent them.

## Test construction corrections

Two defects in the newly created `test_from_events.py` were corrected before the `1.3.0` mapper runs, without weakening assertions:

1. The hidden-outcome case now actually supplies `unknown_fields=["result", "success", "error_code"]`; previously it expected field suppression without declaring those fields unknown.
2. The executor end-to-end fixture now resolves the agent `Run.run_id` through `EvaluationResult` before selecting `Event` rows. `EvaluationPlanExecutor.execute()` returns persisted `EvaluationRun.evaluation_run_id` values, not agent run ids; the original query selected zero events and therefore could not exercise mapping.

## Mapper deliberate-break checks

The original `from_events.py` bytes were copied to a temporary backup copy. Each break was applied alone to the mapper working file, `tests/monitoring/behavior` was run with `-q --tb=short -x`, and the original copy was restored in a `finally` block. The first break (`dedup` keeping the last arrival) did not fail initially (`171 passed in 24.10s`), so `test_conflicting_duplicate_event_id_resolves_deterministically` was added; rerunning that same break then failed as required. All eight mapper rules were detected after that one added test. Restoration was byte-exact (`RESTORED_BYTE_EXACT=True`, SHA-256 `cf9b9b24234df01b07c78ef657b4fdfc00797ed075be3a00bee3ab1ec49a8e43`).

| Mapper rule | Temporary break in `from_events.py` | Failing test | Pytest result |
|---|---|---|---|
| 1. Deterministic duplicate/conflict resolution | Kept the last arrival instead of the lexicographically smallest event | `tests/monitoring/behavior/test_from_events.py::test_conflicting_duplicate_event_id_resolves_deterministically` | `1 failed, 37 passed in 22.20s` after adding test; initial `171 passed in 24.10s` exposed the gap |
| 2. Run/final refusal codes | Disabled `MIXED_RUNS` check | `tests/monitoring/behavior/test_from_events.py::test_refuses_missing_multiple_and_mixed_final_events_with_stable_codes` | `1 failed, 46 passed in 22.32s` |
| 3. Stop-reason validation | Disabled missing-stop-reason guard | `tests/monitoring/behavior/test_from_events.py::test_refuses_missing_multiple_and_mixed_final_events_with_stable_codes` | `1 failed, 46 passed in 21.13s` |
| 4. Envelope preservation | Made `_parent` always return `None` | `tests/monitoring/behavior/test_from_events.py::test_preserves_envelope_fields_and_is_order_and_repetition_independent` | `1 failed, 36 passed in 24.50s` |
| 5. Tool pairing and `arguments_reported` | Made `_completed_step` initialize `arguments_reported=True` | `tests/monitoring/behavior/test_from_events.py::test_tool_completed_arguments_come_only_from_a_unique_matching_call` | `1 failed, 37 passed in 21.52s` |
| 6. `unknown_fields` and reported flags | Ignored `unknown_fields` when reporting `result` | `tests/monitoring/behavior/test_from_events.py::test_unknown_fields_are_not_reported_and_nulls_are_unreported` | `1 failed, 39 passed in 21.09s` |
| 7. Final answer/citations stored fields | Treated explicit empty citations as `None` | `tests/monitoring/behavior/test_from_events.py::test_final_answer_and_citations_come_from_stored_fields_only` | `1 failed, 44 passed in 23.76s` |
| 8. Unknown event types unmapped | Stopped adding unknown event types to `unmapped_event_ids` | `tests/monitoring/behavior/test_from_events.py::test_unknown_event_types_are_unmapped_not_fatal_and_errors_and_limitations_hold_no_payload_content` | `1 failed, 47 passed in 19.37s` |

These mapper checks supersede the earlier `1.3.0` deliberate-break checks, which had modified `rules.py` rather than `from_events.py`.

## Verification

| Check | Command | Result | Label |
|---|---|---|---|
| 1.4.0 tests-first baseline after updating tests, before implementation | `python -m pytest -q --tb=short -rs tests/monitoring/behavior/test_rule_loop.py tests/monitoring/behavior/test_from_events.py tests/monitoring/behavior/test_review_fixes.py::test_version_is_1_4_0 tests/monitoring/behavior/test_defects_1_2_3.py::test_version_is_1_4_0` | `7 failed, 19 passed in 3.12s` (missing `RunStep.arguments_reported`, new loop/mapper expectations and version pins) | TESTED AND FAILED (expected pre-implementation failure) |
| Targeted tests after implementation before the duplicate-conflict test | same targeted command | `26 passed in 2.90s` | TESTED AND PASSED |
| Duplicate-conflict test after adding it | `python -m pytest -q --tb=short tests/monitoring/behavior/test_from_events.py::test_conflicting_duplicate_event_id_resolves_deterministically` | `1 passed in 1.90s` | TESTED AND PASSED |
| Mapper deliberate-break verification | temporary mapper copy mutations, eight rules one at a time, full behavior suite with `-x`, byte-exact restore | 8 of 8 breaks detected after adding one missing duplicate-conflict test; `RESTORED_BYTE_EXACT=True`; SHA-256 `cf9b9b24234df01b07c78ef657b4fdfc00797ed075be3a00bee3ab1ec49a8e43` | TESTED AND PASSED |
| Static lint on changed source files | `python -m ruff check --isolated --select F,E9 src/ai_eval_platform/monitoring/behavior/models.py src/ai_eval_platform/monitoring/behavior/canonical.py src/ai_eval_platform/monitoring/behavior/from_events.py src/ai_eval_platform/monitoring/behavior/rules.py` | `All checks passed!` | TESTED AND PASSED |
| Full behavior suite, run 1 after final source/test state | `python -m pytest -q --tb=short -rs tests/monitoring/behavior` | `172 passed in 25.65s` | TESTED AND PASSED |
| Full behavior suite, run 2 after final source/test state | `python -m pytest -q --tb=short -rs tests/monitoring/behavior` | `172 passed in 31.24s` | TESTED AND PASSED |
| Production PostgreSQL/Kafka runtime integration | not applicable; mapper is pure and no runtime entrypoint was wired | no result | NOT TESTED |
