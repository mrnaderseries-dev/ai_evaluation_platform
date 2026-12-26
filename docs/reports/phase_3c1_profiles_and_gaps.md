# Phase 3C-1: agent profiles, unregistered events and the coverage gap ledger

Date: 2026-12-26. Scope: the phase 3C-1 brief, items 1 to 6. This phase builds on `phase_3a_events_and_lifecycle.md` and `phase_3b_inputs_and_models.md` and on sections 3, 5, 7 and 8 of `docs/contracts/agent_event_contract_v1.md`. Where the owner's decisions differ from the contract, the decisions apply. `docs/contracts` and `.github` were not edited. No Git command was run for this work.

**Goal reached:** a refused event, an unknown type, a declared unknown field, an incomplete or contradictory run and a refused evaluation each leave a row that a query can count. None of them stops a run or changes a decision.

**Locked rules:** items 3 and 5 needed no change to a locked rule. `EventType` still has 29 members and their payloads are untouched, because an unknown type uses a separate envelope class. The ledger is written after the dead letter is confirmed and before the offset is committed, and it cannot fail either step.

## 1. Files

New source, under `src/ai_eval_platform/`:

| File | Content |
|---|---|
| `migrations/0025_agent_profiles_and_coverage_gaps.sql` | Two tables, `events.registration`, one partial index, append-only and tenant triggers |
| `schemas/agent_profile.py` | `AgentProfile`, the strict schema of contract section 7 |
| `schemas/events/unregistered_events.py` | `UnregisteredEvent` and the namespaced name rule |
| `storage/agent_profiles.py` | `AgentProfileRepository`, `profile_content_hash`, `AgentProfileConflictError` |
| `storage/coverage_gaps.py` | Kinds, `CoverageGapRepository` (`record`, `totals`, `run_states`), `RefusedEventLedger`, `record_evaluation_refusal` |
| `evaluation/refusals.py` | `RefusalCode`, the stable codes of a refused evaluation |

Changed source:

| File | Change |
|---|---|
| `storage/models.py` | `AgentProfileRecord`, `CoverageGapOccurrence`, `Event.registration` |
| `storage/repositories.py` | Marks and does not project unregistered events, records gaps in the event's transaction, checks for a second `run_started`, `list_for_run(registered_only=...)` |
| `storage/completeness.py` | `assess_completeness` returns the state and its causes; `compute_completeness` returns the state as before |
| `ingestion/event_validator.py`, `event_router.py`, `handler.py`, `dlq.py` | Accept, route, store and dead-letter an unregistered event |
| `ingestion/kafka_consumer.py`, `retry_dispatcher.py`, `entrypoints/composition.py` | Record refused events; both Kafka runtimes are wired |
| `evaluation/service.py`, `monitoring_integration.py`, `statistics/event_telemetry.py` | Read registered events only |
| `evaluation/plan_executor.py`, `run_lifecycle.py`, `release/service.py`, `orchestration/api_trigger.py` | Attach a code to each refusal and record it. Messages, exception types and the stored `error_type` are unchanged |
| `migrations/expectations.json` | Entry `0025`; earlier entries are byte-identical |

New tests:

| File | Tests |
|---|---|
| `tests/migrations/test_profiles_and_gaps_migration.py` | 6 |
| `tests/storage/test_agent_profiles.py` | 25 |
| `tests/storage/test_coverage_gaps.py` | 18 |
| `tests/ingestion/test_unregistered_events.py` | 26 |
| `tests/ingestion/test_refused_event_gaps.py` | 17 |
| `tests/release/test_evaluation_refusal_gaps.py` | 8 |
| `tests/release/test_gaps_never_change_a_release.py` | 7 |
| `tests/integration/test_postgres_profiles_and_gaps.py` (PostgreSQL only) | 18 |

`tests/ingestion/gap_support.py` holds shared helpers. Total: 125 new tests.

Existing tests changed. Each one pinned the latest migration or the exact table list; no other assertion was touched:

| File | Change |
|---|---|
| `tests/migrations/test_event_producer_migration.py` | 0024 is followed by 0025 instead of being the latest (test renamed) |
| `tests/storage/test_models_and_tables.py` | Two tables added to the exact set |
| `tests/integration/test_postgres_migration_bootstrap.py` | `APP_TABLES` 64 to 66, one file name added |
| `tests/integration/test_postgres_event_producers.py` | An upgrade from 0023 applies `0024` and `0025` |
| `tests/integration/test_postgres_semantics_4_release.py`, `test_postgres_statistical_gate_evidence.py` | Latest version `0024` to `0025` |

## 2. Agent profile

- `agent_profiles` holds one row per `(agent_version_id, profile_version)` with `content` and `content_hash`. PostgreSQL refuses `UPDATE` and `DELETE`.
- The same content twice returns the existing row. Different content raises `AgentProfileConflictError`, which names the agent version and no content.
- A tool without an effect, or with a null effect, is stored as `WRITE`. A capability that is not given is `UNKNOWN`.
- The profile is not copied into `AgentVersion.config`. There is no API route.

## 3. Unregistered events

- From schema 1.1, a type that matches `<agent>.<name>` and is not in `EventType` is stored with `events.registration = 'UNREGISTERED'`. The name rule is the one the conformance checker already uses, with a limit of 150 characters, which is the column size. A type listed in the profile is stored the same way.
- A name without a namespace, or any namespaced name in schema 1.0, is refused with `INVALID_ENVELOPE` as before.
- The event has an identity, a sequence number, a place in the order and a part in completeness. It creates no observation, no base signal and no evidence record.

Every reader of `event_type` was checked:

| Reader | Result |
|---|---|
| `storage/event_identity.py` `payload_model` | The only place in `src` that converts a stored string to `EventType`. It already handled an unknown name; the payload is compared exactly |
| `ingestion/dlq.py` | Used `.value` on the type and would have failed on a refused unregistered event. Fixed |
| `ingestion/event_router.py`, `handler.py` | An unregistered event goes to its own handler before any route lookup |
| `monitoring/observations/projector.py` | Not reached |
| `evaluation/service.py`, `monitoring_integration.py` | Read the first 1000 events of a run. Many unregistered events could have pushed real ones out and changed a metric. Fixed with `registered_only=True` |
| `statistics/event_telemetry.py` | Same filter, so the order of its inputs cannot change either |
| `storage/completeness.py`, `event_order.py` | Compare strings; unregistered events take part, as decided |

## 4. Coverage gaps

`coverage_gap_occurrences` is append-only, one row per occurrence. `(kind, code, source_key)` is unique and duplicates are ignored by the database.

| Kind | Code | Source key | Written |
|---|---|---|---|
| `EVENT_REFUSED` | The dead-letter code, such as `INVALID_JSON` | SHA-256 of the raw record | Now: consumer, retry dispatcher, and agent steps the worker refuses |
| `EVENT_UNREGISTERED` | `NAMESPACED_TYPE` for all; the name itself is on the event | `event_id` | Now |
| `FIELD_MISSING` | `<event type>.<field>`, only names the platform's own schema declares | `event_id` | Now |
| `RUN_INCOMPLETE` | `SEQUENCE_MISSING`, `PRODUCER_MISSING` | `run_id` | Now |
| `RUN_CONTRADICTORY` | `SEQUENCE_REUSED`, `MULTIPLE_RUN_STARTED`, `MULTIPLE_FINAL_EVENTS`, `TOOL_COMPLETED_WITHOUT_CALL`, `NUMBER_ABOVE_LAST` | `run_id` | Now |
| `EVALUATION_REFUSED` | One of 15 `RefusalCode` values | `execution_id`, or a new id for a refused request | Now: API trigger and release service |
| `TOOL_UNDECLARED` | - | - | Phase 5, when the first external agent has a real profile to compare with |
| `NOT_OBSERVABLE` | - | - | Phase 6, when detectors get a runtime caller (written in phase 4 as pure functions) |
| `TOTALS_MISMATCH` | - | - | Phase 6, with the event telemetry service |
| `UNEXPLAINED_FAILURE` | - | - | Phase 7, when a failed case is linked to what happened in its run |

`CoverageGapRepository.totals(tenant_id=...)` returns kind, code, count, first seen, last seen and one example run, most frequent first.

## 5. A gap never loses or blocks an event

- **Refused event:** dead letter published and confirmed, then the ledger in its own transaction, then the offset. Any ledger failure is caught and logged with its error type only. If the dead letter is not confirmed, nothing is recorded and the record is delivered again.
- **Stored event:** the gap is written in the event's transaction, inside a savepoint. A failure undoes only the gap. If the event is rolled back, its gap goes with it.
- **Waiting:** on PostgreSQL a gap write waits at most 2 seconds for a lock, and a ledger transaction of its own runs each statement for at most 5 seconds. Opening a connection to a database that does not answer is limited only by the connection settings of the deployment.
- **An incomplete run that is resolved:** the row stays, because it records what was true at that time. The current state is `runs.completeness`, which the late event updates. `CoverageGapRepository.run_states()` joins the two and returns `still_current = False` once the run has left that state. `totals` keeps counting the occurrence.

## 6. Two starts

Two `run_started` events with different `event_id` in one run make it `CONTRADICTORY`, before or after the final event. The same event delivered twice is one start. The check before the final event reads one row at most, through the partial index `ix_events_run_started`.

## 7. What must not change

| Item | Proof | Label |
|---|---|---|
| Decisions and hashes under 2.0.0, 3.0.0, 4.0.0 | `test_gaps_never_change_a_release.py` pins hashes computed with the code before this phase, and compares a quiet release with one full of gaps and unregistered events | TESTED AND PASSED |
| Metric values | Same file: metric values are compared per semantics, and a run with more than 1000 unregistered events gives the same metric input | TESTED AND PASSED |
| 3A identity and allocation | The existing 3A tests, unchanged, on SQLite and PostgreSQL (`test_postgres_sequence_conflict.py`, `test_postgres_event_producers.py`). In the second file only the expected list of applied migrations changed | TESTED AND PASSED |
| Constant rows read per insert before the final event | `test_postgres_completeness_cost.py`, unchanged | TESTED AND PASSED |

Rows read per insert, measured on PostgreSQL in one run of 120 events, then more events in the same run:

| Insert | Before this phase | Now |
|---|---|---|
| Core event, maximum over 120 inserts | 5 | 5 |
| Unregistered event, maximum over 60 inserts | refused | 3 |
| `run_started`, first and second | not measured | 6 and 6 |
| Core event after the run became contradictory, maximum over 30 inserts | not measured | 5 |

## 8. Verification

All results are from after the last change to source or tests, except the red run.

| Scenario | Result | Label |
|---|---|---|
| Red run before any code | 8 collection errors, missing modules and models | TESTED AND FAILED (expected) |
| SQLite, `DATABASE_URL` unset: `tests/` `evaluation ingestion contract storage worker release policy deployment api statistics orchestration monitoring analysis migrations tenancy tools`, `test_package_imports.py`, `test_semantics_enforcement.py`, `observability/test_job_trace_propagation.py` | 3763 passed, 23 skipped (all need PostgreSQL), 21 xfailed, 0 failed; equals the 3807 tests collected | TESTED AND PASSED |
| SQLite: `tests/datasets cases pilot` | 1716 passed | TESTED AND PASSED |
| Worker metrics overhead file, run alone (`-k overhead_is_reported`) | 4 passed. One test failed in an early baseline run on the unchanged code with all cores busy; it measures time | TESTED AND PASSED |
| PostgreSQL 17, new container: 18 files in `tests/integration` and 11 gated files in `storage`, `worker`, `observability`, `infrastructure`, `integration`, `migrations` | 190 passed, 0 skipped, 0 failed | TESTED AND PASSED |
| Migration from empty, and from 0024 with existing events | Part of the 190: `test_the_chain_applies_from_empty_and_verifies`, `test_an_upgrade_from_0024_keeps_existing_events_as_they_were` | TESTED AND PASSED |
| Concurrent duplicate occurrences | Part of the 190: stored once | TESTED AND PASSED |
| Ledger failure during a refusal | Part of the 190: table broken, table locked, database unreachable. The dead letter is published each time | TESTED AND PASSED |
| `python -m tools.packaging.import_check` | `RESULT: OK`, exit 0 | TESTED AND PASSED |
| `ruff check --isolated --select F821` on `src tests tools`, without `src/ai_eval_platform/scratchpad` | All checks passed | TESTED AND PASSED |
| Kafka with a real broker, `tests/e2e` | Not run. The consumers were tested with the suite's fakes | NOT TESTED |
| Full suite | Not run, as asked | NOT TESTED |

How the runs were done:

- The first two SQLite attempts were stopped, one by me for a fix and one by the system for low memory. The final run was resumed in groups; no group ran before the last source change.
- 7 of its 40 groups ran with SQLite's normal disk sync. The other 33 groups, and `datasets`, `cases`, `pilot` and the PostgreSQL list, ran with `PRAGMA synchronous=OFF` for SQLite, set by a plugin outside the repository. This changes only durability after a power loss.
- The PostgreSQL container ran with `fsync=off` on a memory disk, so these runs say nothing about durability after a crash of the database server.

### One defect found in review and fixed

The first version raised a subclass of `EvaluationExecutionError` for refused agent steps. The stored `error_type` of the run and of its `run_failed` event would have changed from `EvaluationExecutionError` to the name of the subclass. The original type is raised again, and two assertions now pin it.

### Mutations

Each fault was put into its own copy of `src` outside the repository, and the tests ran against that copy. The real files were never edited, so there was nothing to restore. All 13 were caught.

| Item | Fault | Failed tests |
|---|---|---|
| 2 | Different content accepted under one version | 1 |
| 2 | Undeclared effect becomes `READ` | 2 |
| 3 | Unregistered event is projected | 2 |
| 3 | Metric readers see unregistered events | 1 |
| 3 | Namespaced type accepted in schema 1.0 | 1 |
| 4 | Redelivered refusal stored again | 12 |
| 4 | Producer's event name used in the code | 1 |
| 4 | Totals least frequent first | 1 |
| 5 | Ledger error escapes during a refusal | 2 |
| 5 | No savepoint around the gap of a stored event | 1 |
| 5 | Lock wait of 25 s instead of 2 s | 1 |
| 6 | Second start not checked before the final event | 3 |
| 6 | Second start not counted in the full computation | 3 |

### Clean-up

The container `p3c1-pg` and its password file were removed. The password is in no file of the repository. `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched. The import check regenerated `src/ai_eval_platform.egg-info`.

## 9. Choices made without asking

1. **The mark is a column.** `events.registration` is null for core events, so old rows need no rewrite.
2. **Metric readers drop unregistered events before ordering.** An unregistered event can therefore not change even the relative order of core events in a metric. The run order still includes it.
3. **No evidence record either.** The brief names observation, base signal and metric input. Event evidence is read by root cause analysis, so it was left out too.
4. **`occurred_at` is the platform's clock**, not the time a producer claims.
5. **Refused raw records name a run only if that run exists.** The claimed `run_id` is looked up; an unknown one is stored as null. Such a gap has no tenant, so only an unscoped or `unowned` query shows it.
6. **`run_id` and `agent_version_id` in the ledger have no foreign key.** An append-only row cannot follow a cascade. A tenant trigger still refuses a row whose run belongs to another tenant.
7. **Every refused API request is its own occurrence**, because requests carry no identity. An execution that is retried counts once per code.
8. **`profile_version` in a gap is the newest profile of the agent version at that moment**, null when there is none. `adapter_version` is always null today: no stored data names an adapter.
9. **A profile blocks deletion of its agent version** (`RESTRICT`), since the row is immutable.
10. **Profile lists are sorted before hashing**, so their order is not content. Declaring `WRITE` and declaring nothing give the same hash.
11. **An undeclared required tool, a duplicate tool or a duplicate event type is refused** by the schema.
12. **An agent failure is not a refused evaluation.** Lease conflicts and release decisions are not recorded either.

## 10. Limits

- Nothing is backfilled. Runs and events stored before 0025 get no gap rows, and an old run with two starts keeps its stored state until its next event.
- In a run that is already `CONTRADICTORY` and has a final event, a later event adds only the causes it shows on its own (`SEQUENCE_REUSED`, `MULTIPLE_RUN_STARTED`), unless it is a `tool_called`, which recomputes everything.
- `UNKNOWN` completeness has no kind in the list, so it is not recorded.
- The change trigger is not wired to a runtime, and its refusals are not recorded.
- The strict profile schema refuses the extra keys the conformance fixtures carry (`agent_id`, `agent_version`, `adapter_version`, `limits.max_events`, `limits.max_payload_bytes`). Section 7 does not list them. This needs a decision before a profile file is loaded in phase 5.
- `CLAUDE.md` still says 21 migrations (`0000`-`0020`). It was already out of date and was not edited.
