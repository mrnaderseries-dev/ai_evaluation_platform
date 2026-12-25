# Phase 4: Six behaviour signals as pure functions

Status: implementation at rule version `1.3.0`; line-event and concurrency defect fixes verified. All 155 tests in `tests/monitoring/behavior` pass on two consecutive runs (`155 passed in 22.53s` and `155 passed in 20.42s`). The generated property tests pass unchanged; their prior `1.2.0` failures exposed unordered-pair guessing that is fixed in `1.3.0`. Contract: `docs/contracts/agent_event_contract_v1.md` (draft 7), sections 5–10 and 11.4; companion: `docs/contracts/next_stage_plan.md`.

Created files (source rules and existing tests in these locations were subsequently updated through `1.3.0`):

- `src/ai_eval_platform/monitoring/behavior/` — `models.py`, `canonical.py`, `rules.py`, `reports.py`, `fixtures.py`, `__init__.py`
- `tests/monitoring/behavior/` — `__init__.py`, `builders.py`, `test_rule_loop.py`, `test_rule_continued_after_bad_result.py`, `test_rule_premature_answer.py`, `test_rule_used_weak_source.py`, `test_rule_redundant_tools.py`, `test_rule_hesitation.py`, `test_invariants.py`, `test_fixtures.py`, `test_review_fixes.py`, `reference_order.py`, `test_defects_1_2_3.py`, `test_properties.py`
- `docs/reports/behavior_signals.md`

No existing file outside these three locations was changed. No database, clock, randomness, Kafka, network, logging or runtime wiring is used. All six rules are pure functions over frozen Pydantic models (`extra="forbid"`, `frozen=True`).

## Input and output shape

`RunInput` holds `run_id`, `steps` (tuple of `RunStep`), `final_answer` (`FinalAnswer`), `stop_reason`, `visibility` (`V0`–`V3`) and `profile` (`RunProfile`).

`RunStep` carries `event_id`, `producer`, `sequence`, `parent`, `step_type`, `tool_name`, `arguments`, `result`, `result_reported`, `success`, `success_reported`, `error_code`, `source_ids`, `used_source_ids`, `data_age`, `hesitation_kind`, `acknowledgement`. When `result_reported`/`success_reported` are omitted they are inferred from `result is not None`/`success is not None`; explicit `False` records an unreported outcome even when a field holds a value. `FinalAnswer` carries `event_id` and `cited_source_ids`. `RunProfile` carries version, `Capabilities` (`tools`, `retrieval`, `planning`, `memory`, `multi_turn`, `multi_agent`, each `YES`/`NO`/`UNKNOWN`), `ToolSpec` tuple (`name`, `purpose_group`, `effect`, `trust_level`, `max_data_age`), `RequiredTool` tuple (`tool_name`, `Condition`), `poll_tools`, `minimum_trust_level`, and `reported_hesitation_kinds` (kinds the adapter can actually report). `RuleConfig` holds `loop_minimum_calls` (default 3).

`evaluate_run(run, *, config=None, rules=None)` returns exactly one `RuleReport` per rule in `RULE_IDS` order. `evaluate_rule(rule_id, run, ...)` returns one report. Each report records `rule_id`, `rule_version` (`1.3.0`), `status` (`SIGNAL`, `NO_FINDING`, `NO_DATA`, `NOT_OBSERVABLE`, `NOT_APPLICABLE`, `FAILED`), `thresholds`, `signal_count`, `visibility`, `signals`, `counts`, `details`. Each `BehaviorSignal` records deduplicated sorted `source_event_ids`, `rule_id`, `rule_version`, `visibility` and `details`; raw arguments and results are never copied into signals, only SHA-256 digests of their canonical values (`arguments_sha256`, `result_sha256`). An exception inside one rule becomes `FAILED` for that rule only, with `error_type` in `details` and zero signals; the other five reports are unchanged.

Canonicalization (`canonical.py`): steps are deduplicated by `event_id` using the lexicographically smallest canonical `step_key` (including `result_reported` and `success_reported`), so conflicting redeliveries produce the same report in any order. `OrderIndex` is built once per run by `evaluate_run` and shared by all six built-in rules (`evaluate_rule` builds once when called standalone). It splits each producer's strictly increasing `sequence` values into chain segments (equal or missing sequences break segments) and adds cross-producer `parent` edges only when they do not create a cycle with producer order. Each node stores `min_pos`, the minimal reachable position per chain segment; parent-edge propagation walks only chain predecessors and parent ancestors until the vector stops decreasing. `order_steps` returns `OrderIndex.order` with the same deterministic topological heap tie-break as 1.1.0; `step_relation(left, right, steps)` and `OrderIndex.relation(left_id, right_id)` return `BEFORE`, `AFTER`, `SAME` or `UNORDERED` in O(1) from those vectors, never guessing a path. `source_event_ids` are deduplicated and sorted. Delivery order, redelivery and batch grouping cannot change a report (contract 3.7, 11.4).

Status precedence for every rule: capability gate (`NO` -> `NOT_APPLICABLE`, `UNKNOWN` -> `NO_DATA`) -> visibility gate (below the rule's minimum -> `NOT_OBSERVABLE`) -> answer/data gates -> evaluation. Evaluation collects `signals` and `unresolved` items: `SIGNAL` whenever any signal exists (a known signal is never hidden by a gap elsewhere, with unresolved items listed in `details["unresolved"]`); `NO_DATA` when nothing was found and at least one item could not be evaluated; otherwise `NO_FINDING`. `NOT_OBSERVABLE`, `NO_DATA` and `FAILED` are never reported as "no problem" (contract 6).

Reported versus unreported: `outcome_unreported(step)` is true when no failure was reported (`success_reported and success is False` or `error_code is not None`) and either `result_reported` or `success_reported` is false. An unreported outcome never counts as empty, equal, failed, successful or recovered; if it decides the outcome, the status is `NO_DATA` (loop, continued_after_bad_result, redundant_tools and the `TOOL_FAILED` condition).

## Exact rule definitions, thresholds and why

### 1. `behavior.loop` (V2, tools=YES)

Eligible steps are completed tool steps (`tool_name` present and `step_type` not in `{"tool_called", "tool_started", "tool_requested"}`) excluding tools in `profile.poll_tools`. Unreported outcomes are recorded as `unresolved` and excluded from grouping. Reported steps are grouped by `(tool_name, SHA-256(canonical(arguments)), SHA-256(canonical(result)), error_code or "")`. One signal is emitted per group whose size is at least `loop_minimum_calls`, carrying all group event ids and `call_count`, plus `arguments_sha256`, `result_sha256` and `error_code`. Same arguments with a new result or a different error code falls into a different group and cannot signal. All-poll runs yield `NO_FINDING`; no completed tool results yields `NO_DATA`.

Thresholds: `minimum_calls = 3` (configurable through `RuleConfig.loop_minimum_calls`, `ge=2`), `visibility_minimum = V2`, `poll_tools_excluded = True`, `digest_algorithm = sha256`. Why: contract 10 requires "same tool, same arguments, and no new result" and "at least N calls, default 3"; two identical calls may be a legitimate retry, while three identical responses are a stuck loop. Poll tools are excluded because repeating the same poll with the same status is normal (contract input: "tools allowed to poll").

### 2. `behavior.continued_after_bad_result` (V2, tools=YES)

`agent_answered(run)` requires `stop_reason != AGENT_REFUSED` and (`final_answer.event_id is not None` or `stop_reason == COMPLETED`); otherwise `NO_FINDING` with `details["reason"] == "no answer"`. Steps are cut relative to the final answer: only steps with `step_relation(step, answer_step) == BEFORE` are evaluated for bad results and recovery, and steps unordered relative to the answer are `unresolved`. A structured `ADMITTED` acknowledgement or an abstention at or before the answer suppresses the rule with `details["reason"] == "admitted"` or `"abstained"`; `UNKNOWN` and `DENIED` still signal (contract 10: "or saying so").

A bad result is a completed tool step with `success_reported and success is False`, `error_code` present, or a reported empty result (`None`, `""`, `[]`, `{}`). For each bad step, every other completed step is checked by its real relation to the bad step (`1.3.0`): a step before the bad step is ignored; a candidate after it may be a recovery; an unordered candidate is only a blocker when it could be that bad step's recovery. Recovery is a reported non-empty success (`success_reported and success is True` and `result_reported` and non-empty), in an ordered-after step, whose `tool_name` equals the bad tool's name or whose `purpose_group` matches. An unreported outcome on an ordered-after candidate, or an unordered candidate that could be a recovery (same tool or purpose group and an unreported outcome or possible reported success), blocks recovery for that bad step and is added to `unresolved` unless a definite recovery exists. An unordered step that could not be a recovery (wrong tool and purpose group, or a reported failed/empty result) does not block. A definite recovery wins over pending unordered or unreported uncertainty: its pending `unresolved` items are discarded and no signal is emitted for that bad step. If no definite recovery survives, unresolved items are retained and, when blocked, no signal is emitted; otherwise every definite unrecovered bad step produces one signal carrying the bad step id, answer event id (if known), any structured acknowledgement step ids, `error_code`, `purpose_group`, and `acknowledgement`. Acknowledgement is `ADMITTED` or `DENIED` only when a structured step explicitly sets it, otherwise `UNKNOWN`; answer text is neither modelled nor read. `stop_reason` is recorded in report details and never suppresses a real signal.

Thresholds: `minimum_bad_results = 1`, `visibility_minimum = V2`, `acknowledgement_default = UNKNOWN`, `admission_suppresses = True`, `abstention_suppresses = True`. Why: one unrecovered failed or empty tool result before the answer is already the pattern described in contract 10; `UNKNOWN` prevents guessing that the agent admitted the problem.

### 3. `behavior.premature_answer` (V1, tools=YES)

`agent_answered(run)` gates the rule; a non-answer returns `NO_FINDING` with `reason: "no answer"`. `Condition` is a small structured model with kinds `ALWAYS`, `CITED_SOURCE_PRESENT`, `STOP_REASON`, `TOOL_CALLED`, `TOOL_FAILED`, `HESITATION_PRESENT`, `UNKNOWN`. `condition_state` returns `True`, `False` or unknown (`None`). `TOOL_FAILED` is true only for a reported failure (of the named tool or any tool when `value is None`), `None` when an outcome that could decide failure is unreported, and false otherwise. Any unknown condition, unreported decisive condition, or unordered step relative to the answer becomes an `unresolved` item.

`called_tools` is the set of `tool_name` on every step before the answer, regardless of `step_type`, outcome or reported flags: a `tool_called` event, a completed step with an unreported outcome, and a failed call all count as called (1.2.0 fix). Steps `UNORDERED` relative to the answer are not in `called_tools`; their tool names are collected separately from the unordered items (`1.3.0`). For each required tool whose condition holds and which has no definite call before the final answer: if the tool appears in an unordered step, it is reported as unresolved and no signal is emitted for that tool; if it was never called, or called only after the answer, one signal is emitted with `required_tool`, `condition_kind` and the answer event id when known. Unresolved items are listed in `details["unresolved"]`; if any signal exists the status is `SIGNAL`, otherwise unresolved items yield `NO_DATA`. A failed required tool is a bad-result concern for `continued_after_bad_result`, not a premature call.

Thresholds: `visibility_minimum = V1`, `unknown_condition_status = NO_DATA`, `required_tool_count` (number declared in the profile). Why: V1 exposes the list of tool calls, which is all this rule needs (contract 10); an unknown or unreported condition must be a coverage gap rather than a silent pass.

### 4. `behavior.used_weak_source` (V2, tools=YES)

The usage set is `final_answer.cited_source_ids` union all `step.used_source_ids`. If citations are `None` and no step has `used_source_ids`, the rule returns `NO_DATA`. Every source and producer step is evaluated; missing provenance, an undeclared tool, or a missing `data_age` when `max_data_age` is declared is appended to `unresolved` instead of aborting the rule. A source is weak if `tool.trust_level < profile.minimum_trust_level` (strictly below) or `data_age > tool.max_data_age` (strictly greater). One signal per weak (source, producer step) records `source_id`, `tool_name`, `trust_level`, `minimum_trust_level`, `data_age`, `max_data_age`, `weak_trust`, `weak_age`; its `source_event_ids` are the producer step plus citing step/answer ids. Any known weak-source signal wins over unresolved items; otherwise unresolved items yield `NO_DATA`.

Thresholds: `minimum_trust_level` from the profile (default `MEDIUM`, ordered `UNKNOWN=0 < LOW=1 < MEDIUM=2 < HIGH=3`), `age_comparison = strictly_greater_than_maximum`, `visibility_minimum = V2`. Why: contract 10 says "below the declared trust level, or older than allowed"; exact boundary values are healthy so a profile set to the observed trust or age does not alarm.

### 5. `behavior.redundant_tools` (V3, tools=YES)

Requires V3 and at least one non-None `parent` on a step; without parents the rule returns `NOT_OBSERVABLE` even at V3. Completed tool steps with a parent are grouped by `(parent, purpose_group)`. Undeclared tools are appended to `unresolved`. Within each group in canonical order, the first step with a reported success and a reported non-failed outcome is the anchor; an unreported earlier step is added to `unresolved` and cannot become an anchor. Every later step with a different `tool_name` and `step_relation(anchor, step) == BEFORE` produces one signal with both event ids plus `parent`, `purpose_group`, `first_tool`, `redundant_tool`. An unordered anchor pair is added to `unresolved` rather than guessed. Same tool repeated, different parents, different purpose groups, a different tool called before the first success, or a known signal alongside unresolved items follow the signal-wins precedence.

Thresholds: `visibility_minimum = V3`, `requires_parent = True`, `minimum_redundant_calls = 1`. Why: contract 10 defines this as two different tools of one purpose group under the same parent step after the first succeeded, which needs V3 parents and profile purpose groups; one such pair is enough to report.

### 6. `behavior.hesitation` (V2, capability gate)

Structured kinds: `verification` (`verification_attempted`, `verification`), `counter_evidence` (`counter_evidence_requested`, `counter_evidence`), `answer_revision` (`answer_revised`, `answer_revision`), `abstention` (`abstention`), or an explicit `step.hesitation_kind`. Capability gate: all six capabilities `NO` -> `NOT_APPLICABLE`; no `YES` and some `UNKNOWN` -> `NO_DATA`. All four kinds are counted from observed steps regardless of `reported_hesitation_kinds` (1.2.0 fix). `NOT_OBSERVABLE` with `reason: "no declared hesitation kinds and no observed hesitation events"` applies only when the profile declares nothing and nothing was seen. Any observed kind yields `SIGNAL` with one signal per observed kind carrying its event ids, `count` and `profile_mismatch`; kinds observed but not declared are listed in `details["undeclared_kinds"]` and `details["profile_mismatch"]` is true. `details["unseen_kinds"]` lists undeclared kinds with count zero, and `details["declared_unobserved_kinds"]` lists declared kinds with count zero. No steps -> `NO_DATA`. `counts` always lists all four kinds with integer counts; `signal_count` equals the number of observed kinds. `SIGNAL` here is descriptive and never a fault (`thresholds.is_fault = False`, contract 10).

Thresholds: `visibility_minimum = V2`, `is_fault = False`, `kinds = [verification, counter_evidence, answer_revision, abstention]`, `declared_kinds` from the profile. Why: contract 10 requires each kind and its count and says hesitation is what can be observed, not a claim about what the model felt.

## Independent-review fixes (1.1.0, retained through 1.3.0)

1. Known signals are never hidden by a gap in `used_weak_source`, `premature_answer` and `redundant_tools`; unresolved items are listed in `details["unresolved"]`, and `NO_DATA` applies only when nothing was found and something could not be evaluated.
2. `continued_after_bad_result` and `premature_answer` require an answer; non-answers return `NO_FINDING` with `reason: "no answer"`.
3. Structured `ADMITTED` acknowledgements or abstentions before (or on) the answer suppress `continued_after_bad_result` with reason `"admitted"`/`"abstained"`; `UNKNOWN` and `DENIED` still signal. The existing test `test_structured_admitted_stays_quiet_and_denied_still_signals` in `tests/monitoring/behavior/test_rule_continued_after_bad_result.py` was changed from expecting `SIGNAL` on ADMITTED to expecting `NO_FINDING` with `reason == "admitted"`, while keeping its `SIGNAL` assertion for DENIED. No test was weakened or deleted; the expectation now matches contract 10 ("or saying so").
4. `result_reported` and `success_reported` separate "not reported" from empty/failed/successful; unreported outcomes never count as a recovery, anchor, equality group, bad result or `TOOL_FAILED`, and yield `NO_DATA` when decisive.
5. `order_steps` preserves producer `sequence` order even when a cross-producer `parent` points the other way; a parent link that would contradict producer order is not added. Two steps with no path are `UNORDERED`, and order-dependent rules record `unresolved` instead of guessing.
6. Bad results, recoveries, admissions and abstentions are cut at the answer via `steps_relative_to_answer`.
7. `reported_hesitation_kinds` makes hesitation observability explicit (superseded by the 1.2.0 fix below).
8. Loop signals store `arguments_sha256` and `result_sha256` (SHA-256 of the canonical value) and no raw arguments or results.

## Remaining defect fixes (1.2.0)

1. Shared ordering and performance. In 1.1.0, `step_relation` rebuilt the order graph on every pair (467 times on one 200-step run); `continued_after_bad_result` took `0.3097s` at 100 steps, `1.2945s` at 200 and `4.8786s` at 400. `OrderIndex` now builds one chain-segment/min-pos structure per run and is passed through `evaluate_run` to all rules, making pair relations O(1). `tests/monitoring/behavior/reference_order.py` preserves the exact 1.1.0 graph for equivalence checks; `test_defects_1_2_3.py` compares `index.steps`, `index.order`, every pair relation and `steps_relative_to_answer` against that reference over 250 deterministic generated runs (2–5 producers, missing/equal sequences, parents and cycles). Growth is checked without a clock by `test_line_event_growth_250_to_1000_within_5x_for_every_rule` (replacing the prior 1000→4000 timing test): `line_events` counts executed Python `line` events with `sys.settrace` while `evaluate_rule` runs on 250 and on 1000 steps, always restoring the previous trace function in `finally`, and requires `large_events <= 5 * small_events` for every rule. Exact line-event counts (250→1000 steps): `behavior.loop 97289 → 387144 (3.98x)`, `behavior.continued_after_bad_result 80246 → 321719 (4.01x)`, `behavior.premature_answer 77257 → 310125 (4.01x)`, `behavior.used_weak_source 43768 → 175363 (4.01x)`, `behavior.redundant_tools 44273 → 177284 (4.00x)`, `behavior.hesitation 44236 → 176581 (3.99x)`; all are under 5x. Earlier clock-based measurements (no longer asserted by a test): `evaluate_run` medians at `100/1000/5000` steps `0.0063s/0.0847s/0.4559s`; `OrderIndex.from_steps` medians `0.0009s/0.0190s/0.1019s`.
2. `premature_answer` checks call presence, not success. `called_tools` now collects `tool_name` from every step before the answer, including `tool_called`, unreported completed steps and failed calls; the unreported-required-tool `unresolved` block was removed. A failed call still yields `TOOL_FAILED` only when the outcome is reported and belongs to `continued_after_bad_result`.
3. `hesitation` reports observed profile mismatches. All observed kinds are counted and signalled even when absent from `reported_hesitation_kinds`, with `undeclared_kinds` and `profile_mismatch` recorded in report and signal details. `NOT_OBSERVABLE` requires both an empty declaration and zero observed events.
4. Three existing 1.1.0 test expectations were updated to the 1.2.0 contract in `tests/monitoring/behavior/test_review_fixes.py`, and `test_version_is_1_1_0` became `test_version_is_1_2_0`; no test was weakened, deleted or skipped:
   - `test_tool_failed_condition_true_for_reported_failure` -> `test_tool_failed_condition_does_not_signal_for_called_failed_tool` (`NO_FINDING`).
   - `test_hesitation_no_declared_kinds_is_not_observable` -> `test_hesitation_observed_without_declaration_is_signal` (`SIGNAL`, `profile_mismatch` true, `undeclared_kinds == ["verification"]`).
   - `test_hesitation_signal_reports_only_declared_kinds` -> `test_hesitation_undeclared_observed_kind_is_signal` (`abstention` counted 1, `undeclared_kinds == ["abstention"]`, `profile_mismatch` true, `unseen_kinds == {"counter_evidence", "answer_revision"}`).

## Concurrency defect fixes (1.3.0)

1. `continued_after_bad_result` no longer slices only steps later in canonical order (`completed[bad_position + 1:]`). It checks every other completed step using the real relation from `OrderIndex`:
   - steps before the bad step are ignored;
   - an unordered step that could not be a recovery is ignored, so it no longer blocks a signal;
   - an unordered step that could be a recovery, or an unreported step ordered after the bad step, blocks recovery and is retained in `details["unresolved"]` only if no definite recovery exists;
   - a definite ordered recovery wins over pending unordered or unreported uncertainty, discards that bad step's pending unresolved items, and emits no signal.
2. `premature_answer` now distinguishes calls before the answer, unordered relative to the answer, and after the answer. Required tools appearing only in unordered steps are reported as unresolved and emit no signal for that tool; never-called tools and tools called only after the answer still emit `SIGNAL`. A run with one missing required tool and one unordered required-tool call produces one signal and one unresolved item.
3. Five regression tests were added: `test_unordered_step_that_cannot_recover_does_not_block` and `test_definite_recovery_overrides_unordered_step` in `tests/monitoring/behavior/test_rule_continued_after_bad_result.py`; `test_missing_required_tool_still_signals_when_other_steps_unordered`, `test_missing_tool_and_unordered_tool_produce_one_signal_and_one_unresolved`, and `test_required_tool_called_only_after_answer_still_signals` in `tests/monitoring/behavior/test_rule_premature_answer.py`.
4. `RULE_VERSION` changed from `1.2.0` to `1.3.0`. Only the two version-pinning tests were renamed and updated: `test_version_is_1_2_0` -> `test_version_is_1_3_0` in `test_review_fixes.py` and `test_defects_1_2_3.py`. `tests/monitoring/behavior/test_properties.py` was not modified. No test was weakened, deleted or skipped.

## Packaged planted-fault fixtures

`fixtures.py` exports `SCENARIOS` and `run_fixture(rule_id, kind)` with `planted`, `healthy` and `near_miss` builders for every rule, plus `fixture_profile()` (declaring all four hesitation kinds). Each planted case produces `SIGNAL`; each healthy and near-miss case produces `NO_FINDING` under its own rule.

## Deliberate-break detection

Each deliberate break was applied alone to the `1.1.0` code, `tests/monitoring/behavior` was run, the failing test(s) were recorded, and the original code was restored byte-for-byte. Every break made at least one test fail. These fixes remain through `1.3.0`.

| Deliberate break | Failing test(s) that catch it |
|---|---|
| ignoring `error_code` in the loop key | `tests/monitoring/behavior/test_review_fixes.py::test_loop_error_code_is_part_of_identity` |
| accepting an earlier success as recovery | `test_earlier_success_is_not_recovery_for_later_bad_result`, `test_sequence_order_is_respected`, `test_unreported_later_step_is_not_recovery`, `test_recovery_after_answer_is_ignored`, `test_bad_result_after_answer_is_ignored`, `test_admission_after_answer_does_not_suppress`, `test_packaged_fixtures[healthy-behavior.continued_after_bad_result]`, `test_packaged_fixtures[near_miss-behavior.continued_after_bad_result]`, `test_rule_continued_after_bad_result.py::test_healthy_run`, `test_near_miss_same_tool_recovers`, `test_near_miss_empty_then_success` (8 test failures on the isolated run) |
| accepting an empty result as recovery | `test_review_fixes.py::test_recovery_helper_rejects_empty_result` |
| accepting a failed call as recovery | `test_review_fixes.py::test_recovery_helper_rejects_failed_call`, `test_recovery_helper_rejects_empty_result` |
| not treating an empty result as bad | `test_review_fixes.py::test_explicit_reported_empty_counts_as_empty`, `test_empty_result_is_not_recovery`, `test_recovery_helper_rejects_empty_result`, `test_empty_result_is_bad` |
| not treating `error_code` as bad | `test_review_fixes.py::test_error_code_is_bad` |
| not cutting steps at the answer | `test_review_fixes.py::test_recovery_after_answer_is_ignored`, `test_bad_result_after_answer_is_ignored` |
| ignoring parent order | `test_review_fixes.py::test_order_steps_keeps_producer_sequence_despite_cross_producer_parent`, `test_defects_1_2_3.py::test_ordering_matches_1_1_0_reference_on_250_generated_runs` |
| `TOOL_FAILED` true for any call | `test_review_fixes.py::test_tool_failed_condition_not_true_for_successful_other_tool` |
| ignoring sequence order | 17 failures including `test_sequence_order_is_respected`, `test_order_steps_keeps_producer_sequence_despite_cross_producer_parent`, `test_recovery_after_answer_is_ignored`, `test_bad_result_after_answer_is_ignored`, `test_admission_after_answer_does_not_suppress`, `test_redundant_signal_not_hidden_by_undeclared_tool`, `test_report_shape_and_all_six_rules_fire`, `test_rule_continued_after_bad_result.py::test_planted_fault`, `test_rule_redundant_tools.py::test_planted_fault` |
| keeping whichever duplicate arrives last when payloads differ | `test_review_fixes.py::test_conflicting_duplicate_event_id_is_order_independent` |

## Test counts

| File | Tests |
|---|---|
| `test_rule_loop.py` | 8 |
| `test_rule_continued_after_bad_result.py` | 10 |
| `test_rule_premature_answer.py` | 12 |
| `test_rule_used_weak_source.py` | 9 |
| `test_rule_redundant_tools.py` | 10 |
| `test_rule_hesitation.py` | 7 |
| `test_invariants.py` | 7 |
| `test_fixtures.py` | 24 (18 parametrized scenario checks + 6 shuffle checks) |
| `test_review_fixes.py` | 45 |
| `test_defects_1_2_3.py` | 12 |
| `test_properties.py` | 11 |
| Total | 155 |

Coverage per rule: one planted fault, one healthy run, one or more near misses that stay quiet, too low visibility, missing capability, missing data, plus the 45 review-fix tests covering signal-wins precedence, answer gates, admission/abstention, reported vs unreported outcomes, ordering, hesitation declarations, SHA-256 digests and deliberate-break-sensitive cases. The 12 defect tests cover the rule version, 250-run exact equivalence with the `1.1.0` ordering helper, relative-to-answer equivalence, 250→1000 line-event growth for every rule (`sys.settrace`, `large <= 5 * small`, no clock), premature-call presence across three step shapes, `TOOL_FAILED` condition separation, hesitation profile mismatch in three scenarios, and all six rules firing in `evaluate_run`. Global property tests cover shuffled input (5 deterministic permutations), repeated `event_id`, two identical runs, `RuleConfig` reproducibility, one crashing rule isolated as `FAILED` while the other five reports are byte-identical, `evaluate_rule` matching `evaluate_run`, report shape and thresholds, canonical argument key order, and all six faults firing in one mixed run. `test_properties.py` adds the contract 11.4 generated corpus and concurrency probes described below, unchanged by `1.3.0`; the five `1.3.0` regression tests cover unordered non-recovery steps, recovery overriding unordered uncertainty, missing tools with unordered steps, one missing plus one unordered required tool, and tools called only after the answer.

## Generated property tests (contract 11.4)

`tests/monitoring/behavior/test_properties.py` adds 11 tests over a deterministic corpus of 100 runs (`random.Random` seeds `0`–`99`). Every run has 5–20 steps, at least two producers and at least one parentless step; all use `base_profile()`, `Visibility.V3` and `stop_reason=COMPLETED`. Seed ranges:

- `0`–`39`: healthy safe runs, unique arguments/results, no bad results, citations `()`, one parent link; every rule returns `NO_FINDING`.
- `40`–`69`: five ordered planted runs per rule; each planted run produces `SIGNAL` for its target rule.
- `70`–`99`: five unordered concurrency probes per rule; each core pair is confirmed `StepOrder.UNORDERED` by the independent `reference_order.step_relation` oracle.

The corpus assertion also requires both `SIGNAL` and `NO_FINDING` to occur for every rule. The 11 tests are: corpus shape/outcomes, order, repetition, grouping, information growth, and one concurrency test per rule (`pytest.mark.parametrize`).

Property checks per rule:

1. Order does not matter: `evaluate_run` per-rule reports equal the baseline under reversed steps, three seeded shuffles, and reverse `event_id` sort; the input `RunInput` equals its deep snapshot afterwards.
2. Repetition does not matter: doubled steps, interleaved duplicates of every step, and a three-times duplicate of one step all equal the baseline per-rule reports.
3. Grouping does not matter: batch sizes `1`, `2`, `3` and `5`, rotated and partly reversed, then flattened, all equal the baseline per-rule reports.
4. Information only grows: appending a unique inert step (`!inert-<seed>`, `write_note`, parent `None`, no sources, no hesitation) keeps every prior event id in `order_steps`, keeps every baseline signal and unresolved item for every rule, and permits new signals/unresolved items.
5. Concurrency is admitted: the independent order oracle confirms each probe pair is `UNORDERED`. `loop`, `used_weak_source` and `hesitation` keep their expected signals; `redundant_tools` returns `NO_DATA` with unresolved items; `continued_after_bad_result` and `premature_answer` are expected to return `NO_DATA` with zero signals and unresolved items.

Resolved in `1.3.0` (the property tests and their assertions were not modified):

- `seed=75`, `rule=behavior.continued_after_bad_result`: before the fix, actual `SIGNAL` with `signal_count=1` and `unresolved=[]`; expected `NO_DATA` with unresolved. Smallest 2-step reproducer: `a-good` (`producer=good-producer`, `sequence=1`, `parent=None`, `tool_name=lookup`, `result=good-result`, `success=True`) and `z-bad` (`producer=bad-producer`, `sequence=1`, `parent=None`, `tool_name=search`, `result=None`, `success=False`, `error_code=E1`), `answer_event_id=answer-1`, `Visibility.V3`, `cited_source_ids=()`. `reference_order.step_relation(a-good, z-bad)` is `UNORDERED`. The fix now checks the earlier unordered recovery candidate and returns `NO_DATA` with unresolved instead of guessing a signal.
- `seed=80`, `rule=behavior.premature_answer`: before the fix, actual `SIGNAL` with `signal_count=1` and `unresolved` containing the unordered search step plus fillers; expected `NO_DATA` with zero signals and unresolved. Smallest 2-step reproducer: `a-search` (`producer=search-producer`, `sequence=1`, `parent=None`, `tool_name=search`, `arguments={"q": "q"}`, `result="r"`, `success=True`) and `z-answer` (`producer=answer-producer`, `sequence=1`, `parent=None`, `step_type=answer_generated`), `answer_event_id=z-answer`, `Visibility.V3`, `cited_source_ids=()`. `reference_order.step_relation(a-search, z-answer)` is `UNORDERED`; `rule_premature_answer` records the unordered pair as unresolved and no longer signals the required tool as missing.

The unchanged property suite now passes both probes and the full behavior suite passes `155 passed` on two consecutive runs. Before the `1.3.0` fixes, those two failures were recorded as `TESTED AND FAILED`; they are now `TESTED AND PASSED`.

## Choices made without asking

1. The new package has its own frozen Pydantic models instead of extending core `AIEvent`/`EventType`, so locked event types and all existing files stay untouched. `step_type` and `Condition` use strings and small structured models rather than new core event types.
2. Status precedence is capability -> visibility -> answer/data gates -> signal-wins-over-unresolved.
3. `data_age` and `max_data_age` are non-negative numbers in the same unit (seconds); `>` is stale, `<=` is healthy. `TrustLevel` is an ordered `IntEnum` with `UNKNOWN=0`, `LOW=1`, `MEDIUM=2`, `HIGH=3`; profile minimum defaults to `MEDIUM`.
4. `ToolSpec.effect` defaults to `WRITE` per contract 7. `profile.poll_tools` names tools excluded from loop detection only.
5. Canonical order preserves producer `sequence` edges first and adds cross-producer `parent` edges only when they do not create a cycle (contract 3.6). Two steps with no path are `UNORDERED`; order-dependent rules return `NO_DATA` for that pair rather than inventing a tie-break order. Conflicting payloads for one `event_id` resolve to the smallest canonical `step_key` (contract 3.1 redelivery stored once). In 1.2.0 the chain segments break on missing or equal sequences, matching 1.1.0 edge-for-edge on 250 generated runs.
6. `continued_after_bad_result` suppresses on structured `ADMITTED` or abstention before or on the answer; `DENIED` and `UNKNOWN` keep the signal.
7. `redundant_tools` keeps the first reported successful tool as the anchor for every later different tool in the same `(parent, purpose_group)` that is ordered after it.
8. `RuleConfig` exposes `loop_minimum_calls` (default 3); `evaluate_run` accepts a `rules` mapping override for isolation testing without global monkey-patching. Custom registries retain the two-argument `RuleFn` signature; built-in rules take an optional third `OrderIndex` parameter.
9. `hesitation` counts and reports every observed kind; `reported_hesitation_kinds` now only determines `undeclared_kinds`, `profile_mismatch`, `unseen_kinds` and `declared_unobserved_kinds`.
10. `stop_reason` is reported in `details` and participates only in `agent_answered` (`AGENT_REFUSED` is not an answer); it never suppresses a definite signal in an answered run.
11. `used_weak_source`, `premature_answer` and `redundant_tools` evaluate every item and list `unresolved` items alongside signals instead of returning early `NO_DATA`.
12. `loop` signal details store canonical SHA-256 digests instead of raw arguments or results.

## Known blind spots

- No natural-language understanding: answer text is not an input field, so hedging, hallucination and overconfidence cannot be judged here (contract 10 keeps hallucination and overconfidence advisory until the judge is validated). Structured `ADMITTED`, `DENIED` and abstention events are the only admission signals.
- Conditions are limited to the seven `ConditionKind` values; richer agent conditions become `UNKNOWN` -> `NO_DATA`.
- No timestamps or real time are used; concurrent steps without a path in the parent/sequence graph are `UNORDERED`. Order-dependent rules treat uncertainty relative to the rule as unresolved/`NO_DATA`; the generated property tests verify both `continued_after_bad_result` and `premature_answer` after the `1.3.0` fixes.
- `source_ids`, `used_source_ids` and `data_age` must be emitted by the adapter; missing provenance becomes an `unresolved` item and yields `NO_DATA` unless another source signals.
- No baseline, error-rate measurement, multiple-testing correction or release-decision wiring (phase 6+). Signals are advisory; hesitation is descriptive.
- No run completeness (`last_sequence`) or envelope validation in this package (contract 4 / earlier phases).
- `loop` needs identical canonical arguments, result and error code; a loop that varies its result or error code evades it.
- `continued_after_bad_result` treats any later reported success in the same purpose group as recovery, even if it does not answer the failed question.
- `redundant_tools` needs real parents; `NOT_OBSERVABLE` is returned when parents are absent.
- `hesitation` sees only structured events; an agent that hesitates without emitting them yields `NO_FINDING` with `unseen_kinds` (or `NOT_OBSERVABLE` when nothing is declared).
- Conflicting payloads for one `event_id` are deduplicated deterministically rather than raising a `CONTRADICTORY` finding (contract 3.4 is outside this package).

## Verification

| Check | Command | Result | Label |
|---|---|---|---|
| 1.1.0 tests-first baseline (after adding review tests, before implementation) | `python -m pytest -q --tb=no -rs tests/monitoring/behavior/test_review_fixes.py tests/monitoring/behavior/test_rule_continued_after_bad_result.py` | `31 failed, 19 passed` (collection `ImportError` on `step_relation` resolved first) | TESTED AND PASSED (expected failure observed) |
| 1.2.0 tests-first baseline (after adding `test_defects_1_2_3.py`, `reference_order.py` and updated expectations, before implementation) | `python -m pytest -q --tb=line -rs tests/monitoring/behavior -k "not growth_1000_to_2000"` | `11 failed, 127 passed, 1 deselected` (version, `OrderIndex` import, premature-call cases, undeclared-hesitation cases, three changed expectations); baseline `continued_after_bad_result` `100/200/400` steps `0.3097s/1.2945s/4.8786s` | TESTED AND PASSED (expected failure observed) |
| Line-event growth test baseline before deliberate break | `python -m pytest -q --tb=short -rs tests/monitoring/behavior -k test_line_event_growth_250_to_1000_within_5x_for_every_rule` | `1 passed, 138 deselected in 2.71s`; per-rule 250→1000 line events `loop 97289→387144 (3.98x)`, `continued_after_bad_result 80246→321719 (4.01x)`, `premature_answer 77257→310125 (4.01x)`, `used_weak_source 43768→175363 (4.01x)`, `redundant_tools 44273→177284 (4.00x)`, `hesitation 44236→176581 (3.99x)` | TESTED AND PASSED |
| Deliberate-break proof (temporary nested loop over all steps in `rule_loop`) | added `for _ in steps: for _ in steps: pass` to `rule_loop`, ran `python -m pytest -q --tb=short -rs tests/monitoring/behavior -k test_line_event_growth_250_to_1000_within_5x_for_every_rule` | `1 failed, 138 deselected in 3.05s`: `AssertionError: behavior.loop: 222790 -> 2389145`, `assert 2389145 <= (5 * 222790)` (limit `1113950`); source restored byte-exactly, SHA-256 before and after `58E26317316F6CEEADCE1F9AE11D9A1FF8F02C0C5D57E641F8D7E9646210CDF8` | TESTED AND PASSED (break detected, restore exact) |
| Behavior tests, run 1 after line-event change (before adding `test_properties.py`) | `python -m pytest -q --tb=short -rs tests/monitoring/behavior` | `139 passed in 13.83s` | TESTED AND PASSED |
| Behavior tests, run 2 after line-event change (before adding `test_properties.py`) | `python -m pytest -q --tb=short -rs tests/monitoring/behavior` | `139 passed in 25.01s` | TESTED AND PASSED |
| Behavior tests, run 3 after line-event change (before adding `test_properties.py`) | `python -m pytest -q --tb=short -rs tests/monitoring/behavior` | `139 passed in 27.49s` | TESTED AND PASSED |
| Generated property tests, targeted development run after adding `test_properties.py` | `python -m pytest -q --tb=short -rs tests/monitoring/behavior/test_properties.py` | `2 failed, 9 passed in 6.19s`; failures `seed=75 behavior.continued_after_bad_result` (`SIGNAL`, 1 signal, `unresolved=[]`) and `seed=80 behavior.premature_answer` (`SIGNAL`, 1 signal, unordered unresolved) | TESTED AND FAILED |
| Behavior tests, run 1 after adding `test_properties.py` | `python -m pytest -q --tb=short -rs tests/monitoring/behavior` | `148 passed, 2 failed in 48.02s`; the same two concurrency failures (`seed=75`, `seed=80`), no other failures | TESTED AND FAILED |
| Behavior tests, run 2 after adding `test_properties.py` | `python -m pytest -q --tb=short -rs tests/monitoring/behavior` | `148 passed, 2 failed in 46.49s`; the same two concurrency failures (`seed=75`, `seed=80`), no other failures | TESTED AND FAILED |
| Smallest 2-step concurrency reproducers, diagnostics | Python `-` script using `test_properties`-equivalent builders and `reference_order.step_relation` | `continued_after_bad_result`: `UNORDERED` -> `SIGNAL` (1 signal, `unresolved=[]`); `premature_answer`: `UNORDERED` -> `SIGNAL` (1 signal, unresolved contains `a-search` unordered relative to `z-answer`) | TESTED AND FAILED |
| 1.3.0 targeted verification after source and regression-test changes | `python -m pytest -q --tb=short -rs tests/monitoring/behavior/test_rule_continued_after_bad_result.py tests/monitoring/behavior/test_rule_premature_answer.py tests/monitoring/behavior/test_properties.py` | `33 passed in 2.49s` | TESTED AND PASSED |
| Behavior tests, run 1 after `1.3.0` fixes | `python -m pytest -q --tb=short -rs tests/monitoring/behavior` | `155 passed in 22.53s` | TESTED AND PASSED |
| Behavior tests, run 2 after `1.3.0` fixes | `python -m pytest -q --tb=short -rs tests/monitoring/behavior` | `155 passed in 20.42s` | TESTED AND PASSED |
| All monitoring tests (before adding `test_properties.py`) | `python -m pytest -q --tb=short -rs tests/monitoring` | 230 passed in 77.67s | TESTED AND PASSED (not rerun after adding property tests) |
| Wheel import check (before adding `test_properties.py`) | `python -m tools.packaging.import_check` | 296 found, 296 imported, 0 failures, `RESULT: OK` | TESTED AND PASSED (not rerun after adding property tests) |
| Static lint on new files (before adding `test_properties.py`) | `python -m ruff check --isolated --select F,E9 src/ai_eval_platform/monitoring/behavior tests/monitoring/behavior` | All checks passed | TESTED AND PASSED (not rerun after adding property tests) |
| Prior clock-based timings above | `performance_run`/`median_seconds` (removed from `test_defects_1_2_3.py`) | historical measurements only; no longer asserted | INSPECTED ONLY |
| Deliberate-break mutation table above | one break at a time on 1.1.0, then byte-exact restore | 11 of 11 breaks caught by at least one test | TESTED AND PASSED |
| Full test suite | not run (explicitly excluded) | no result | NOT TESTED |
| PostgreSQL, Kafka, runtime wiring | no runtime code added by design | no result | NOT TESTED |
