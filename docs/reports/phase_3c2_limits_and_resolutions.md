# Phase 3C-2: base signals, plan and memory events, limits, resolutions and data dependency

Date: 2026-12-26. Scope: the phase 3C-2 brief, items 1 to 6. It builds on `phase_3c1_profiles_and_gaps.md` and on sections 3, 5, 7, 8, 8.1, 10.4 and 15 of `docs/contracts/agent_event_contract_v1.md`. Where the owner's decisions differ from the contract, the decisions apply. `docs/contracts`, `.github` and `monitoring/behavior` were not edited. No Git command was run in this workspace.

**Result:** all six items are implemented with one migration, `0026`. Decisions, hashes and metric values under 2.0.0, 3.0.0 and 4.0.0 are identical to those recorded before the change. 6,057 SQLite and 199 PostgreSQL tests pass; none fails.

## 1. Base signals

### Who reads them

Checked before any code was changed. No decision or metric under 2.0.0, 3.0.0 or 4.0.0 depends on a base signal, so the work went on.

| Reader | What it reads | Effect |
|---|---|---|
| API `GET /runs/{id}/signals` | All signals of a run | Shows no base signal for new events. Old rows are still shown |
| `analysis/engine.py`, `analysis/service.py` | Signals of a run, evaluation run, window or agent | Fewer inputs. No runtime caller |
| Root cause stage, `release/reliability_evidence.py`, `release/service.py` | Single signals, by an id that a detector stage declared | None: detectors never declare base signals |
| `orchestration/signals.py`, `monitoring_integration.py` | Write and resolve detector signals | None |
| Detectors | Events and runs, not signals | None |
| Statistics (`event_telemetry.py`) | Events only | None |
| Relationship stage | Evidence for `agent_version` in domain `evaluation` | None: base signal evidence had subject `agent`, domain `monitoring` |
| `PriorEvidenceProvider` (planning) | Evidence in domain `evaluation` | None |
| `RelationshipAnalysisService`, called directly for domain `monitoring` | Event and signal evidence of an agent | **Changes, see below** |

**Side effect to know.** The evidence row derived from each base signal is no longer written either. A direct relationship analysis of domain `monitoring` used to link a detector signal in time to the *base signal* of an event. It does not link the signal to the *event itself*, because event evidence carries a system id, signal evidence does not, and the analyzer compares only records with the same scope. That link is now gone. Only tests call the service this way today. It matters when detectors are wired to the runtime.

### Change

A stored event creates its observation and its event evidence, and no signal. No row was deleted.

## 2. Four new event types

All need schema 1.1. Unknown values are null and named in `unknown_fields`; unknown extra fields are refused.

| Type | Always required | May be null when declared | Route |
|---|---|---|---|
| `plan_created` | `plan_id` | `steps` | behavior |
| `plan_changed` | `plan_id` | `added_steps`, `removed_step_ids`, `reordered_step_ids`, `reason` | behavior |
| `memory_read` | | `memory_key`, `source`, `age_seconds`, `found` | context |
| `memory_written` | | `memory_key`, `source`, `replaced` | context |

A step is `step_id` with a `description` that may be null when declared. If `found` is false, `source` and `age_seconds` may be null without a declaration. A payload with memory content is refused, and the error does not print it. The locked set is now 33. A test pins a hash over the JSON schemas of the 29 earlier payloads, taken from the code before this phase.

## 3. Agent profile

`adapter_version`, `limits.max_events` and `limits.max_payload_bytes` are optional.

**Content hash:** a new field enters the content and the hash only when it has a value. A profile without them has the same content and hash as in 3C-1. Setting any of them changes the hash, so it needs a new `profile_version`, as for every other field.

**Proof that no stored profile is broken:** two hashes computed with the 3C-1 code are pinned; a row written in the 3C-1 form is read, and created again without a conflict; the PostgreSQL upgrade test compares a stored profile before and after `0026`.

Gap rows now also carry the `adapter_version` of the newest profile.

## 4. Limits

| Case | Code |
|---|---|
| Payload larger than `max_payload_bytes` | `PAYLOAD_LIMIT_EXCEEDED` |
| Run already holds `max_events` events | `EVENT_LIMIT_EXCEEDED` |

- A refused event goes to the DLQ and the gap ledger. The run is marked, its state is `INCOMPLETE` with cause `EVENTS_REFUSED_BY_LIMIT`, and it can never become `COMPLETE`. A contradictory run stays `CONTRADICTORY`.
- Lifecycle events written by the worker are never refused and are not counted.
- A redelivery of a stored event is still accepted when the run is full.
- The count is a column on the run, changed under the existing run lock. With concurrent writers at a limit of 20, exactly 20 events were stored and every other one was refused with its code.
- An agent answer evaluated by the worker does not pass Kafka. There the run fails with `INVALID_OUTPUT` and the ledger gets the row with stage `agent_output`; there is no DLQ message.

Rows of `events` read per insert, on PostgreSQL:

| Case | Rows |
|---|---|
| Core event, 120 inserts, no limit | at most 4 |
| Core event, 300 inserts, both limits set | at most 4 |
| Unregistered event | at most 3 |
| First refusal in a run of 300 | 300, once per run |
| Every later refusal in that run | 0 |

The last two rows are a fault found during verification: at first every refusal searched the run again. The test was written first and failed with 3,000 rows for ten refusals.

## 5. Resolutions

Table `coverage_gap_resolutions` is append-only; PostgreSQL refuses updates and deletes. `GapResolutionRepository.resolve(...)` stores the resolution, reason, name and time. `states(...)` returns each gap with its count and status:

| Status | When |
|---|---|
| `OPEN` | No resolution |
| `CLOSED` | Resolved, and the newest resolution is not a fix, or nothing newer was seen |
| `REGRESSED` | The newest resolution is `FIX_AGENT` or `FIX_ADAPTER` and an occurrence is newer |

A redelivered occurrence keeps its first time, so it does not reopen a gap. No API route was added.

## 6. Data dependency

`derived_from` is an optional envelope field from schema 1.1, for core and unregistered events. It holds at most 50 distinct non-empty ids and never the event's own. Errors never print an id. PostgreSQL keeps "not reported" as SQL `NULL` and "used nothing" as `[]`.

It is part of event identity. An event stored under `0025` was delivered again after the upgrade and still matched.

`event_dependencies(events)` in `storage/event_dependencies.py` returns the links, the ids not found in the run, the cycles, the events that reported nothing and those that used nothing. The result does not depend on delivery order. Nothing in the platform reads it yet.

### Overlap with `answer_generated.source_event_ids`

| | `source_event_ids` | `derived_from` |
|---|---|---|
| Where | Payload of `answer_generated` only | Envelope of any event |
| Schema | 1.0 and later | 1.1 and later |
| Not reported or none | Both are `[]`, cannot be told apart | `null` and `[]` |
| Checks | None on count, duplicates or own id | All of the above |

For an answer both can state the same fact, and they may disagree. Nothing compares or merges them. `event_dependencies` reads only `derived_from`.

## 7. What must not change

| Rule | Proof | Label |
|---|---|---|
| Decisions, reasons, hashes and metric values under 2.0.0, 3.0.0, 4.0.0 | `test_3c2_never_changes_a_release.py` compares with values recorded twice from the code before this phase, for a quiet release and one that uses every new feature | TESTED AND PASSED |
| 3A identity, order and completeness | Existing 3A tests, SQLite and PostgreSQL | TESTED AND PASSED |
| 3B inputs and models | Existing 3B tests | TESTED AND PASSED |
| 3C-1 profiles, unregistered events, ledger | Existing 3C-1 tests; the changed ones are listed in section 9 | TESTED AND PASSED |

## 8. Verification

Every row except the first was run after the last source change. File hashes were compared before and after the test runs.

| Check | Result | Label |
|---|---|---|
| Red run before any code | 7 collection errors | TESTED AND FAILED (expected) |
| SQLite, 266 files: `tests/` `evaluation ingestion contract storage worker release policy deployment api statistics orchestration monitoring` (with `behavior`) `analysis migrations tenancy tools datasets cases pilot planning memory`, and three single files | 6,057 passed, 21 expected failures, 23 skipped (all need PostgreSQL), 0 failed | TESTED AND PASSED |
| PostgreSQL 17, new container, 30 gated files | 199 passed, 0 skipped, 0 failed | TESTED AND PASSED |
| Migration from empty | 27 migrations applied and verified; part of the 199 | TESTED AND PASSED |
| Migration from `0025` with events, a base signal, a profile and a gap | Every row unchanged, event count correct; part of the 199 | TESTED AND PASSED |
| Concurrent writers at `max_events`; a refusal racing the final event | Exact count, never `COMPLETE`; part of the 199 | TESTED AND PASSED |
| Worker metrics overhead, run alone | 4 passed | TESTED AND PASSED |
| `python -m tools.packaging.import_check` | `RESULT: OK`, exit 0 | TESTED AND PASSED |
| `ruff check --isolated --select F821`, without `scratchpad` | All checks passed | TESTED AND PASSED |
| Each item broken on a copy | 17 of 17 caught (item 1: 1, item 2: 2, item 3: 1, item 4: 5, item 5: 3, item 6: 5) | TESTED AND PASSED |
| Real Kafka broker, `tests/e2e` | Not run; the consumers were tested with the suite's fakes | NOT TESTED |
| Full suite | Not run, as asked | NOT TESTED |

Two failures on the way were in the test setup, not the product. A test seeded a `0024` schema through the current ORM (fixed, section 9). Seven errors came from PostgreSQL groups sharing one database; each group then got its own.

My container was removed. `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched. `CLAUDE.md`: only the migration count changed, 21 to 27.

## 9. Tests

New: 174 tests.

| File | Tests |
|---|---|
| `tests/contract/test_plan_and_memory_events.py` | 48 |
| `tests/ingestion/test_derived_from.py` | 33 |
| `tests/storage/test_gap_resolutions.py` | 23 |
| `tests/storage/test_event_limits.py` | 18 |
| `tests/storage/test_profile_limits_and_adapter.py` | 15 |
| `tests/integration/test_postgres_limits_and_resolutions.py` (PostgreSQL only) | 9 |
| `tests/storage/test_event_dependencies.py` | 8 |
| `tests/release/test_3c2_never_changes_a_release.py` | 6 |
| `tests/ingestion/test_limit_refusals.py` | 5 |
| `tests/migrations/test_limits_and_resolutions_migration.py` | 5 |
| `tests/release/test_limits_in_the_worker.py` | 2 |
| `tests/storage/test_no_base_signal.py` | 2 |

Existing tests changed:

| File | Change | Reason |
|---|---|---|
| `tests/contract/test_event_type_locking.py` | 29 to 33, four cases added | Item 2 |
| `tests/ingestion/test_unregistered_events.py` | 29 to 33; a core event creates 0 signals instead of 1 | Items 1, 2 |
| `tests/api/test_tenant_isolation.py` | The base signal is absent, instead of present with the run's tenant | Item 1 |
| `tests/storage/test_rca_end_to_end.py` | 3 evidence rows instead of 5 | Item 1 |
| `tests/storage/test_evidence_production_flow.py` | A second detector signal added; both assertions unchanged | Item 1, the lost link in section 1 |
| `tests/integration/test_postgres_profiles_and_gaps.py` | Latest is `0026`; `derived_from` left out of the old-row comparison; old rows are written in SQL | Migration |
| `tests/migrations/test_profiles_and_gaps_migration.py` | `0025` is followed by `0026` (test renamed) | Migration |
| `tests/storage/test_models_and_tables.py`, `tests/integration/test_postgres_migration_bootstrap.py` | One table and one file added | Migration |
| `tests/integration/` `test_postgres_event_producers.py`, `test_postgres_semantics_4_release.py`, `test_postgres_statistical_gate_evidence.py` | Latest is `0026` | Migration |

## 10. Choices made without asking

1. **Payload size** is the UTF-8 size of the payload the producer sent, as compact JSON, without defaults the platform adds.
2. **The newest profile** at the time of the insert decides the limits.
3. **The payload limit is checked before the count**, so an event above both gets `PAYLOAD_LIMIT_EXCEEDED`.
4. **`derived_from` is compared exactly.** The same ids in another order are different content for the same `event_id`.
5. **`plan_id` and `step_id` are always required**, because a plan change cannot be followed without them.
6. **Length limits:** 255 characters for ids, keys, sources and names, 1,000 for a plan reason or description, 500 for a resolution reason.
7. **A gap must exist** for an agent version before it can be closed.
8. **`event_dependencies` refuses events of two runs** and also returns "not reported" and "used nothing".
9. **Field names** of the four new payloads: the contract describes the values but does not name the fields.
10. **Validation errors of all events no longer include the input value**, so that no id is printed.

## 11. Limits

- A refused memory event is not stored, but its raw bytes, content included, are in the DLQ like every refused message.
- The producer name `worker` is not authenticated on Kafka. A producer that uses it for a lifecycle type avoids the limits.
- The mark is permanent. Raising the limit and replaying the refused event does not make the run `COMPLETE`.
- If the mark cannot be written, the event is retried. If that keeps failing, the event ends in the DLQ and the run stays unmarked.
- Code from before `0026` that still runs after the migration does not raise the event count. Stop old writers first.
- A gap without an agent version cannot be closed and stays `OPEN`.
- A gap that returns in a later agent version is `OPEN` there, not `REGRESSED`, because a resolution belongs to one version.
- The worker's HTTP path does not carry `derived_from`; only events from Kafka do.
- The conformance checker in the separate `aep-conformance` worktree was not changed or run against this version: INSPECTED ONLY. It disagrees in two places. For `plan_changed` it looks for `steps_added`, `steps_removed`, `steps_reordered` (or `added`, `removed`, `reordered`), not `added_steps`, `removed_step_ids`, `reordered_step_ids`, so a correct event is reported as missing its step changes. For `memory_read` with `found` false it still reports a missing age and source. It has no rule for `derived_from`.
