# Job trace propagation: API request to worker job (2026-12-25)

Goal: the worker span `evaluation.job` is a child of the API span `http.request` and shares its `trace_id`. The API and the worker are separate processes, and their only link is the `plan_executions` row, so the W3C `traceparent` of the request is stored on that row when the pending job is created and read back by the claim. No job, lease, retry or release-decision behaviour changed.

## Files

| File | Change |
|---|---|
| `src/ai_eval_platform/migrations/0023_job_trace_context.sql` | new: `ALTER TABLE plan_executions ADD COLUMN IF NOT EXISTS traceparent VARCHAR(64);` with a header in the style of `0016`. Nullable, no default. |
| `src/ai_eval_platform/migrations/expectations.json` | new `0023` entry in the shape of `0016`: checksum `b9a12d1dee6d61c2cc7b8603bd7a46caf6fe3e8684bd0571676e18c160a36a1f` (from `ai_eval_platform.migrations.discovery.read_migration`), object `column plan_executions.traceparent`. No existing entry changed. |
| `src/ai_eval_platform/storage/models.py` | `PersistedPlanExecution.traceparent`: `String(64)`, nullable, next to `lease_token` |
| `src/ai_eval_platform/orchestration/api_trigger.py` | `_create_execution` sets `traceparent=_request_traceparent()` on the pending row, in the same session and transaction as the job, its matrix and its component states. `_request_traceparent` reads `current_trace_headers().get("traceparent")`. |
| `src/ai_eval_platform/storage/repositories.py` | `PersistedPlanExecutionRepository.last_claim_traceparents`, initialised, reset at the start of every `claim_jobs` call and filled for every claimed row, exactly like `last_claim_tokens` |
| `src/ai_eval_platform/worker/evaluation_worker.py` | `_claim_traceparents` per execution id, filled by `claim`. `_attempt` removes the entry when the attempt starts and passes `headers={"traceparent": ...}` to `span("evaluation.job", ...)`. `release_claim` also removes it. |
| `tests/observability/test_job_trace_propagation.py` | new, 11 tests (section "Tests") |
| `tests/migrations/test_job_trace_context_migration.py` | new, 5 tests for 0023 |
| `tests/worker/test_job_claim_postgres.py` | 1 new PostgreSQL test: the claim returns each job's traceparent and resets on the next claim |
| 4 existing tests | changed because 0023 is now the latest migration (section "Changed expectations") |

`release/service.py` is unchanged: executions it creates have no API span and keep NULL. No existing migration was edited. No code comment was added.

## Tests

`tests/observability/test_job_trace_propagation.py` uses the existing session-scoped `otel_spans` fixture (in-memory exporter). Every job is created through the real `POST /api/v1/evaluations/trigger` route of `create_app()` (through `TestClient`, so the real `ObservabilityMiddleware` opens `http.request`). It is executed by the real `EvaluationWorker` and `ApiTriggerService` against the loopback agent server and stub judge of `tests/api/test_release_routes.py`, on the shared in-memory SQLite fixture.

| Brief | Test | What it asserts |
|---|---|---|
| a | `test_the_job_span_is_a_child_of_the_request_span` | the stored traceparent carries the request's trace id; the job completes; `evaluation.job` has the request's `trace_id`, and its parent span id is the `http.request` span id |
| b | `test_a_job_without_traceparent_runs_and_starts_a_new_trace` | with the column set to NULL, the job completes, the span has no parent and a different trace id |
| c | `test_a_malformed_traceparent_never_stops_the_job` (4 parameters: free text, non-hex ids, all-zero ids, empty string) | the job completes; the span has no parent and a new trace id |
| d | `test_a_retry_is_a_new_span_in_the_same_trace_with_the_same_parent` | the first attempt raises, giving `retry_pending`, and the second completes; two `evaluation.job` spans with different span ids, both in the request's trace with the request span as parent |
| e | `test_a_duplicate_trigger_keeps_the_stored_traceparent` | a second trigger for the same version returns the same execution id from a different trace; the stored traceparent is unchanged and still names the first request's trace |
| f | `test_two_jobs_claimed_together_keep_their_own_traces` | two agents, two requests, one `run_once` with `batch_size=2` claims both; each job span has its own request's trace id and parent |
| f, leak | `test_claimed_traceparents_do_not_leak_between_jobs` | after `release_claim` the entry is gone; after `run_once` the worker map is empty |
| g | `test_without_opentelemetry_the_api_stores_null_and_the_worker_runs` | with `tracing.HAS_OPENTELEMETRY` false, the stored value is NULL, the job completes and no job span is exported |

For d, the test subclasses `ApiTriggerService` so that the first `execute` raises (`FailFirstAttempt`); the worker, its retry policy and the claim are real.

**Before the implementation (observed failing for the right reason):** `11 failed in 25.06s`.
- a, e, g failed with `AttributeError: 'PersistedPlanExecution' object has no attribute 'traceparent'`.
- b and c failed with `sqlalchemy.exc.CompileError: Unconsumed column names: traceparent`.
- d and f failed on the trace assertion: the worker span had a new trace id (for example `assert 2855...2162 == 1935...7926`). The retry and the two-job claim themselves worked.
- The leak test failed with `AttributeError: 'EvaluationWorker' object has no attribute '_claim_traceparents'`.

**After the implementation:** the same 11 tests, with the 5 new migration tests and the 0022 test: `23 passed`.

## Changed expectations (0022 is no longer the latest migration)

I searched all of `tests/` for `0022`, `"22"`, `[-1]`, `latest` and hard-coded counts of 22 or 23. Four tests needed changes; no other test pins the latest migration or the file count.

| File | Change | Reason |
|---|---|---|
| `tests/migrations/test_judge_validation_registry_migration.py` | `test_0022_follows_0021_is_the_latest_and_its_checksum_matches` renamed to `test_0022_follows_0021_is_followed_by_0023_and_its_checksum_matches`; `versions[-1] == "0022"` replaced by `versions[index("0022") + 1] == "0023"` | 0022 is no longer the last file. The "latest" assertion moved to the new 0023 test (`versions[-1] == "0023"`), so nothing is asserted less. This is the same pattern the 0021 test uses for "followed by 0022". |
| `tests/integration/test_postgres_migration_bootstrap.py` | `"0023_job_trace_context.sql"` appended to the exact file list; the `APP_TABLES` comment now says `0000`-`0023` | The list pins every packaged file. `APP_TABLES` stays 64, because 0023 adds a column, not a table (confirmed on PostgreSQL: 64 public tables). |
| `tests/integration/test_postgres_statistical_gate_evidence.py` | `applied_versions[-1] == "0022"` → `"0023"` | The full chain now ends at 0023. The assertion that every discovered version was applied is unchanged. |
| `tests/integration/test_postgres_semantics_4_release.py` | same | same |

## Verification

Interpreter: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe` (Python 3.12.0). OpenTelemetry 1.44.0 (`opentelemetry-api`, `-sdk`, `-exporter-otlp-proto-grpc`) was already installed, and all `[otel]` modules imported (Step 0), so the tracing tests ran and did not skip. Every run below happened after the final code and test change; only this report was written afterwards.

| Check | Label | Evidence |
|---|---|---|
| Step 0: `[otel]` packages importable | TESTED AND PASSED | `opentelemetry.trace`, `opentelemetry.sdk.trace`, `opentelemetry.exporter.otlp.proto.grpc.trace_exporter`, `opentelemetry.propagate`: OK |
| New tests fail before the implementation | TESTED AND FAILED (as intended) | 11 failed, reasons above |
| Ruff CI gate (`--select F821 --exclude src/ai_eval_platform/scratchpad src tests tools`) | TESTED AND PASSED | `All checks passed!` |
| Ruff F401/F821/F841 on the changed files | INSPECTED ONLY | 1 finding: the unused `Agent` import in `api_trigger.py`, already recorded as pre-existing in `postgres_path_repair.md`; left alone |
| `tests/observability tests/worker tests/migrations`, `DATABASE_URL` unset | TESTED AND PASSED | `367 passed, 6 skipped, 5 warnings in 46.04s`; the 6 skips are PostgreSQL-gated |
| Full suite, `DATABASE_URL` unset | TESTED AND PASSED | `6062 passed, 121 skipped, 21 xfailed, 5 warnings in 1558.48s`, EXIT=0. Against the previous run (6046 passed, 120 skipped): +11 trace tests +5 migration tests = 6062; +1 skip, the new PostgreSQL claim test |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | `RESULT: OK`, EXIT=0 |
| PostgreSQL: `migrate --check` on an empty database | TESTED AND PASSED | exit 1, pending list ends with `0023 job_trace_context` |
| PostgreSQL: `migrate` from empty, then `--check`, then `migrate` again | TESTED AND PASSED | `applied 24 migration(s); 0 already applied; lock=postgresql-advisory.`; `all migrations applied.`; `applied 0 migration(s); 24 already applied` |
| PostgreSQL: migrate from 0022 | TESTED AND PASSED | chain `0000`–`0022` applied through `MigrationRunner(directory=<copy without 0023>)`, giving 23 applied; then `--check`: `pending: 1 … 0023`; `migrate`: `applied 1 migration(s); 23 already applied`; `--check`: `all migrations applied.` |
| PostgreSQL: 0023 against the live schema | TESTED AND PASSED | in both databases `information_schema.columns` gives `('character varying', 64, 'YES', None)`; ledger 24 rows `0000`–`0023`; 64 public tables; `MigrationRunner.verify()` returns `()` |
| PostgreSQL-gated tests: all 21 gated modules, new empty database | TESTED AND PASSED | `109 passed, 13 skipped in 714.52s`, EXIT=0. All 13 skips need a Kafka broker (7 in `tests/e2e/test_kafka_to_postgres.py`, 6 in `tests/integration/test_real_kafka_integration.py`). 122 tests collected; one of them also passes without `DATABASE_URL`, which is why the unset run shows 121 skips. |
| PostgreSQL claim returns the traceparent | TESTED AND PASSED | `tests/worker/test_job_claim_postgres.py`: `5 passed` (4 existing + `test_a_claim_returns_each_jobs_traceparent_and_resets_on_the_next_claim`, which takes the `FOR UPDATE SKIP LOCKED` branch) |
| Kafka behaviour | NOT TESTED | no broker |
| A real OTLP exporter or collector | NOT TESTED | only the in-memory exporter was used |
| No change to job, lease, retry or decision behaviour | INSPECTED ONLY | the only changed lines add the column, the stored value, the claim map and the span headers; existing worker, lease-fencing and release tests pass unchanged |

Gated-module selection: the 21 modules are every test file whose skip in the unset full run names `DATABASE_URL` or `KAFKA_*`. Eight more files mention `DATABASE_URL`, but only to set or unset it in configuration tests; they are not gated and ran in the full suite.

### PostgreSQL container (procedure of `docs/reports/postgres_path_repair.md`)

- **Container:** one new disposable container `jt-trace-pg`, image `postgres:17` (PostgreSQL 17.12, Debian 17.12-1.pgdg13+1), published on `127.0.0.1:55495` (free port found by probing). Data on tmpfs; `docker inspect` showed 0 mounts.
- **Password:** random (`secrets.token_hex`), written to an env file and a connection file in `%LOCALAPPDATA%\Temp\jtpg\`, never printed. The driver script replaced it with `***` in all captured output.
- **Databases:** three new empty databases: `jt_empty` (migrate from empty), `jt_from22` (migrate from 0022) and `jt_tests` (the gated tests).
- **Log scan:** 10 files in the driver's log folder (migration logs, test logs, and the container log taken just before removal) were scanned, and the password occurred 0 times. The glob for the session scratchpad probably matched nothing; those files only ever received the driver's already-redacted output, but they were not scanned before the password was deleted.
- **Cleanup:** removed with `docker rm -f jt-trace-pg`, and the secret folder was deleted (`ls` reports it absent).
- **Other containers:** `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched; afterwards `docker ps -a` lists only those two, both up.

## Choices made without asking

1. **Length guard at intake.** `_request_traceparent` stores NULL when the propagator returns a value that is not a string, is empty, or is longer than 64 characters. A version-00 traceparent is 55 characters, so this never drops a valid one. It means a future, longer traceparent format can never make the pending-job insert fail.
2. **Malformed values are left to the propagator.** The worker does not validate the stored value. `TraceContextTextMapPropagator.extract` ignores an invalid traceparent, so the span becomes a new root (tests b and c). An empty stored string gives no headers at all.
3. **`release_claim` removes the entry unconditionally**, at its start, even when it returns `False`. The fencing token is only removed on success, but leaving a traceparent behind is what the brief forbids, and the entry has no effect on fencing.
4. **The retry test injects the failure in the service, not in the agent.** A failed agent call is recorded as a measurement failure and still produces a decision, so it would not exercise the worker's retry path. A one-time exception from `execute` is the smallest change that does.
5. **Fixture import without a `# noqa` comment.** The new test module binds `engine` and `session_factory` from `tests.release.conftest` by assignment, so it has no code comment.
6. **One extra test beyond a–g**: the leak check, which asserts that `release_claim` and `run_once` leave no entry behind.

## Out of scope (reported only)

- **`tracestate` is not stored**, only `traceparent`. Vendor trace state set on the request does not reach the worker.
- **The Dockerfile does not install the `otel` extra** (`docker/Dockerfile` installs `.[api,kafka,migrations]`), so a container built from it has no OpenTelemetry. The API then stores NULL and the worker starts no spans (test g).
- **Jaeger** (or any collector) is not configured or tested.
- **No worker service in Compose**: `docker-compose.yml` still has no evaluation-worker service.
- **The trace is not passed to the agent over HTTP.** `HttpAgentInvoker` does not inject `traceparent` into its requests, so the agent's own spans, if any, are not joined to the job's trace.
