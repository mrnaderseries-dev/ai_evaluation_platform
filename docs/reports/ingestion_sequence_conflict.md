# Ingestion sequence conflict: events silently lost (2026-12-25)

## Cause

`EventRepository.insert_ignore_duplicates` uses `INSERT … ON CONFLICT (event_id) DO NOTHING`. A redelivered `event_id` is therefore a no-op that raises nothing. A **different** `event_id` that reuses a run's `(run_id, sequence_number)` violates `uq_event_run_sequence` and raises `IntegrityError`.

`DeliveryClassifier._is_duplicate_event` decided "duplicate" from `str(error).lower()`: it looked for `"event_id"` plus `"duplicate"`, `"unique constraint"` or `"unique violation"`. SQLAlchemy's `str(error)` includes the SQL statement, and the events insert always names the `event_id` column. So every `uq_event_run_sequence` violation matched, was classified `ACCEPT "Duplicate event ignored safely."`, and its offset was committed. The event was neither stored, retried nor dead-lettered.

The same rule also accepted any other `IntegrityError` raised inside that transaction whose SQL text contains the substring `event_id`. That was INSPECTED ONLY and not tested case by case.

Measured on both databases:
- `str(error)` contains `event_id` and `unique constraint`.
- `str(error.orig)`, the driver message alone, does not contain `event_id`.
- PostgreSQL reports `psycopg.errors.UniqueViolation`, SQLSTATE `23505`, with `diag.constraint_name == "uq_event_run_sequence"`.

## Fix

`src/ai_eval_platform/ingestion/delivery_classifier.py`:
- **`violated_constraint(error)`** reads only the driver error (`error.orig`), never the SQL text or the parameters, in this order:
  1. `orig.diag.constraint_name` (psycopg on PostgreSQL);
  2. the first line of the driver message, `constraint "<name>"` (the PostgreSQL message form);
  3. the SQLite driver message `UNIQUE constraint failed: <table.column, …>`, mapped by its exact column list: `events.event_id` → `events_pkey`, `events.run_id, events.sequence_number` → `uq_event_run_sequence`. Any other list gives `None`.
- **`classify(error, *, event=None)`** classifies an `IntegrityError` by that constraint:

  | Constraint | Envelope | Decision |
  |---|---|---|
  | `events_pkey` | any | ACCEPT "Duplicate event ignored safely." (case 1) |
  | `uq_event_run_sequence` | `sequence_number` supplied, or no envelope given | DLQ "Sequence conflict: …", `code = EVENT_SEQUENCE_CONFLICT` (case 2) |
  | `uq_event_run_sequence` | `sequence_number` is `None` (the platform allocated `max()+1`) | RETRY "Sequence number allocated by the platform lost a race …" (case 3) |
  | anything else, or not identifiable | any | DLQ "Permanent constraint violation.", code unchanged (case 4) |

- **`DeliveryDecision`** gained an optional `code` (default `None`). The string-matching `_is_duplicate_event` was removed; it had no other caller.

`src/ai_eval_platform/ingestion/kafka_consumer.py`:
- passes the validated envelope: `classify(error, event=event)`;
- dead-letters with `decision.code or self._code_for(error)`, so only the sequence conflict changes its DLQ code; every other DLQ code is unchanged.

A retried record goes back to the main topic with its original bytes (`RetryDispatcher._forward`). The main consumer then allocates `max()+1` again in a new transaction, so the retry gets a new number. Exhausted retries still go to the DLQ (`RETRY_EXHAUSTED`), as before.

Not changed (out of scope): migrations, `uq_event_run_sequence`, event types, the producer contract, and `EventRepository`.

## Other code that decides from `str()` of an error

I searched `src/`, `tools/` and `docker/` for `in str(…)`, `str(…).lower()`, `str(….orig)`, `.diag`, `sqlstate`/`pgcode`, string tests for `duplicate`/`unique`/`violat`/`constraint`/`deadlock`/`serialization`, and every `except IntegrityError` / `DBAPIError` / `OperationalError` / `SQLAlchemyError`. `src/ai_eval_platform/scratchpad/` was excluded; `archive/` is not code.

| Place | What it does | Database error? | Action |
|---|---|---|---|
| `ingestion/delivery_classifier.py` `_is_duplicate_event` | the bug | yes | fixed (removed) |
| `ingestion/dlq.py` `_safe_message` | uses `str(error.orig)` as the DLQ **message** text; it decides nothing | yes, message only | none needed |
| `infrastructure/kafka/producer.py:136` `_map_enqueue_error` | `"topic" in str(exc).lower() and "not" in …` picks permanent versus retryable | no: a Kafka client error | reported only (not a database error, not in `ingestion/`) |
| `release/statistical_gate.py:281` | `"scale_violation" not in str(exc)` on a `ValueError` | no | reported only |
| `deployment/deployer.py` (2 handlers), `release/service.py` (5), `orchestration/api_trigger.py` (2), `storage/repositories.py` (3), `storage/validation_registry.py` (1) | catch `IntegrityError`; each re-reads the database state or raises its own error. Some put `{exc}` in a message. | yes | none decides from the text; no change |

## Tests

### SQLite: `tests/ingestion/test_sequence_conflict.py` (16 tests)

Every `IntegrityError` comes from a real insert through the real `EventRepository`. The consumer is the real `KafkaEventConsumer` with the real router and handlers (`tests/ingestion/test_ingestion_db.build_db_consumer`). The retry path uses the real `RetryConsumerLoop` and `RetryDispatcher`, forwarding back to the real consumer. Each test checks where the event ended (stored, retry topic or DLQ), and `test_no_event_is_ever_lost` asserts exactly one of these for all four cases.

| Case | Classifier | Consumer | Retry consumer |
|---|---|---|---|
| cause | `test_the_old_predicate_matched_every_sequence_conflict` | | |
| 1 | `test_classifier_same_event_id_is_accepted` (real `events.event_id` violation) | `test_consumer_redelivered_event_id_is_accepted_and_stored_once` | |
| 2 | `…_supplied_sequence_conflict_goes_to_the_dlq`, `…_without_context_goes_to_the_dlq` | `test_consumer_supplied_sequence_conflict_is_dead_lettered` (DLQ code `EVENT_SEQUENCE_CONFLICT`, stage `persistence`) | `test_retry_consumer_supplied_conflict_on_a_retried_record_is_dead_lettered` |
| 3 | `test_classifier_allocated_sequence_conflict_is_retried` | `test_consumer_allocated_sequence_conflict_is_retried_with_a_new_number` (retry, forward, stored with number 2) | `test_retry_consumer_second_lost_race_is_retried_again` (attempt 2, then stored with number 3) |
| 4 | `test_classifier_other_integrity_violation_goes_to_the_dlq` (real `runs.run_id` violation) | `test_consumer_other_integrity_violation_is_dead_lettered` | |
| all | | `test_no_event_is_ever_lost[same_event_id, supplied_conflict, allocated_conflict, other_violation]` | |

On SQLite, case 3's lost race is produced by making `next_sequence_number` return a stale value once, because one in-memory connection cannot run two writers. The insert, the `IntegrityError` and the retry allocation are real. The race with two real sessions runs on PostgreSQL.

### PostgreSQL: `tests/integration/test_postgres_sequence_conflict.py` (7 tests, gated by `DATABASE_URL`)

Each test runs on a freshly created and migrated database:
- the driver names `uq_event_run_sequence`, and the old rule would have matched;
- classifier: DLQ for a supplied number, RETRY for an allocated one, DLQ for `runs_pkey`;
- consumer: a redelivered event is stored once; a supplied conflict is dead-lettered;
- **case 3 with two real concurrent sessions:** two consumers in two threads both allocate `max()+1` and meet at a barrier before inserting. One stores; the other blocks on the uncommitted row, gets `UniqueViolation` and is classified RETRY. After forwarding through the retry dispatcher it is stored with number 2.

### Before the fix

The run gave `10 failed, 6 passed`.
- **Failed on behaviour (7):** the classifier without context, the supplied and the allocated consumer cases, the two retry-consumer cases, and `test_no_event_is_ever_lost[supplied_conflict]` / `[allocated_conflict]`. Each failed with `ACCEPT … 'Duplicate event ignored safely.'`, or with `set()`, meaning the event ended in none of the three places.
- **Failed on the missing API (3):** three classifier tests that pass `event=` failed with `TypeError: classify() got an unexpected keyword argument 'event'`, because the parameter did not exist yet. That is not the bug itself. Cases 2 and 3 failed on behaviour through the consumer and the retry consumer.
- **Passed (6):** the regression guards, which assert behaviour that was already correct: the same `event_id` (classifier, consumer, and the no-loss check), other violations through the consumer (the no-loss check and its DLQ code), and the cause check.

One test-helper bug was fixed before this run was recorded: the DLQ helper first read only `raw`, but a parsed event is stored under `event`.

## Verification

Interpreter: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe` (Python 3.12.0). All runs happened after the final code and test change; only this report was written afterwards.

| Check | Label | Evidence |
|---|---|---|
| New SQLite tests before the fix | TESTED AND FAILED (as intended) | `10 failed, 6 passed`, reasons above |
| New SQLite tests and `test_consumer_offsets.py` after the fix | TESTED AND PASSED | `38 passed`. The existing `test_duplicate_event_is_accepted_without_dlq` (hand-built `events_pkey` error) still passes, through the quoted-name rule. |
| `tests/ingestion`, `DATABASE_URL` unset | TESTED AND PASSED | `195 passed in 7.38s` |
| Full suite, `DATABASE_URL` unset | TESTED AND PASSED | `6078 passed, 128 skipped, 21 xfailed, 5 warnings in 1595.75s`, EXIT=0. Against the previous run (6062 / 121): +16 SQLite tests; +7 skips for the new PostgreSQL file |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | `RESULT: OK` |
| Ruff CI gate (`--select F821 --exclude src/ai_eval_platform/scratchpad src tests tools`) | TESTED AND PASSED | `All checks passed!` |
| Ruff F401/F821/F841 on changed files | INSPECTED ONLY | 2 findings, both unused imports already present in `kafka_consumer.py` (`FailureInfo`, `signal`); not introduced here, left alone |
| PostgreSQL: the bug with the old logic | TESTED AND FAILED (the bug reproduced, as intended) | A verbatim copy of the old rule, through the real consumer on a fresh migrated database. Case 2: `action=accept reason='Duplicate event ignored safely.' fates(evt-2)=[]`. Case 3, two concurrent sessions: the loser `action=accept reason='Duplicate event ignored safely.' fates=[]`; 1 row stored. |
| PostgreSQL: the fix, same inputs | TESTED AND PASSED | Case 2: `action=dlq`, `fates(evt-2)=['dlq']`, code `EVENT_SEQUENCE_CONFLICT`. Case 3: one `accept` / `['stored']`, one `retry` / `['retry']`. |
| PostgreSQL: driver identification | TESTED AND PASSED | `psycopg.errors.UniqueViolation`, SQLSTATE `23505`, `diag.constraint_name: uq_event_run_sequence`; `str(error)` contains `event_id: True`; `str(error.orig)` contains `event_id: False` |
| PostgreSQL: `tests/integration/test_postgres_sequence_conflict.py` | TESTED AND PASSED | `7 passed in 57.25s`, including the two-session race and the retry stored with number 2 |
| PostgreSQL: every gated module (22: the 21 earlier plus the new file), new empty database | TESTED AND PASSED | `116 passed, 13 skipped in 670.78s`, EXIT=0. The 13 skips need a Kafka broker (7 e2e, 6 real-Kafka). 116 = the earlier 109 + 7 new. |
| Kafka broker behaviour | NOT TESTED | no broker; the retry and DLQ topics are the `RecordingProducer` double |
| Keeping both conflicting events (phase 3A of `docs/contracts/next_stage_plan.md`) | NOT TESTED | out of scope; this is the interim behaviour |

### PostgreSQL container (procedure of `docs/reports/postgres_path_repair.md`)

- **Container:** one new disposable container `sq-seq-pg`, image `postgres:17` (PostgreSQL 17.12, Debian 17.12-1.pgdg13+1), published on `127.0.0.1:55496` (free port found by probing). Data on tmpfs; 0 mounts.
- **Password:** random (`secrets.token_hex`), in an env file and a connection file under `%LOCALAPPDATA%\Temp\sqpg\`, never printed. The driver replaced it with `***` in all captured output.
- **Databases:** `sq_proof` (the old-versus-new proof; each scenario creates and drops its own migrated database through `fresh_database`) and `sq_tests` (the gated tests).
- **Log scan:** 0 password occurrences in the 4 driver log files (including the container log taken before removal) and 0 in the session scratchpad.
- **Cleanup:** removed with `docker rm -f sq-seq-pg`, and the secret folder was deleted (absent afterwards).
- **Other containers:** `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched; `docker ps -a` afterwards lists only those two, both up.
- `../aep-signals` and `../aep-conformance` were not read or touched.

## Choices made without asking

1. **A sequence conflict without an envelope goes to the DLQ.** `classify(error)` without `event` cannot tell case 2 from case 3. The DLQ is never silent and never loops; RETRY could loop until exhausted. The only production caller, the consumer, always passes the envelope.
2. **An unidentifiable constraint goes to the DLQ** (case 4), including a SQLite unique violation on any column list other than the two known ones.
3. **A quoted constraint name in the driver message is accepted when `diag` is absent.** This covers a driver error without diagnostics, such as the existing hand-built test's plain `Exception`. It is the first line of `str(error.orig)`, never the SQL text.
4. **The DLQ code `EVENT_SEQUENCE_CONFLICT`** is carried by the new optional `DeliveryDecision.code`. It names the conflict in the DLQ record's `failure.code`, where operators look. The human-readable reason is in the classifier decision; the DLQ message stays the scrubbed driver message.
5. **`events_pkey` stays ACCEPT.** The `ON CONFLICT (event_id)` insert does not raise it, but other insert paths (`EventRepository.create`) can, and then the row already exists.
6. **On SQLite, case 3 is a simulated stale allocation**; the real two-session race is the PostgreSQL test.
7. **The old logic was reproduced on PostgreSQL with a verbatim copy in a script outside the repository**, not by reverting repository code. The repository keeps a cause check instead (`test_the_old_predicate_matched_every_sequence_conflict` and its PostgreSQL counterpart): the old rule's own conditions hold on a real sequence-conflict error.
