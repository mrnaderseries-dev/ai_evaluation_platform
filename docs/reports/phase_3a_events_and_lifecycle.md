# Phase 3A: event producers and the run lifecycle

Date: 2026-12-25. Scope: `docs/contracts/next_stage_plan.md` phase 3A, against `docs/contracts/agent_event_contract_v1.md` sections 2 to 5.

## Summary

- Every event can say who produced it (`producer_id`) and on what basis (`evidence_basis`: `OBSERVED` or `CLAIMED`). Schema 1.1 requires both. Schema 1.0 events are still accepted and are read as the reserved producer `legacy`.
- Migration 0024 removes `uq_event_run_sequence`. Conflicting events are kept, and the run is marked `CONTRADICTORY`.
- The platform allocates each producer's numbers under a lock on the run row. The race is proved on PostgreSQL: without the lock two sessions get `[1, 1]`, with it they get distinct numbers.
- The same `event_id` with different content is dead-lettered with code `EVENT_ID_CONFLICT`. Identical content is still accepted as a redelivery.
- Every reader that ordered by `sequence_number` alone now uses the order from contract section 3.
- The evaluation worker writes a full lifecycle for every agent call:
  - `run_started` is committed before the agent is called.
  - A successful call writes the agent steps (`CLAIMED`), `answer_generated` and `run_completed`.
  - Any failure writes `run_failed` with a stop reason and a safe error type.
  - A takeover of a lapsed lease closes the lost worker's open runs with `WORKER_LOST`, exactly once.
- Release decisions and metric inputs are unchanged.
- Completeness-based release gating (contract section 4, "What completeness allows") is **not** implemented, because it would change release decisions. See Blocked.
- After review, two defects were fixed (see "Review fixes"): a true redelivery no longer gets a false `EVENT_ID_CONFLICT`, and completeness no longer reads every event of the run on each insert before the final event.

## Part 1: storage and ingestion

### 1. Migration 0024 (`src/ai_eval_platform/migrations/0024_event_producers.sql`)

- `events` gets `producer_id VARCHAR(128)`, `evidence_basis VARCHAR(16)`, `trace_id VARCHAR(128)` and `session_id VARCHAR(128)`. All are nullable, with no default and no backfill.
- `ck_events_evidence_basis` allows NULL, `OBSERVED` or `CLAIMED`.
- `uq_event_run_sequence` is dropped. `ix_events_run_producer_sequence (run_id, producer_id, sequence_number)` is created as a non-unique index.
- `runs.completeness VARCHAR(16)` is added. `ck_runs_completeness` allows NULL, `COMPLETE`, `INCOMPLETE`, `CONTRADICTORY` or `UNKNOWN`.
- The migration is transactional. Earlier migrations are unchanged.
- `expectations.json` has a 0024 entry with its checksum, its objects and a new `"retires"` list naming `constraint events.uq_event_run_sequence` and `index uq_event_run_sequence`.
- The manifest checker (`migrations/expectations.py`) understands `retires`:
  - a retired object that is still present is a mismatch: "still present (retired by 0024)";
  - unknown entry keys are refused.
- `runner.verify()` stops expecting an object that a later applied migration retired.

### 2. Event schema 1.1 (`schemas/events/common.py` and the payload modules)

- From schema 1.1, `producer_id` (1–128 characters) and `evidence_basis` are required. `trace_id` and `session_id` are optional.
- `legacy` is refused as a 1.1 producer name.
- Schema 1.0 events are accepted with or without a producer.
- Contract section 5 fields for 1.1:
  - `tool_completed` must carry `success`, `error_code` and `latency_ms`. A null value counts only if its name is listed in `unknown_fields`. `error_code` may be null without being listed when `success` is true.
  - `context_assembled` must carry `token_count`. `resource_count` must equal the number of listed resources. Each resource's `resource_type` is either known or declared unknown.
- `unknown_fields` may not name a field that has a value.
- Every step payload accepts `time_basis: "UNKNOWN"`, through the new `EventPayload` base class.
  - Without this, ingestion dropped the key: payloads are dumped with `exclude_none`, and the unknown key was ignored.
  - The contract defines `UNKNOWN` as the only value, so no other value is accepted.
- Contract errors carry a readable message (`event_contract: ...`) in the DLQ text. Input values are never included.
- An unsupported `schema_version` is still reported as `UNSUPPORTED_SCHEMA_VERSION`, not as a contract error.

### 3. Allocation under a lock (`storage/repositories.py`)

- `insert_from_envelope` first calls `lock_run`, which runs `SELECT ... FOR NO KEY UPDATE` on the run row. It then allocates `max()+1` for that run and producer, inserts, and recomputes completeness.
- A NULL producer is its own (legacy) sequence.
- SQLite ignores the lock clause; it serialises writers by itself.
- Proof on PostgreSQL (`tests/integration/test_postgres_event_producers.py`):
  - With `lock_run` replaced by a no-op and both sessions released by a barrier, they receive `[1, 1]`. This shows the race is real.
  - With the lock, 8 threads × 5 events receive exactly 1..40.
  - Two producers writing concurrently each receive 1..12.

### 4. Contradiction and completeness (`storage/completeness.py`)

- Same producer, same number, different `event_id`: both rows are stored and `runs.completeness = CONTRADICTORY`. This was proved concurrently on PostgreSQL too.
- Two producers using one number: both rows are stored, with no contradiction.
- Completeness is a pure function of the stored events (`compute_completeness`). `EventRepository.update_completeness` keeps `runs.completeness` equal to it after every insert without reading the whole run before the final event (see "Review fixes"). Delivery order cannot change it: every order of the test runs gives the same value as `compute_completeness`.
- Precedence is `CONTRADICTORY > INCOMPLETE > UNKNOWN > COMPLETE`.
- `CONTRADICTORY` also covers:
  - a `tool_completed` without its `tool_called`;
  - more than one final event;
  - a number above `last_sequence`.
- A run with no final event and no contradiction has completeness `NULL`.

### 5. Identity (`storage/event_identity.py`, `ingestion/delivery_classifier.py`)

- A stored `event_id` is compared with the redelivered one on:
  - type;
  - timestamp (in UTC), only when the producer supplied `timestamp`;
  - producer;
  - basis;
  - run;
  - payload, key by key; a key missing on one side equals the declared default of that event type's payload model, and a key the model does not declare is a difference;
  - parent, correlation and step;
  - the sequence number, only when the producer supplied it.
- Any difference raises `EventIdentityConflictError`, which names the id and the field names. The classifier turns it into DLQ code `EVENT_ID_CONFLICT`.
- An identical redelivery is still `ACCEPT`, stored once. This includes a redelivery whose number the platform allocated.

### 6. Readers that ordered by `sequence_number` alone

All of these now use `storage/event_order.order_events`:

- order inside a producer is by sequence number;
- order across producers follows `parent_event_id`;
- otherwise the result is explicitly unordered (`EventOrder.unordered_event_ids`);
- the tie-break is deterministic: producer, number, time, id.

| Reader | Before | After |
|---|---|---|
| `EventRepository.list_for_run` (and its paging) | `ORDER BY sequence_number` in SQL, then offset/limit | loads the run's events, orders them, then slices |
| `EventRepository.list_children`, `list_by_correlation` | ordered by number | `order_events` |
| `AgentBehaviorEventRepository`, `ContextEventRepository`, `ExecutionEventRepository` `.list_for_run` | joined `Event`, ordered by number | ordered by `order_events` over the joined events |
| `evaluation/target_builder.py` `build` | sorted by number | `order_events(events).events`. An event without a number still sorts last, as before |
| `monitoring_integration.build_run_records` and its measurement sort | number | contract position (`ConfidenceMeasurement.position`), with number and id as tie-breaks |
| `api/runs.py` `GET /runs/{id}/observations` | `ORDER BY EventObservation.sequence_number` | outer join to `events` for the producer; source events ordered by `order_events`; observations of one event ordered by id; then offset/limit. An observation without an `events` row is treated as legacy |
| `Run.events` relationship | `order_by=sequence_number` | `(coalesce(producer_id, ''), sequence_number, event_id)`. No caller in `src` uses it for order |

One `order_by(sequence_number)` remains: `run_lifecycle._last_worker_event_id`. It stays inside one producer, which section 3 allows. A repository-wide grep found no other ordering by number.

## Part 2: the worker lifecycle

### 7. Lifecycle events (`schemas/events/lifecycle_events.py`)

- `run_started`, `run_completed` and `run_failed` are new locked event types, so there are now 29 (`test_event_type_locking.py`).
- They require schema 1.1 and have strict payloads.
- `stop_reason` is the closed list `COMPLETED, STEP_LIMIT, TIMEOUT, AGENT_ERROR, AGENT_REFUSED, INVALID_OUTPUT, CANCELLED, WORKER_LOST`.
  - `run_completed` takes only `COMPLETED` or `AGENT_REFUSED`; `run_failed` takes the others.
- `run_failed.error_type` must look like a class name (at most 128 characters). Extra keys such as `message` are refused.
- Final events carry an optional `last_sequence` per producer.
- They are routed through the existing `EXECUTION` route.

### 8. `evaluation/plan_executor.py`

The old `_record_run` / `_events` is replaced by `_invoke_and_record`, `_start_run`, `_finish_run` and `_fail_run`, with helpers in the new `evaluation/run_lifecycle.py`.

**Start (its own transaction, committed before the agent is called).**

- The `Run` row is created with status `running` and the measured `started_at`. Tenant, `input_text` and `metadata_json` are as before.
- `run_started` is written by producer `worker`, `OBSERVED`, sequence 1, id `<run_id>:started`.

**Success (one transaction).**

1. The run row is locked and its status re-checked.
2. Agent steps are written under producer `agent:<agent_id>`, `CLAIMED`, sequence 1..m. The first step's parent is `run_started`.
3. `answer_generated` is written by `worker`, `OBSERVED`, at the measured return time. Its parent is the last agent step.
4. The run is updated: `final_answer`, `duration_ms` (still `answer.latency_ms`), `completed`, and the measured `completed_at`.
5. `run_completed` is written with `last_sequence {worker: n, agent:<id>: m}` and id `<run_id>:final`.

The resulting completeness is `COMPLETE`, and the order of the run is total.

**Failure.**

- The run is marked `failed`, with `error_type` set to the class name; `error_message` stays NULL.
- `run_failed` gets the stop reason, the safe `error_type` and `last_sequence {worker: n}`. The raw message is never written.
- The original exception is re-raised unchanged, so the evaluation run fails exactly as before.
- If recording the failure itself fails, that is logged with the error type only, and the original exception still propagates.

### 9. Takeover (`worker/evaluation_worker.py`, `evaluation/run_lifecycle.close_lost_runs`)

- `claim_jobs` now records `last_claim_reclaimed_ids`: rows that were `running` with a lapsed lease.
- In the same claim transaction, while those execution rows are still locked, the worker closes every `running` run whose `metadata.evaluation_execution_id` is a reclaimed execution:
  - status `failed`;
  - `run_failed` with stop reason `WORKER_LOST` and no `last_sequence`, so completeness is `UNKNOWN`;
  - parent is the run's last worker event.
- Exactly once:
  - the run row is locked and its status re-checked before writing;
  - the final event has the fixed id `<run_id>:final`, so the primary key refuses a second, different final event;
  - a worker that answers after its run was taken over finds the run closed, discards the answer and raises `EvaluationExecutionError`. That run's evaluation run fails.
- Runs left alone:
  - a run owned by a live lease (its execution is not claimable);
  - runs of a pending job;
  - finished runs.

### 10. Worker events pass the ingestion validator

- Every event the worker writes is built as an envelope, serialised and passed through `EventValidator`, the same validator ingestion uses.
- A test re-validates every stored worker-path event.
- Required fields are real or declared unknown:
  - **Tool success and error code:** taken from the agent when it reports them. `HttpAgentInvoker` now reads optional `success` (boolean) and `error_code` (non-empty string), and refuses wrong types as `INVALID_OUTPUT`. Without them the value is `null` and listed in `unknown_fields`; nothing is derived from an error message.
  - **Latency:** reported, or declared unknown.
  - **Resource count:** `len(resources)`. Token count and resource types are not known to the worker, so they are declared unknown.
- An agent step that breaks the contract (for example an empty model name) fails the run as `INVALID_OUTPUT`, and none of its steps are stored.

### 11. Bases and times

- The worker's own events are `OBSERVED`; agent steps are `CLAIMED`.
- `run_started`, `answer_generated`, `run_completed` and `run_failed` carry measured clock times.
- Agent steps carry `payload.time_basis = "UNKNOWN"`. Their timestamp is the run start, which is a lower bound and not the end time.

### 12. `last_sequence` and completeness

- Final events written by the executor carry `last_sequence` for every producer they wrote.
- A takeover cannot know what the lost worker held, so it reports none, which gives `UNKNOWN`.

### Stop reasons, as implemented

| Cause | Stop reason |
|---|---|
| `HttpAgentInvoker` timeout (both paths) | `TIMEOUT` |
| HTTP error after retries, unreachable agent | `AGENT_ERROR` |
| Non-JSON body, non-object JSON, malformed `tool_calls`, `citations` or `context_*` | `INVALID_OUTPUT` |
| Agent steps that fail the event contract | `INVALID_OUTPUT` |
| Any other `TimeoutError` | `TIMEOUT` |
| `KeyboardInterrupt` / `SystemExit` (any non-`Exception`) | `CANCELLED` (still re-raised) |
| A platform failure after the agent answered (for example a database error while recording) | `WORKER_LOST` |
| Any other exception from the agent call, including `EvaluationExecutionError` without a reason | `AGENT_ERROR` |
| Takeover of a lapsed lease | `WORKER_LOST` |

- `EvaluationExecutionError` keeps its exact class. The worker and release service record `type(error).__name__`, so subclasses would have changed persisted values. It gains an optional `stop_reason` keyword instead.
- `STEP_LIMIT` and `AGENT_REFUSED` are never emitted: the agent transport gives no signal for either, and the brief forbids inventing one.

## What must not change

| Item | Evidence | Label |
|---|---|---|
| Release decisions and hashes under 2.0.0, 3.0.0 and 4.0.0 | No release, policy or statistics code was changed. The whole release, policy, statistics and semantics suites pass without and with PostgreSQL, including `test_postgres_semantics_4_release.py` and `test_postgres_statistical_gate_evidence.py`, whose only edit is the latest-migration pin | TESTED AND PASSED |
| Metric values for existing cases | `test_the_lifecycle_leaves_every_metric_input_unchanged`: the target built from the new events equals the target built from the old single-producer events, and every default evaluator returns equal measurements. Existing executor, target-builder and evaluator suites pass unchanged | TESTED AND PASSED |
| Lease fencing | `tests/worker/test_lease_fencing.py` and `test_job_claim_postgres.py` pass unchanged; the claim only records reclaimed ids | TESTED AND PASSED |
| Trace propagation | Trace tests pass unchanged. Worker events now also copy the active trace id into `events.trace_id`; the propagation path itself is untouched | TESTED AND PASSED |
| Base signals (phase 3C) | The projector and signal derivation are untouched. New runs now also project the lifecycle events into observations and base signals, as every stored event already did. Release reads signals only through component `output_signal_ids` | INSPECTED ONLY (the logic is unchanged; the extra rows were not judged against a 3C design) |

## Files

**New source:**
- `migrations/0024_event_producers.sql`
- `schemas/events/lifecycle_events.py`
- `storage/event_order.py`
- `storage/completeness.py`
- `storage/event_identity.py`
- `evaluation/run_lifecycle.py`

**Changed source:**
- `migrations/expectations.json`, `migrations/expectations.py`, `migrations/runner.py`
- `storage/models.py`, `storage/repositories.py`
- `schemas/events/common.py`, `execution_events.py`, `context_events.py`, `agent_behavior_events.py`, `evaluation_events.py`, `policy_events.py`
- `ingestion/event_validator.py`, `event_router.py`, `handler.py`, `delivery_classifier.py`
- `evaluation/target_builder.py`, `plan_executor.py`, `errors.py`, `engines/http_invoker.py`
- `monitoring_integration.py`
- `api/runs.py`
- `worker/evaluation_worker.py`

All paths are under `src/ai_eval_platform/`.

**New tests (178: 146 in phase 3A, 32 for the review fixes):**

| File | Tests |
|---|---|
| `tests/ingestion/test_event_contract_1_1.py` | 27 |
| `tests/ingestion/test_producer_ingestion.py` | 57 (46 + 11 for review fix 1) |
| `tests/storage/test_event_order.py` | 10 |
| `tests/storage/test_event_readers_order.py` | 9 |
| `tests/api/test_run_observations_order.py` | 2 |
| `tests/migrations/test_event_producer_migration.py` | 9 |
| `tests/integration/test_postgres_event_producers.py` (PostgreSQL) | 6 |
| `tests/evaluation/test_http_invoker_stop_reasons.py` | 13 |
| `tests/evaluation/test_run_lifecycle.py` | 16 |
| `tests/worker/test_worker_lost_runs.py` | 5 |
| `tests/integration/test_postgres_worker_crash.py` (PostgreSQL) | 3 |
| `tests/storage/test_incremental_completeness.py` (review fix 2) | 14 |
| `tests/integration/test_postgres_completeness_cost.py` (PostgreSQL, review fixes 1 and 2) | 7 |

`tests/integration/crashing_executor.py` is the child process killed by the crash test. It has no `test_` prefix, so pytest never collects it.

## Tests first

**Part 1 red run (before any source change):**
- 88 failed, 5 passed, 6 skipped (PostgreSQL). `test_event_order.py` failed at collection, because its module did not exist yet.
- Failures were for the expected reasons: no `Run.completeness` (32), producer fields refused as extra (11), `producer_id` not an `Event` keyword (8), DLQ expected but ACCEPT given (7), no migration `0024` (4), readers ordering by number, and the unique constraint still present.
- The 5 passes are regression guards: `legacy` is reserved, 1.0 rules stay strict, and the stop-reason list is closed.

**Part 2 red run:**
- `test_http_invoker_stop_reasons.py`: 13 failed (no `stop_reason`, no tool `success`/`error_code`, wrong types not refused).
- `test_run_lifecycle.py`: collection error, `EvaluationExecutionError() takes no keyword arguments`.
- `test_worker_lost_runs.py`: 2 failed (the run stays `running`; no `run_failed`) and 3 passed as guards (live lease, finished run, pending job).

**Tests I corrected before the implementation they test ran** (each was my own new test, wrong for a reason other than the behaviour under test):
- `test_event_order.py`: `a1` and `w1` have no link between them, so the expectation is that `w1` is unordered, not a total order.
- `test_event_readers_order.py`: the fixture used a detached instance; it now keeps the ids.
- `test_producer_ingestion.py`: a stored payload includes the model's default `metadata: {}`, so the test now compares `model_id` only.
- `test_worker_lost_runs.py`: `plan_executions.plan_id` is unique, so it now uses one plan per execution; the seeded envelope lacked the required `system_version`.

## Existing tests whose expectations changed, and why

| Test | Change | Reason |
|---|---|---|
| `tests/ingestion/test_sequence_conflict.py` | The docstring states the 0024 contract. The classifier tests restore the retired unique index on their database, so the classifier's reading of that driver error is still proved. A supplied conflict is now `ACCEPT` with both stored and `CONTRADICTORY` (was DLQ `EVENT_SEQUENCE_CONFLICT`). A stale allocation forced past the lock is stored and marked (was RETRY). "Second lost race retried again" became "a retried record is allocated a new number": with allocation under the lock no lost race exists, so the retry path is driven by a transient `OperationalError` | Brief items 3 and 4 replace phase 2's interim rules 2 and 3 |
| `tests/integration/test_postgres_sequence_conflict.py` | Same rework on PostgreSQL. The race test releases both sessions just before the lock and expects both accepted with numbers [1, 2] (was accept + retry) | Same |
| `tests/storage/test_postgres_integration.py::test_idempotent_event_ingestion_on_postgres` | The last part expects the different `event_id` reusing number 1 to be stored and the run to be `CONTRADICTORY` (was `IntegrityError`). The two redelivery checks are unchanged | Brief item 4. I missed this file in the first pass; the full PostgreSQL run caught it |
| `tests/storage/test_models_and_tables.py` | `uq_event_run_sequence` exists → no unique `(run_id, sequence_number)` constraint, and `ix_events_run_producer_sequence` exists and is not unique | Brief item 1 |
| `tests/storage/test_repositories.py` | `test_sequence_collision_is_rejected` → both kept and the run contradicts. In the round-trip test, the redelivery now reuses the identical envelope, and the same id with different content raises `EventIdentityConflictError` (before, a different timestamp and missing fields were accepted as a redelivery) | Brief items 4 and 5 |
| `tests/contract/test_event_type_locking.py` | 26 → 29 locked types, three payload cases added. Lifecycle classes get a 1.1 envelope | Brief item 7 and the CLAUDE.md lock rule |
| `tests/contract/test_event_schema.py` | "run lifecycle events are not event types" → the `run_*` types are exactly the three in the contract, and `RUN_FINISHED` still does not exist | Brief item 7 |
| `tests/migrations/test_job_trace_context_migration.py` | 0023 is the latest → 0023 is followed by 0024 | 0024 is now the latest |
| `tests/integration/test_postgres_semantics_4_release.py:40`, `test_postgres_statistical_gate_evidence.py:40` | `applied_versions[-1] == "0023"` → `"0024"` | Same |
| `tests/integration/test_postgres_migration_bootstrap.py` | `0024_event_producers.sql` added to the file list; comment range 0000–0023 → 0000–0024. `APP_TABLES` stays 64 (no new table) | Same |
| `tests/integration/test_postgres_pipeline.py` | Docstring only: it claimed unique-constraint concurrency coverage that no test in the file provides; it now points to the allocation-race file | Accuracy |

No test was skipped, weakened or deleted to make a run pass. The replaced phase 2 assertions are listed above with the brief item that replaces them.

## Choices made without asking

**Contract and storage:**
1. Lifecycle events use the existing `EXECUTION` route.
2. A `"retires"` key in `expectations.json`, and unknown manifest keys are refused.
3. Completeness is `NULL` while a run has no final event and no contradiction. More than one final event, or a number above `last_sequence`, is `CONTRADICTORY`. Since review fix 2 it is kept incrementally and recomputed from all events only when a final event exists or arrives.
4. A NULL producer is read as `legacy`, which is reserved in 1.1. A 1.0 event may already carry a producer.
5. `unknown_fields` convention: the value is null and its name is listed. `error_code` may be null when `success` is true. `resource_count` must equal the number of listed resources.
6. In the identity comparison, the sequence number counts only when the producer supplied it, and so does the timestamp (review fix 1).
7. `time_basis` accepts only `UNKNOWN`, the one value the contract defines.

**Worker lifecycle:**

8. The worker's producer id is `worker` for every worker process. The agent's producer id is `agent:<agent_id>`.
9. Lifecycle event ids are fixed: `<run_id>:started` and `<run_id>:final`.
10. Agent step timestamps are the run start (a lower bound), marked `time_basis UNKNOWN`.
11. A tool's `success` is never derived from an error message; without a reported value it is declared unknown.
12. A failure after the answer, other than one carrying its own stop reason, is `WORKER_LOST`: no reason in the closed list says "platform error".
13. A failed run's `last_sequence` lists only `worker`, because no agent steps are stored, so it reads `COMPLETE` (the record is complete). A takeover reports no `last_sequence`, so its run reads `UNKNOWN`.

**Takeover:**

14. Takeover closes runs only for executions that were `running` with a lapsed lease when claimed. It runs inside the claim transaction, and an error there aborts the claim rather than being swallowed.
15. A takeover's `run_failed` copies `system_id` and `system_version` from the run's own `run_started`.

**Strictness and tracing:**

16. `HttpAgentInvoker` refuses a non-boolean `success` and a non-string or empty `error_code` as `INVALID_OUTPUT`, matching its rule that a present but wrong field is an error.
17. Worker events copy the active trace id from the current `traceparent` when tracing is on.

**Review fixes:**

18. "The producer supplied `timestamp`" means `timestamp` is in the validated envelope's `model_fields_set`. An envelope that is not a Pydantic model and carries a timestamp counts as supplied; one without a timestamp does not.
19. The payload model used for defaults is the one `EVENT_MODELS` gives for the stored row's `event_type`. A type with no model (or a payload that is not an object) gets no defaults, so every key difference counts.
20. A `tool_called` arriving at a `CONTRADICTORY` run is the one case that asks whether a final event exists (one `LIMIT 1` query on run and type), because only such an event can lift a contradiction after a final, by giving an orphan `tool_completed` its call.
21. `refresh_completeness(run_id)` stays as the full recompute and is what `update_completeness` calls when it needs one. Both read `runs.completeness` fresh from the database after the run lock (flush, then refresh of that attribute), so a `Run` cached earlier in the session cannot skew the decision.

## Behaviour changes to be aware of

- An agent answer whose steps break the event contract (for example an empty `model_name` from a custom invoker) now fails the run as `INVALID_OUTPUT`. Before, it was stored and evaluated. `HttpAgentInvoker` already refused the equivalent HTTP shapes.
- A failed agent call now leaves a `failed` run with `run_started` and `run_failed`. Before, it left nothing.
- `Run.started_at` is now measured before the call. Before, it was taken after the answer. No metric reads it.

## Review fixes

The review accepted phase 3A except for two defects. Both were fixed tests first. No migration, release, policy or statistics file was changed.

### Fix 1: false `EVENT_ID_CONFLICT` on a true redelivery

**Cause.**
- (a) `AIEvent.timestamp` has a default factory, so an event without a timestamp got a new `occurred_at` on each delivery, and identical bytes conflicted on `occurred_at`.
- (b) A row stored before 3A has no payload key `unknown_fields`. The same event validated now dumps `unknown_fields: []`, so it conflicted on `payload`.

**Change** (`storage/event_identity.py`, `insert_from_envelope`):
- `occurred_at` is compared only when `timestamp_supplied(envelope)` is true.
- Payloads are compared by `payloads_differ`. A key missing on one side is replaced by that payload model's declared default (`default` or `default_factory()`). A key with no declared default, or one the model does not declare, is a difference. Every present value is still compared exactly.

**Tests** (`tests/ingestion/test_producer_ingestion.py`, 11 new):
- accepted and stored once:
  - an event without a timestamp, redelivered;
  - the same with an allocated number;
  - a pre-3A `tool_completed` row and a pre-3A `context_assembled` row (stored, then `unknown_fields` removed from the row), redelivered.
- still `EVENT_ID_CONFLICT`:
  - a changed supplied timestamp;
  - a timestamp added on redelivery;
  - a changed payload without a timestamp;
  - a changed payload value against a pre-3A row (both types);
  - a missing key against a non-default value (`unknown_fields: ["error_code"]`);
  - a stored key the model does not declare.

**Red run (before the change):** 4 failed, 8 passed. The 4 failures were exactly the four accept cases, each dead-lettered as `EVENT_ID_CONFLICT`. The 8 passes are the conflict guards, which already held. One of my new tests first failed validation instead (a 1.1 `tool_completed` must send `error_code`); I changed it to a 1.0 event before the change ran.

**Green:** the file passed 57 of 57.

### Fix 2: completeness read the whole run on every insert

**Cause.** `refresh_completeness` loaded every event of the run on each insert, so N inserts read N(N+1)/2 rows.

**Change** (`storage/repositories.py`): `insert_from_envelope` now calls `update_completeness(event)`, under the run lock already held.
- An inserted final event, or a stored value of `COMPLETE`, `INCOMPLETE` or `UNKNOWN` (these exist only once a final event exists): full recompute through `refresh_completeness`.
- Stored `NULL` (no final event and no contradiction): one query, `number_reused_statement`, asks whether this producer and number already exist under another `event_id` (`LIMIT 1`). If so, the run becomes `CONTRADICTORY`; otherwise it stays `NULL`.
- Stored `CONTRADICTORY`: kept. Before a final event, a repeated number never goes away. After one, every source of contradiction only grows when events are added, except an orphan `tool_completed`, which a late `tool_called` resolves. So only a `tool_called` asks whether a final event exists, and recomputes if one does.

**Tests** (`tests/storage/test_incremental_completeness.py`, 14 new, SQLite, one session per insert as the consumer uses):
- every order of four 5-event scenarios (4 × 120 orders): duplicates under one producer and number, legacy duplicates, two finals, a `tool_completed` before its call, late events after the final, a contradiction lifted by a late `tool_called`. After every insert and after a redelivery, the stored value equals `compute_completeness` over all rows;
- every order of four small runs ending `COMPLETE`, `INCOMPLETE`, `UNKNOWN`, and `COMPLETE` after a late `tool_called`;
- rows read (the Event rows the ORM materialises): constant per insert for 200 and for 800 inserts before the final; inserts 201–800 read exactly 3 times what inserts 1–200 read; a duplicate before the final reads at most 2 rows and marks `CONTRADICTORY`; the final event reads the whole run once (at least 301 rows for a 300-event run) and gives `COMPLETE`.

Mutations, run from a scratch script without changing the source: skipping the final-event probe failed 2 tests, and skipping the duplicate check failed 2 tests.

**Red run (before the change):** 4 failed, 10 passed (229 s).
- The 4 cost tests failed on the old quadratic reads: the last of 200 inserts read 202 rows and the last of 800 read 802; inserts 201–800 read 301,500 rows against 3 × 20,500; a duplicate after 300 events read 303.
- The 10 equivalence tests passed, as they should: the old full recompute was correct, only costly.
- Two setup errors of mine were corrected first: `ValidationSuccess` has no `ok`, and event ids needed a run prefix, because `event_id` is the primary key.
- I then cut the two 6-event scenarios to 5 events (720 to 120 orders each) to keep the file at about 85 s. Every case they covered is still present.

**Green:** 14 passed.

**PostgreSQL** (`tests/integration/test_postgres_completeness_cost.py`, 7 new):
- Rows read are PostgreSQL's own counters, `seq_tup_read + idx_tup_fetch` for `events` from `pg_stat_user_tables`, flushed with `pg_stat_force_next_flush()` on a single-connection engine.
- Tests:
  - rows read grow linearly before the final (every insert reads at most 8, and inserts 201–800 read at most 4 times inserts 1–200 plus 8);
  - an `EXPLAIN` of the exact duplicate statement uses `ix_events_run_producer_sequence`, for an agent producer and for the legacy `IS NULL` producer;
  - a duplicate reads at most 8 rows and marks `CONTRADICTORY`;
  - the final event reads the whole run and gives `COMPLETE`;
  - every order of the lifted-contradiction scenario equals `compute_completeness`;
  - both redelivery cases of fix 1, with their conflict counterparts.

**Finding on PostgreSQL, and the test choice it led to.** The first PostgreSQL run of the cost tests failed 2 of 7.
- The steady cost was 5 rows per insert, so my bound of 4 was too tight. A probe also found single inserts reading the whole run.
- `EXPLAIN ANALYZE` of the exact statement showed why. On an `events` table PostgreSQL had never analyzed (`reltuples = -1`; autovacuum did not analyze it during the runs), the planner put the duplicate check on `ix_events_run_time` once the run passed 200 to 300 rows, and filtered every row of the run (`Rows Removed by Filter: 400` at 400 rows).
- None of three other query shapes avoided this: `LIMIT` without an `ORDER BY`, `ORDER BY` over the index columns, and a `>=` range ordered by the number.
- Analyzing at 50 rows was worse: the planner then chose sequential scans for every statement, about 5 rows read per stored event.
- With literal values, with a forced generic plan, or with statistics from a realistic table, every shape uses `ix_events_run_producer_sequence`. PostgreSQL has no index hints, so I kept the plain equality query.
- The cost tests now first load 5,000 events of 50 other runs and `ANALYZE`, which is what a live table has. With that background, every one of 800 inserts read exactly 5 rows, and the duplicate read 5.
- The remaining risk: on a new database whose `events` table has never been analyzed and holds one large run, the duplicate check can read that run until autovacuum analyzes the table.

## Verification

All commands used the approved interpreter (`.../Python312/python.exe`).

| Scenario | Command / evidence | Result | Label |
|---|---|---|---|
| Part 1 tests on SQLite | the six Part 1 files | 103 passed | TESTED AND PASSED |
| Part 2 tests plus the existing executor and invoker tests | `test_http_invoker_stop_reasons`, `test_run_lifecycle`, `test_worker_lost_runs`, `test_plan_executor`, `test_http_invoker` | 83 passed | TESTED AND PASSED |
| Full suite without `DATABASE_URL` | `env -u DATABASE_URL python -m pytest -q --tb=short -rs` | 6220 passed, 134 skipped, 21 xfailed, **1 failed**: `tests/observability/test_benchmarks.py::test_http_middleware_overhead_is_reported_and_bounded` (1,050,301 ns against a 1,000,000 ns bound), while my PostgreSQL runs loaded the machine. Re-run alone three times: 842,229 / 641,037 / 699,330 ns, 4 passed each time. The test is unrelated to this change (HTTP middleware), and the suite was not re-run in full after the re-run | TESTED AND FAILED (full run, one load-sensitive benchmark); the benchmark alone TESTED AND PASSED |
| `tests/storage/test_postgres_integration.py` without a database, after its final edit | pytest | 6 skipped (gated) | TESTED AND PASSED |
| Import check | `python -m tools.packaging.import_check` | `RESULT: OK` | TESTED AND PASSED |
| Ruff gate after the final change | `ruff check --isolated --select F821 --exclude src/ai_eval_platform/scratchpad src tests tools` | All checks passed | TESTED AND PASSED |
| Disposable PostgreSQL | new container `p3a-pg` (postgres:17, tmpfs, `127.0.0.1:55497`, random password in a secret file, never printed). `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched | created and used | TESTED AND PASSED |
| Migrate from empty | `ai-eval-platform-migrate --check` lists 0000–0024 pending (exit 1); migrate applies 25 (exit 0); `--check` reports all applied (exit 0). Live schema: the four event columns and `runs.completeness` are nullable varchars without default, `ix_events_run_producer_sequence` is a btree on (run_id, producer_id, sequence_number), both check constraints present, no `uq_event_run_sequence`, ledger 0000..0024, 64 tables, `verify()` = `()` | as stated | TESTED AND PASSED |
| Migrate from 0023 with existing events | chain to 0023, two legacy events seeded with raw SQL, `--check` lists only 0024, migrate applies 1 (24 already applied), `--check` clean. Both legacy rows keep their numbers with NULL producer, basis, trace and session; the run's completeness is NULL; schema and `verify()` as above | as stated | TESTED AND PASSED |
| Live schema against the ORM and manifest | `test_postgres_migration_bootstrap.py` within the gated runs | passed | TESTED AND PASSED |
| Allocation race | `test_postgres_event_producers.py`: without the lock `[1, 1]`; with it 1..40 distinct; two producers 1..12 each; a concurrent contradiction is `CONTRADICTORY`; identity conflict DLQ; legacy upgrade path | 6 passed | TESTED AND PASSED |
| Crash between `run_started` and the answer, then takeover | `test_postgres_worker_crash.py`: a real child process runs the executor, the agent call hangs, the parent kills the child (non-zero exit). The run is committed `running` with only `run_started`. A claim inside the live lease takes nothing and the run stays open. A claim after the lease lapses takes the job and closes the run (`run_failed WORKER_LOST`, `UNKNOWN`). A further takeover adds nothing. Two concurrent `close_lost_runs` close it once, and two workers claiming at once yield one claim and one `run_failed` | 3 passed | TESTED AND PASSED |
| All gated tests | full suite with `DATABASE_URL` on the container | 6344 passed, 13 skipped (Kafka only: 7 e2e and 6 broker tests, `KAFKA_BOOTSTRAP_SERVERS` unset), 21 xfailed, **1 failed**: `test_idempotent_event_ingestion_on_postgres`, which still expected the retired constraint. After updating it (see the table above), that file and the related gated files (`test_postgres_integration`, `test_postgres_event_producers`, `test_postgres_sequence_conflict`, `test_postgres_worker_crash`, `test_postgres_migration_bootstrap`) were re-run: 27 passed. The whole gated suite was not re-run after that edit | TESTED AND FAILED (first full run); fixed file TESTED AND PASSED |
| Kafka broker behaviour | out of scope; no broker | skipped | NOT TESTED |
| Clean-up | password scan of every log, driver output and task output: 0 hits. `docker rm -f p3a-pg`; secret directory deleted; port 55497 closed; only `aidledger-c1-db-1` and `aidledger-t4-pg` remain | as stated | TESTED AND PASSED |


**Review fixes: verification after the final change**

| Scenario | Command / evidence | Result | Label |
|---|---|---|---|
| Fix 1 tests on SQLite | `tests/ingestion/test_producer_ingestion.py` | red 4 failed / 8 passed; green 57 passed | TESTED AND PASSED |
| Fix 2 tests on SQLite | `tests/storage/test_incremental_completeness.py` | red 4 failed / 10 passed; green 14 passed | TESTED AND PASSED |
| Affected SQLite directories, after fix 2's first version | `tests/ingestion tests/storage tests/contract tests/migrations test_run_lifecycle test_worker_lost_runs` | 1037 passed, 18 skipped (gated) | TESTED AND PASSED |
| Affected SQLite files after the final source change (`number_reused_statement`) | both fix files plus `test_sequence_conflict`, `test_repositories`, `test_run_lifecycle`, `test_worker_lost_runs`, without `DATABASE_URL` | 144 passed, 7 skipped (the gated PostgreSQL file) | TESTED AND PASSED |
| Import check | `python -m tools.packaging.import_check` | `RESULT: OK` | TESTED AND PASSED |
| Ruff gate after the final change | `ruff check --isolated --select F821 --exclude src/ai_eval_platform/scratchpad src tests tools`, plus F401/F841 on the changed files | All checks passed | TESTED AND PASSED |
| Disposable PostgreSQL | new container `p3a-fix-pg` (postgres:17, tmpfs, `127.0.0.1:55498`, random password in a secret file, never printed). `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched | created and used | TESTED AND PASSED |
| Affected PostgreSQL files, first run | `test_postgres_completeness_cost`, `test_postgres_event_producers`, `test_postgres_sequence_conflict`, `test_postgres_integration`, `test_postgres_worker_crash` | 26 passed, 2 failed: the rows-read bound (max 241 against 4) and the duplicate bound (154 against 4), on the never-analyzed table described in "Review fixes" | TESTED AND FAILED |
| PostgreSQL cost tests, analyzed at 50 rows | `test_postgres_completeness_cost.py` | 5 passed, 2 failed (sequential scans, 255+ rows per insert) | TESTED AND FAILED |
| PostgreSQL cost and identity tests, final | `test_postgres_completeness_cost.py` with the 50-run background | 7 passed | TESTED AND PASSED |
| Full suite with `DATABASE_URL`, once, after the final change | `python -m pytest -q --tb=short -rs` on the container | **6377 passed, 13 skipped, 21 xfailed, 0 failed** in 3305.6 s. The 13 skips are Kafka only (7 e2e and 6 broker tests, `KAFKA_BOOTSTRAP_SERVERS` unset). This includes the files that had failed in the earlier phase 3A full run | TESTED AND PASSED |
| Full suite without `DATABASE_URL` after the fixes | not run; the run with `DATABASE_URL` covers the same tests and more | not run | NOT TESTED |
| Kafka broker behaviour | out of scope; no broker | skipped | NOT TESTED |
| Clean-up | password scan of every fix log, task output, scratch file and this report: 0 hits. `docker rm -f p3a-fix-pg`; secret directory deleted; port 55498 closed; only `aidledger-c1-db-1` and `aidledger-t4-pg` remain | as stated | TESTED AND PASSED |

## Blocked and not done

- **BLOCKED: completeness-based release gating.** Contract section 4 says an `UNKNOWN` run allows at most `REVIEW`, and an `INCOMPLETE` or `CONTRADICTORY` case cannot count as passed. Implementing that changes release decisions, which the brief forbids changing. It needs an explicit decision first.
- **NOT DONE: the coverage-gap ledger entry for a contradiction** (contract section 3, item 4). The gap ledger belongs to phase 3C. Contradictions are marked on the run only.
- **NOT DONE: `STEP_LIMIT` and `AGENT_REFUSED`.** No transport signal exists for either, and none was invented.
- **NOT DONE (out of scope): agent input, answering model and tokens (3B); profile, unknown types and the gap ledger (3C); detectors; Kafka broker tests.**
- **Known limit of fix 2 on PostgreSQL:** on a new database whose `events` table has never been analyzed and holds one large run, the planner can run the duplicate check on `ix_events_run_time` and read that run on each insert, until autovacuum analyzes the table. With statistics it uses `ix_events_run_producer_sequence` and reads one row. No index hint exists, and changing indexes needs a migration, which this fix may not add.
