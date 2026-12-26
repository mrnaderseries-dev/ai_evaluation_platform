# Phase 3B: run inputs and answering models

Date: 2026-12-25. Scope: the phase 3B brief (items 1 to 6, must-not-change, the failing-case path). This phase builds on `docs/reports/phase_3a_events_and_lifecycle.md` and on sections 4, 4.1 and 5 of `docs/contracts/agent_event_contract_v1.md`. Where the owner's decisions differ from the contract, the decisions apply. `docs/contracts` and `.github` were not edited. No migration was added: the new fields live in the existing JSON event payload. After the change, `ai-eval-platform-migrate --check` on a fresh database reports all 25 packaged migrations applied.

**Goal reached:** two models can now be told apart from stored events alone (`run_model_identity`), and every run a worker starts records what the agent received.

## 1. Files

New source:

| File | Content |
|---|---|
| `src/ai_eval_platform/evaluation/run_inputs.py` | `RunInputs.from_rows(agent_version, dataset_version)` reads `AgentVersion` / `DatasetVersion` without writing to them. `run_started_payload(...)` builds the full `run_started` payload. |
| `src/ai_eval_platform/evaluation/run_models.py` | Pure function `run_model_identity(events)` returning `RunModelIdentity(requested, answered, relation)`. `relation` is one of `ModelRelation` SAME / DIFFERENT / MIXED / UNKNOWN. |

Changed source:

| File | Change |
|---|---|
| `schemas/events/lifecycle_events.py` | Adds `INPUT_TEXT_DATA_CLASSES`, `RUN_SETTING_NAMES`, `RUN_INPUT_FIELDS`, `input_sha256` and `run_setting_value_is_recordable`. `RunStartedPayload` gains 13 optional fields (section 2). `RunCompletedPayload` gains optional `answering_models` and `unknown_fields`. Every new field defaults to `None`. |
| `evaluation/plan_executor.py` | Adds `AgentModelCall`. `AgentAnswer` gains `model_calls` and `stop_reason`. One `model_output` is written per reported call. Stop reasons are handled. `run_started` and `run_completed` are written with explicit nulls (`keep_payload=True`). The legacy path for `model_name` is unchanged. |
| `evaluation/engines/http_invoker.py` | Reads the optional `model_calls` and `stop_reason` fields. A value of the wrong type is `INVALID_OUTPUT`. |
| `evaluation/target_builder.py` | Token fields are summed over every named `model_output`. A field is `None` when any call does not report it. Reads `refused` from `run_completed`. |
| `evaluation/domain.py` | `EvaluationContext.refused: bool = False`. |
| `evaluation/result_mapper.py` | On a refused run, a measurement that would pass or has no verdict is stored as not measured (see the review fixes at the end). The first 3B version stored it as `passed=False` and kept the score. |

New tests, written before the code. The red run is recorded in section 6.

| File | Tests |
|---|---|
| `tests/ingestion/test_run_inputs_schema.py` | 30 |
| `tests/evaluation/test_run_model_identity.py` | 14 |
| `tests/evaluation/test_http_invoker_model_calls.py` | 30 |
| `tests/evaluation/test_target_builder_model_calls.py` | 12 |
| `tests/evaluation/test_run_inputs_lifecycle.py` | 27 |
| **Total** | **113** |

No existing test was changed, skipped or weakened. Three new tests were corrected during this phase, before the code they test was finished:

- **The schema allowlist test.** It refused any setting name containing `token`, which also refuses the legitimate `max_tokens`. It now refuses `key`, `secret`, `password`, `auth`, `credential` and `bearer` anywhere in a name, and any name ending in `token`.
- **The target-model test.** It first expected `ModelInfo is None` when calls report different models. That contradicted the existing test `tests/evaluation/test_target_builder.py::TestDeterminism::test_sequence_number_decides_final_model`, which pins the last reported model. The new test now expects the last reported model. MIXED is decided by `run_model_identity` instead (choice 13).
- **Two lifecycle tests.** One expected `run_completed` payload lacked the agent's `last_sequence` entry. One refusal test looked for an `exact_match` result in runs where it does not exist. Both were corrected.

## 2. Item 1: what `run_started` records

The worker always writes every field. A value it does not know is `null` and is named in `unknown_fields`, in a fixed order. Stored 1.1 events stay valid: a 3A-shaped payload validates and dumps unchanged under `exclude_none` (tests `test_a_3a_run_started_payload_is_still_valid_and_dumps_unchanged` and `test_a_3a_run_completed_payload_is_still_valid_and_dumps_unchanged`).

| Field | Source |
|---|---|
| `input_sha256` | SHA-256 of the question text encoded as UTF-8. |
| `input_text` | The question text, only under the data-class rule in section 3. |
| `input_data_class` | `DatasetVersion.metadata_json["data_class"]`, as declared (a non-empty string of at most 64 characters), otherwise `null`. |
| `evaluation_case_id` | `EvaluationCase.case_id` |
| `dataset_version_id` | `DatasetVersion.dataset_version_id` |
| `requested_model_name` | `AgentVersion.model_name` |
| `requested_model_version` | `AgentVersion.config["model_version"]` (a non-empty string) |
| `requested_model_provider` | `AgentVersion.model_provider` |
| `prompt_version` | `AgentVersion.prompt_version` |
| `code_hash` | `AgentVersion.code_hash` |
| `run_settings` | Allowlisted top-level keys of `AgentVersion.config` (below), otherwise `null`. |
| `tool_versions` | `AgentVersion.config["tool_versions"]` when it maps non-empty names to non-empty strings, otherwise `null`. |
| `unknown_fields` | Every `null` field among those above, in the order `input_data_class, evaluation_case_id, dataset_version_id, requested_model_name, requested_model_version, requested_model_provider, prompt_version, code_hash, run_settings, tool_versions`. |

**Settings allowlist** (`RUN_SETTING_NAMES`): `temperature`, `top_p`, `top_k`, `max_tokens`, `max_output_tokens`, `max_steps`, `step_limit`, `seed`, `frequency_penalty`, `presence_penalty`, `reasoning_effort`.

- A value is recorded only if it is a boolean, an integer, a finite float, or a non-empty string of at most 256 characters.
- Any other key of `config` is never copied: `api_key`, `base_url`, `headers` and every other name outside the list.
- The schema refuses a `run_settings` key outside the allowlist, so a producer cannot store one either.
- Test `test_no_secret_from_the_config_is_stored` puts `sk-do-not-store-0123456789` under `api_key` and asserts that it appears in no stored event.

**Schema rules:**

- `input_sha256` must be 64 lowercase hexadecimal characters.
- `input_text` requires `input_data_class` to be SYNTHETIC or PUBLIC, and requires `input_sha256` to equal the SHA-256 of `input_text`.
- Every name in `unknown_fields` must be one of the input fields, and that field must be `null`.
- Errors never repeat a name the producer sent (review fixes, defect 2).
- In `run_completed`, `unknown_fields` may only name `answering_models`, and `answering_models` must then be `null`.

## 3. Item 2: input text only for SYNTHETIC or PUBLIC

Before deciding, I checked whether dataset metadata enters any pinned hash.

- `datasets/lifecycle.compute_content_hash` hashes only the case rows, case metadata included. `DatasetVersion.metadata_json` is not part of it.
- `metadata_json` cannot change after finalization: `DatasetVersionRepository.update_metadata` raises `DatasetImmutableError`.
- `api_trigger` copies only named keys from it into `DatasetDescriptor`, and `data_class` is not one of them. So `data_class` enters no hash.
- Test `test_the_data_class_is_outside_the_dataset_content_hash` shows that two versions with the same cases and different `data_class` have the same content hash.
- No existing hash was changed.
- `AgentVersion` is read and never written, because `deployment/registry.artifact_content_hash` hashes it, config included.

**Rule:**

- `input_text` is stored only when `metadata_json["data_class"]` is exactly `SYNTHETIC` or `PUBLIC`.
- Otherwise only the hash is stored: no declaration, `CONFIDENTIAL`, lowercase `public`, or a non-string such as `7`. The tests cover each of these.

**Known limit:** `Run.input_text` still holds the full question for every data class, because the evaluators read it. The new rule restricts only the event payload. A confidential question is therefore still stored in the `runs` table.

## 4. Item 3: `model_calls`

`HttpAgentInvoker` reads an optional list `model_calls`.

**Each entry:**

- must be an object;
- `model` is required and must be a non-empty string;
- `version` and `provider` are a non-empty string or null;
- `input_tokens` and `output_tokens` are an integer of 0 or more (not a boolean) or null;
- `latency_ms` is a finite number of 0 or more (not a boolean) or null;
- extra keys are ignored.

**Errors:** a list that is not a list, an entry that is not an object, or any field of the wrong type is `INVALID_OUTPUT`. There are 16 wrong-type cases in `test_wrong_model_call_types_are_invalid_output`.

**What is written:**

- One `CLAIMED` `model_output` per call, in the reported order, with `output_id` `<run_id>:model_output:<n>` and `time_basis` `UNKNOWN`.
- If the agent reports no call, no `model_output` is written, and `run_completed` carries `"answering_models": null, "unknown_fields": ["answering_models"]`.
- The requested model is never copied into the answer. The invoker never reads a top-level `model` field (test `test_the_requested_model_is_never_copied_into_the_answer`).

## 5. Items 4, 5 and 6

**Item 4: stop reasons reported by the agent.**

- `AGENT_REFUSED`, with or without text, ends with `run_completed` with `stop_reason` `AGENT_REFUSED`, and the run is still evaluated.
- A refused run never counts as a pass. This was corrected after review: see "Review fixes", defect 1. `passed_cases` is 0 in all three refusal tests.
- `STEP_LIMIT` ends with `run_failed` with `stop_reason` `STEP_LIMIT`, and the evaluation run fails.
- Any other value is `INVALID_OUTPUT`: `COMPLETED`, `TIMEOUT`, `WORKER_LOST`, lowercase, empty, or a non-string.

**Item 5: readers of several `model_output` events.**

- `target_builder`: each token field is the sum over all named calls, and `None` if any call lacks it. In the test, two calls give 18 / 8 / 26. A single call keeps its values unchanged (40 / 12 and the same persisted `token_usage` dict).
- Latency: one `llm` phase per call, as before.
- `event_telemetry` was already per event.
- Readers checked with no change needed:
  - `release/evidence_validator.evaluation_result_digest` reads the result's `token_usage`, which is unchanged for one call;
  - `run_lifecycle` and the 3A completeness rules count events of any type.

**Item 6: model identity from events.**

`run_model_identity(events)` sorts its input with `storage.event_order.order_events` without changing it. It then works out:

- `requested`: from the `requested_model_*` fields of `run_started`;
- `answered`: the distinct `(model_id, model_version, provider)` of named `model_output` events, in the order first reported.

The relation is decided as follows:

| Case | Relation |
|---|---|
| Nothing answered | UNKNOWN |
| More than one distinct model answered (whether a model was requested or not) | MIXED |
| One answered, none requested | UNKNOWN |
| Names equal, and version and provider equal wherever both are known | SAME |
| Otherwise | DIFFERENT |

## 6. Verification

| Scenario | Command | Result | Label |
|---|---|---|---|
| Red run before any code | the five new files | 4 collection errors (`INPUT_TEXT_DATA_CLASSES`, `run_models`, `AgentModelCall` ×2 missing). In the target-builder file, which collected: 3 failed, 9 passed. | TESTED AND FAILED (expected) |
| New tests plus their neighbours, SQLite | 10 files: the new ones, `test_run_lifecycle`, `test_plan_executor`, `test_http_invoker*`, `test_target_builder` | 230 passed | TESTED AND PASSED |
| Affected directories, SQLite, `DATABASE_URL` unset | `tests/evaluation ingestion contract storage worker release policy deployment api datasets statistics orchestration cases pilot monitoring` + `test_semantics_enforcement.py` | 4950 passed, 23 skipped (PostgreSQL-only), 21 xfailed | TESTED AND PASSED, with one caveat: this run started before the last edit, which removed one docstring from `AgentModelCall`. The rerun below covers it. |
| Rerun after the final edit, SQLite | `test_plan_executor`, `test_http_invoker*`, `test_target_builder*`, `test_run_model_identity`, `test_run_inputs_schema`, `test_producer_ingestion`, `test_event_type_locking` | 303 passed (135 s) | TESTED AND PASSED |
| PostgreSQL, new disposable `postgres:17` container `p3b-pg` on 127.0.0.1:55439 | `tests/integration/test_postgres_{worker_crash,event_producers,sequence_conflict,completeness_cost,semantics_4_release,statistical_gate_evidence,release_deployment,pipeline,case_outcomes_and_registry}.py`, `test_api_postgres_intake.py`, `tests/worker`, `test_run_inputs_lifecycle.py`, `test_run_lifecycle.py` | 153 passed, 0 skipped, EXIT=0 (901 s) | TESTED AND PASSED |
| Migrations on the container | `ai-eval-platform-migrate` then `--check` | applied 25, then "all migrations applied" | TESTED AND PASSED |
| Import check | `python -m tools.packaging.import_check` | 297 modules found, 297 imported from the wheel, RESULT: OK | TESTED AND PASSED |
| Ruff F821 | `ruff check --isolated --select F821 --exclude src/ai_eval_platform/scratchpad src tests tools` | All checks passed | TESTED AND PASSED |
| Ruff F401/F841/F811 on changed files | same with `--select F401,F841,F811` | No finding in the new source modules. The test findings are pytest fixture imports, the same pattern `test_run_lifecycle.py` already uses. One pre-existing unused import: `EvaluationStatus` in `plan_executor.py`, which this phase did not touch. | INSPECTED ONLY |
| Cleanup | `docker rm -f p3b-pg`, secret directory deleted, password scan over logs, task output, `docs`, `src`, `tests` | 0 password hits; only `aidledger-c1-db-1` and `aidledger-t4-pg` remain, both untouched | TESTED AND PASSED |
| Full suite | not run, as the brief says (GitHub CI runs it) | n/a | NOT TESTED |

**Mutations.** Each was applied in the test process by `mutate3b.py` in the session scratchpad, so no source file changed and nothing needed restoring:

| Item | Mutation | Tests run | Result |
|---|---|---|---|
| 1 | Drop `requested_model_name` from `run_started` (and from `unknown_fields`) | `-k "records_what_the_agent_received or not_known_is_null"` | 2 failed |
| 2 | Also store text for `CONFIDENTIAL`, `public` and no declaration | `-k otherwise_only_the_hash` | 4 failed |
| 3 | Invoker ignores `model_calls` | `-k "reported_order or wrong_model_call_types"` | 17 failed |
| 4 | Ignore refusal in `measurement_to_result` and accept any stop reason | `-k "refusal or step_limit"` | 4 failed, 2 passed |
| 5 | Last call's tokens instead of the sum | `test_target_builder_model_calls.py` | 2 failed, 10 passed |
| 6 | `ModelRef.matches` always true | `test_run_model_identity.py` | 3 failed, 11 passed |

## 7. Must not change, with proofs

| Must not change | Proof | Label |
|---|---|---|
| 2.0.0, 3.0.0 and 4.0.0 decisions and hashes | Golden and semantics tests run unchanged in the SQLite directory run and passed: `tests/policy/test_decision_semantics_2_golden.py`, `tests/policy/golden`, `test_decision_semantics_4_{catalog,engine,registry_proof,release}.py`, `tests/release/test_release_route_semantics_{3,4}.py`, `tests/deployment/test_deployment_semantics_{3,4}.py`. On PostgreSQL: `test_postgres_semantics_4_release.py` and `test_postgres_statistical_gate_evidence.py`. | TESTED AND PASSED |
| Metric values for agents that send none of the new fields | `test_metric_inputs_of_an_agent_without_new_fields_equal_the_3a_inputs`: the target and every evaluator output equal those built from 3A-shaped events. The single-call token test keeps the persisted `token_usage` dict. All existing evaluation tests pass. | TESTED AND PASSED |
| 3A ingestion rules | `tests/ingestion` (`test_producer_ingestion.py`, 57 tests) and `tests/storage` pass unchanged. 3A payloads dump unchanged. The new fields default to `None`, so `exclude_none` ingestion stores the same shape. `model_output` gained no field. On PostgreSQL: `test_postgres_event_producers`, `test_postgres_sequence_conflict` and `test_postgres_completeness_cost` pass. | TESTED AND PASSED |
| Event types locked | No event type added. `tests/contract/test_event_type_locking.py` is unchanged and passes. | TESTED AND PASSED |
| No migration | none added; 25 migrations before and after | INSPECTED ONLY |

## 8. Choices made without asking

1. **The "exact input"** is the question text the invoker sends. The hash covers its UTF-8 bytes, not the JSON request body, which also carries agent ids.
2. **Run settings** come only from top-level keys of `AgentVersion.config`, filtered by the allowlist in section 2. Nested config is not searched.
3. **The requested model version** comes from `config["model_version"]`, because `AgentVersion` has no column for it.
4. **Tool versions** come from `config["tool_versions"]`. If any entry is malformed, the whole value is unknown rather than partly kept.
5. **The declared `data_class` is recorded as given**, as long as it is a non-empty string of at most 64 characters. Text is stored only for an exact, case-sensitive `SYNTHETIC` or `PUBLIC`.
6. **An agent that reports `COMPLETED`** is `INVALID_OUTPUT`. Only `AGENT_REFUSED` and `STEP_LIMIT` may be reported, and `COMPLETED` belongs to the platform.
7. **A refusal is never a measurement of an answer.** Superseded by the review fixes: a refused measurement that would pass or has no verdict is now not measured. No opt-in criterion was added that would let a refusal pass, so "never a pass by default" currently means "never a pass".
8. **The legacy `AgentAnswer.model_name` path is kept** unchanged for custom invokers, so their metric values stay the same.
9. **`model_calls` take precedence:** when an answer carries both, only the calls are written.
10. **The `answering_models` marker** is written only when no model is known. Otherwise `run_completed` stays exactly as in 3A.
11. **`model_output` received no `unknown_fields`**, because that would change the stored shape of ingested `model_output` events.
12. **Model identity compares the full reference**, name plus version plus provider. Two calls to the same name with different versions are MIXED.
13. **The evaluation target model** (`EvaluationContext.model`) stays the last reported model, as the existing determinism test pins. Telling models apart is the job of `run_model_identity`, not of this field.
14. **The worker stores `run_started` and `run_completed` with `keep_payload=True`**, so the explicit nulls are visible in storage.

## 9. Known limits

- `Run.input_text` holds the full input for every data class (section 3).
- The latency evaluator keys `phase_data` by phase name, so several `llm` phases keep only the last one in the stored metadata. `tool_call` phases have the same pre-existing behaviour. Changing this would change stored metric metadata, so it was reported and not changed.
- A dataset version's `data_class` cannot change after finalization. A version declared nothing before this phase stays hash-only until a new version is created.
- Calls reported through `model_calls` carry no timestamps, so their `model_output` events have `time_basis` `UNKNOWN`.

## 10. Report only: one failing case fails the whole evaluation run

Nothing on this path was changed.

**The path:**

1. **One case fails.** In `PlanExecutor._evaluate_pair` (`evaluation/plan_executor.py`), cases run in a loop. Any exception from `_invoke_and_record` for one case ends the loop: an agent timeout, an HTTP error, `INVALID_OUTPUT`, `STEP_LIMIT`, or a refused stop reason. An exception from `service.evaluate_run` (an evaluator error) does the same. `_invoke_and_record` first writes `run_failed` for that run.
2. **The evaluation run is failed.** The `except Exception` block calls `service.fail_evaluation_run(evaluation_run_id)` and re-raises. `fail_evaluation_run` → `_finalize_evaluation_run(status="failed")` summarizes only the results stored so far. The remaining cases of that dataset version are never invoked.
3. **The execution stops.** The exception leaves `_run`, so the remaining (agent version × dataset version) pairs are not evaluated either, and `execute` / `resume` raise.
4. **The release service marks it failed.** `ReleaseEvaluationService.execute_plan` and `resume_execution` (`release/service.py`) catch the error and call `_mark_execution_failed`. That sets the `plan_executions` row to `failed` with the error type and message, sets the plan to `PLAN_STATUS_FAILED`, and raises `ReleaseExecutionError`. No evidence bundle and no release decision is produced.
5. **The worker retries.** `ApiTriggerService.execute` (`orchestration/api_trigger.py`) delegates to `resume_execution`. In `EvaluationWorker._attempt_job` (`worker/evaluation_worker.py`), the exception is caught and passed to `_record_failure`. That increments `attempt_count` and sets `retry_pending` with a delay while `attempt_count < max_attempts`, and `failed` after that.
6. **On retry**, `resume_execution` keeps only evaluation runs that are completed (`_resumable_run_ids`). The failed evaluation run is evaluated again from its first case, and the agent is called again for every case of that dataset version.

**What depends on it:**

- **The release decision.** An execution with a single failing case never reaches `_complete_execution`, so no evidence bundle is written, no statistical comparison or policy gate runs, and no decision is made. This holds under 2.0.0, 3.0.0 and 4.0.0 alike.
- **The job status** in `plan_executions`, the retry counter and the worker metrics `record_job_retry` / `record_job_failure`.
- **The plan status** (`PLAN_STATUS_FAILED`).
- **Evaluation run metrics and case counts**, which reflect only the cases before the failure.
- **Repeated agent calls:** every retry calls the agent again for every case of the failed dataset version.

## Addendum: rerun after the final edit

The focused rerun after the docstring removal: 303 passed in 135.36 s (TESTED AND PASSED). The PostgreSQL run (153 passed) also started after that edit, and it includes `test_run_inputs_lifecycle.py` and `test_run_lifecycle.py`.

## Review fixes (2026-12-26)

The 3B review accepted the phase except for two defects. Only those two were fixed, with tests first. No Git, no code comments, no migration, no test weakened. The policy engine is unchanged.

### Defect 1: a refused run could still improve a release

**Cause.** The first 3B version stored a refused pass as `passed=False` but kept `score` and `status` `success`. Every score reader counts a `success` row by its score:

- `policy/engine.py`, the threshold on `mean_score`;
- `statistics/comparison.py`, `_extract_scores` and `_pairing_map`;
- `statistics/evaluation.py`;
- `evaluation/service.py` `_summarize`, which builds `mean_score`;
- `release/service.py` `_metric_measurements`, via `_measurement_is_usable` and `_metric_value`;
- `orchestration/stages.py`, `scored_count`.

All of them filter on `measurement_status(row.metrics) is EvaluationStatus.SUCCESS`. Under 4.0.0 the old row also became a low-risk trusted FAIL, which 4.0.0 only records. The red run below shows that this candidate was ALLOWED.

**Fix** (`evaluation/result_mapper.py`, `evaluation/failures.py`):

- On a refused run (`EvaluationContext.refused`), a measurement that would pass (`passed is True`) or has no verdict (`passed is None`) is stored as not measured:
  - `metrics.status` is `unavailable`, with no score, `value` `null` and `passed` `null`;
  - `metrics.failure_kind` is `agent_refused`, a new `MeasurementFailureKind.AGENT_REFUSED`;
  - `failure_category` is `AGENT_REFUSED`;
  - the feedback names `AGENT_REFUSED`;
  - the evaluator's metadata is dropped.
- Because every reader above keys on the stored status, the row leaves every mean, pass count and paired comparison, and it counts as unmeasured. No reader needed a change.
- A failing measurement (`passed is False`) and an `error` measurement are stored exactly as without a refusal (choice 15).
- Without a refusal, nothing changes (test `test_without_a_refusal_every_measurement_is_stored_as_measured`).
- The new failure kind appears in `failure_kind_counts` only when a refusal happens. No pinned catalog or hash enumerates the failure kinds; only `FAILURE_KIND_COUNT_KEYS` in `policy/engine.py` derives from the enum, and the 2.0.0 golden file holds only `missing`, `timeout` and `unknown`.

**End-to-end setup.** The release is run end to end (`EvaluationPlanExecutor` → `ReleaseEvaluationService` → decision) over 100 cases. The candidate refuses case 1 with the text that matches its expected answer (`"2"`), and every other answer is correct.

**Outcome** (from a probe in the session scratchpad, not a repository test):

| Semantics | Default rules | Lowered minimums |
|---|---|---|
| 2.0.0 | BLOCKED, `pass_rate_regression` | BLOCKED, `pass_rate_regression` |
| 3.0.0 | INCONCLUSIVE, `metric_comparison_unmeasurable` | INCONCLUSIVE, `metric_comparison_unmeasurable` |
| 4.0.0 | INCONCLUSIVE, `metric_comparison_unmeasurable` | INCONCLUSIVE, `metric_comparison_unmeasurable` |

"Lowered minimums" means:

- `min_measurement_success_ratio=0.99` and `min_case_measurement_coverage=0.99` for 2.0.0 and 3.0.0;
- `min_resolved_coverage_low=0.9` for 4.0.0, tried alone and again with the two 0.99 minimums added.

**Partial coverage.** No probed setting lets the candidate through, so this is not a case to stop on. Under 4.0.0 with `low=0.9`, the refused case's outcome row is `INCONCLUSIVE`, never `PASS` (test `test_under_4_0_0_a_refused_case_is_never_a_resolved_pass_even_with_partial_coverage`). A coverage minimum low enough to tolerate an unresolved case therefore treats the refusal as missing evidence, not as a pass. In this setup the paired metric comparison still makes the decision INCONCLUSIVE.

### Defect 2: contract errors printed names sent by the producer

**Cause.**

- The `run_settings` and `unknown_fields` validators put the received name into the contract error.
- A third route had the same effect: a non-string `tool_versions` value produced the Pydantic location `payload.tool_versions.<name>`.
- `EventValidator._summarize_errors` copies both the contract message and the location into the validation failure, and `DeadLetterQueue.build_record` puts that text into `failure.message`.

**Fix** (`schemas/events/lifecycle_events.py`):

- `run_settings` errors list the allowlist and give a count: "it holds N setting name(s) outside that allowlist" and "N value(s) are not".
- `unknown_fields` errors list the allowed field names and give a count: "N name(s) outside that list" and "N listed field(s) have a value". The same holds for `run_completed`, where `answering_models` is the only allowed name.
- `tool_versions` is checked before type validation, so no location carries a key. The error gives a count of malformed entries.

**Not changed.** These were already in place before 3B, and changing them would change 3A ingestion:

- an unknown payload key is still reported by its location (`extra_forbidden`);
- the DLQ still keeps the raw payload in base64 for replay, so a secret a producer sends is in the DLQ record's raw bytes by design;
- the fix covers the failure message only.

### Files and tests

**Changed source:**

- `evaluation/result_mapper.py`
- `evaluation/failures.py` (adds `AGENT_REFUSED`)
- `schemas/events/lifecycle_events.py`

**New tests:**

| File | Tests |
|---|---|
| `tests/evaluation/test_refusal_unmeasured.py` | 11 |
| `tests/ingestion/test_run_inputs_error_names.py` | 10 (secret names `sk-live-…` and `Bearer …`, checked in the validator message and in the DLQ `failure.message`) |
| `tests/release/test_refusal_release.py` | 7 (2.0.0, 3.0.0 and 4.0.0 refused and answered, plus 4.0.0 partial coverage) |
| `tests/integration/test_postgres_refusal_release.py` | 3 (the refused release on PostgreSQL under 2.0.0, 3.0.0 and 4.0.0) |
| **Total** | **31** |

**3B tests changed** because the owner's ruling inverts what they asserted:

- `test_a_refusal_whose_text_matches_the_answer_keeps_its_score_but_fails` is replaced by `test_a_refusal_whose_text_matches_the_answer_is_not_measured`. It asserts `unavailable`, no score, `agent_refused`, no passed case, at least one unmeasured row, and a mean of `0.0` or none. The other refused question fails, and its kept score of 0.0 stays in the mean by the "a failing measurement stays as it is" rule.
- `test_a_refusal_is_completed_evaluated_and_never_a_pass` additionally asserts that no non-failing refused row is `success` or has a score.
- `test_a_setting_outside_the_allowlist_is_refused` and `test_an_unknown_field_must_be_null` asserted that the received name was in the message. They now assert it is absent and that a count is given.

The two rewritten lifecycle assertions were not run against the old code. The red proof for defect 1 is the release and mapper tests below.

### Verification

| Scenario | Result | Label |
|---|---|---|
| Red run, new mapper and error-name tests, before the fix | 13 failed, 8 passed. The mapper tests saw `success` and the missing `agent_refused`; the error-name tests saw the secret in the message, including `payload.tool_versions.sk-…: string_type`. | TESTED AND FAILED (expected) |
| Red run, `test_refusal_release.py`, before the fix | 4 failed, 3 passed. 4.0.0 was ALLOWED. 2.0.0 and 3.0.0 kept score 1.0 on the refused row. The 4.0.0 partial-coverage case row was `FAIL`. | TESTED AND FAILED (expected) |
| Green, `test_refusal_release.py` | 7 passed | TESTED AND PASSED |
| Probe of default and lowered minimums under 2.0.0, 3.0.0 and 4.0.0 | 7 passed, outcomes in the table above | TESTED AND PASSED (scratchpad probe, not a repository test) |
| Affected SQLite directories, `DATABASE_URL` unset (same set as section 6) | 1 failed, 4977 passed, 23 skipped (PostgreSQL-only), 21 xfailed. The failure was the wrong `mean_score is None` assertion in the rewritten lifecycle test. | TESTED AND FAILED |
| After correcting that assertion: `test_run_inputs_lifecycle.py`, `test_refusal_unmeasured.py`, `test_result_mapper.py`, `test_run_inputs_schema.py`, `test_run_inputs_error_names.py` | 99 passed | TESTED AND PASSED |
| PostgreSQL, new disposable `postgres:17` container `p3b-fix-pg` on 127.0.0.1:55441 | `test_postgres_{event_producers,sequence_conflict,pipeline,semantics_4_release,statistical_gate_evidence,release_deployment,case_outcomes_and_registry,worker_crash}.py`, `test_api_postgres_intake.py` and `tests/worker`: 103 passed, 0 skipped. Then `test_postgres_refusal_release.py`: 3 passed. | TESTED AND PASSED |
| Import check | 297 of 297 modules imported, RESULT: OK | TESTED AND PASSED |
| Ruff F821 over `src tests tools`; F401/F841 on the changed and new files | All checks passed | TESTED AND PASSED |
| Cleanup | container removed, secret directory deleted, 0 password hits over logs, task output, scratchpad, `docs`, `src` and `tests`. Only `aidledger-c1-db-1` and `aidledger-t4-pg` remain, untouched. | TESTED AND PASSED |
| Full suite | not run, as instructed | NOT TESTED |

After the corrected assertion, the full set of affected SQLite directories was not rerun. Only the test files listed in that row were.

### Choices made without asking

15. **An `error` measurement on a refused run stays as it is.** It is already not a success, so no reader counts it, and turning it into `unavailable` would hide an evaluator fault behind the refusal. An `unavailable` measurement on a refused run is relabelled `agent_refused`, because the refusal is why nothing was measured.
16. **The refusal becomes a new failure kind**, `agent_refused`, rather than `missing`. `failure_kind_counts` then say why the row is unmeasured. The kind appears only on refused runs.
17. **The evaluator metadata of a refused, unmeasured row is dropped**, so no verdict detail survives on a row that is not a measurement.
18. **`tool_versions` errors also no longer carry the name.** The brief named `run_settings` and `unknown_fields`; the `tool_versions` location leak is the same defect, so it is fixed the same way.
