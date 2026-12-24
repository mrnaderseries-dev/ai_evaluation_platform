# PostgreSQL path repair (2026-12-22)

This is approved work on code from before Phase 2c: owner decisions 1–3 from `docs/reports/R10_phase2c_slice7.md`, items A–F. The unattended rules of `docs/reports/R10_phase2c_plan.md` §0c applied.
- Snapshot: `/mnt/c/Users/user/R10_2c_snapshots/pgrepair/`, holding pre-change copies of every modified file plus `NEW_FILES.txt`.
- Phase 2b was not started, and the statistical gate is still off by default.

## Result

| Item | Status |
|---|---|
| A. Migration runner sends SQL without a parameter collection | TESTED AND PASSED (failing first on SQLite and PostgreSQL) |
| B/C. PostgreSQL helpers use the packaged chain through the real runner | TESTED AND PASSED |
| D. `pending: 13` replaced by the packaged count | TESTED AND PASSED |
| E. 2-case seed below the floor | Cause confirmed by printed rule id; TESTED AND PASSED |
| F. `AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE`, `AI_EVAL_POLICY_UNGATED_METRICS` | TESTED AND PASSED (failing first) |
| Further failures found after A–E | Four fixed (two stale fixtures, two product races); one reported, not fixed (see "Remaining failure") |
| Shipped `ai-eval-platform-migrate` on empty PostgreSQL: apply, `--check`, re-apply | TESTED AND PASSED |
| All PostgreSQL-gated tests | 183 passed, 1 failed, 13 skipped (Kafka). TESTED AND FAILED for the one test explained below |
| Ruff CI gate, `import_check`, full suite without `DATABASE_URL` | TESTED AND PASSED |

## A. Migration runner

- **Cause:** `MigrationRunner` executed every statement with `connection.exec_driver_sql(statement)`. In SQLAlchemy 2.0.51 that calls `dialect.do_execute(cursor, statement, ())`, passing an empty parameter tuple. psycopg 3 then parses `%` sequences as placeholders (`only '%s', '%b', '%t' are allowed as placeholders, got '%I'`), and psycopg2 fails similarly.
- **Verification of the option first** (SQLite spy on the dialect hooks, installed SQLAlchemy 2.0.51):
  - without the option: `('do_execute', "select 'a%' like 'a%'", ())`;
  - with `execution_options={"no_parameters": True}`: `('no_params', …)`, i.e. `do_execute_no_params`, which is `cursor.execute(statement)` with no parameter collection.
- **Fix** (`src/ai_eval_platform/migrations/runner.py`):
  - new `MIGRATION_STATEMENT_OPTIONS = {"no_parameters": True}` and `_execute_migration_statement(connection, statement)`;
  - used at exactly the three migration-statement call sites: transactional, non-transactional autocommit on PostgreSQL, and per-statement transaction elsewhere.
- **Unchanged:** the SQL text (no escaping or rewriting); ledger, lock and validation queries; transactions; the advisory lock; checksums. No migration file changed, so no checksum changed.
- **Failing-first tests:**
  - `tests/migrations/test_runner_driver_parameters.py` (SQLite, 4 tests):
    - parametrised over transactional and `no-transaction`, a spy proves that every migration statement reaches the driver through `do_execute_no_params`, byte-identical to the split statement. The statements include `LIKE 'a%'`, `'format(''%I'', x) %s %(name)s %%'` and `'b%I'`. Both cases failed before the fix (`with_parameters … ()`).
    - literal meaning: `LIKE 'a%'` selects `a%` and `abc`, and the marker string survives unchanged;
    - the ledger checksum equals the file checksum.
    - The last two passed before the fix too, because SQLite's `qmark` style ignores `%`. They are behaviour guards.
  - `tests/integration/test_postgres_runner_percent_sql.py` (PostgreSQL, 2 tests):
    - a PL/pgSQL function returning `format('%I', name)` followed by `LIKE 'a%'`, transactional and `no-transaction`;
    - asserts `pct_quote('Mixed Case') = '"Mixed Case"'`, that `prosrc` still contains `format('%I', name)`, and the `LIKE` result;
    - both failed before the fix with the psycopg placeholder error.

## B/C. Who uses the top-level `migrations/` directory

The top-level `migrations/` holds `0000`–`0012` and `expectations.json`. Its 13 SQL files are byte-identical to the packaged ones, and `0013`–`0020` exist only in the package. It was not deleted. Every reference found:

| Reference | Kind | Action |
|---|---|---|
| `tests/integration/postgres_support.py` `MIGRATIONS_DIR`, `migration_files()`, `apply_migrations()` | PostgreSQL helper used by the bootstrap, concurrency, idempotent-insert and Kafka e2e tests | Repointed: `MIGRATIONS_DIR = DEFAULT_MIGRATIONS_DIR`. `apply_migrations(url)` now runs `MigrationRunner(engine, directory=MIGRATIONS_DIR).upgrade()`. `apply_migrations(url, files)` (used only to re-apply the idempotent files) re-executes them with the package's `split_statements` and `no_parameters`, because the runner's ledger forbids re-applying. |
| `tests/integration/test_postgres_release_deployment.py::test_repeatable_migrations_apply_more_than_once` | PostgreSQL test reading `REPO_ROOT/migrations/0005…0010` | Repointed to `DEFAULT_MIGRATIONS_DIR`; the files are identical |
| `tests/storage/test_run_lifecycle_postgres.py` `MIGRATION_PATH` | PostgreSQL test reading `0001` | Repointed to `DEFAULT_MIGRATIONS_DIR` (unused `Path` import removed; CRLF kept) |
| `tests/migrations/test_discovery.py` `MIGRATIONS` | SQLite unit tests of "the repository's own chain" | Not a PostgreSQL helper; left as is. **Note:** these two tests still validate the stale top-level copy, not the packaged chain. |
| `tests/storage/test_run_lifecycle_migration.py` `MIGRATION_PATH` | SQLite test reading `0001` | Not a PostgreSQL helper; left as is (identical content) |
| `src/ai_eval_platform/migrations/runner.py` `_migrations_package_dir()` | Runner fallback to `parents[2]/"migrations"` only when the package `migrations` directory is missing | Unchanged. In this checkout and in the wheel, the package directory exists, so the fallback is not used. |
| `build/lib/...` | Stale build artefact | Not touched |

## D and E

- **D:** `tests/integration/test_postgres_migrate_entrypoint.py` `EXPECTED_MIGRATIONS = 13` became `len(discover(DEFAULT_MIGRATIONS_DIR))`, which is 21. The assertions that use it are unchanged.
- **E:**
  - The rule id was printed first, with a scratchpad pytest plugin outside the repository that wraps `ReleaseEvaluationService.run`: `RULE_ID_PROBE outcome=inconclusive rule_id=evaluation_sample_below_floor`.
  - `pg_seeded` now seeds 10 cases (the same 10 arithmetic cases as the SQLite release fixture; `case_count=10`). `MIN_RELEASE_CASES = 5` was not changed.
- **The same cause in the shared helper:**
  - `postgres_support.seed_release_data` also seeded 2 cases, and six concurrency tests failed with an `inconclusive` decision.
  - The probe printed the same rule id (`evaluation_sample_below_floor`) for `test_promotion_racing_rollback_cannot_both_win`.
  - Fixed the same way (10 cases).

## Further failures exposed after A–E

Once setup worked, failures that had been hidden behind setup errors appeared. Each was investigated:

| Test(s) | Cause | Action |
|---|---|---|
| `tests/observability/test_gauges_postgres.py` (1), `tests/worker/test_job_claim_postgres.py` (4) | The fixtures create only `evaluation_plans` and `plan_executions`, which since 0013/0014 have a `tenant_id` foreign key to `tenants`: `relation "tenants" does not exist` | Fixed: the fixtures also create `Tenant.__table__`, first. Stale fixture, no assertion changed. |
| `test_api_postgres_intake.py::test_pg_restart_keeps_the_pending_job_then_a_worker_produces_a_decision` | Stored `error_message`: `The completion barrier is not satisfied … unmeasured:retrieval` (candidate and empty baseline). The seed had 1 case (also below the floor) without `evaluation_criteria.expected_context_sources`, so the retrieval evaluator cannot measure. The SQLite counterpart `test_the_lifespan_builds_citations_and_context_into_a_decision` seeds 5 cases with `expected_context_sources: ["doc-1"]` and reaches `allowed`. | Fixed: the PostgreSQL seed now matches (5 cases, the same criteria). The product behaviour is correct (fail closed). |
| `test_api_postgres_intake.py::test_pg_concurrent_intake_does_not_queue_two_jobs` (intermittent: passed once, failed once on fresh databases) | **Product race 1:** `ReleaseEvaluationService.persist_plan` did a check-then-insert on the deterministic `plan_id`. The losing concurrent request got `UniqueViolation evaluation_plans_pkey` → `ReleasePersistenceError` instead of reusing the plan. | Fixed (`release/service.py`): on `IntegrityError` it rolls back, re-reads, and applies the same content-hash and tenant checks as the normal path (shared `_reusable_plan`). Failing-first SQLite tests: `tests/release/test_persist_plan_race.py` (3; all failed before). |
| Same test, after race 1 was fixed (1 of 5 repetitions failed) | **Product race 2:** `ApiTriggerService._ensure_baseline_version` did a check-then-insert of the synthetic `empty-baseline-<agent>` version: `UniqueViolation agent_versions_pkey` | Fixed (`orchestration/api_trigger.py`, CRLF kept): flush inside `try`; on `IntegrityError` it rolls back and accepts the concurrent row only if it has the same `agent_id`, `status="internal-baseline"` and `tenant_id`; otherwise it re-raises. Failing-first SQLite tests: `tests/release/test_empty_baseline_race.py` (3; the race test failed before; the conflicting-row and create-once guards passed). After the fix, the PostgreSQL test passed 10 of 10 repetitions. |

Both races predate Phase 2c: the functions are identical to the pre-Phase 2c snapshots. The fixes follow the pattern the service already uses for concurrent decisions.

## Remaining failure (reported, not fixed)

`tests/integration/test_postgres_concurrency_phase6.py::test_concurrent_conflicting_component_results_are_refused` fails deterministically: `['refused:ci-build-a:BrokenBarrierError: ', 'refused:ci-build-b:BrokenBarrierError: ']`.

**Evidence:**
- The test's `_synchronise_first_state_lookup` makes each thread wait on a 2-party barrier (timeout 20 s) inside `EvaluationComponentStateRepository.find`.
- `ReleaseEvaluationService.record_component_result` first takes `PersistedPlanExecutionRepository(session).get_for_update(execution_id)`, a row lock on the execution, and only then calls `states.find(..., for_update=True)`.
- So thread A holds the execution lock and waits at the barrier, thread B blocks on the lock and never reaches the barrier, and the barrier breaks.
- The function is unchanged since before Phase 2c.

**Assessment:** this is not a product defect. The product serialises writers earlier, which is stricter than the test assumes, and the sibling `test_concurrent_identical_component_results_are_recorded_once` passes. Making the test pass means moving its synchronisation point (for example, the barrier before `get_for_update`). That changes what the test proves, so it is left for an owner decision rather than changed unattended.

## F. Environment variables

- **New in `src/ai_eval_platform/policy/engine.py`** (all exported):
  - `ENV_REVIEW_ON_CANDIDATE_CASE_FAILURE = "AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE"`
  - `ENV_UNGATED_METRICS = "AI_EVAL_POLICY_UNGATED_METRICS"`
  - `parse_review_on_candidate_case_failure` and `parse_ungated_metrics`
- **Parsing:**
  - review: exactly `true` or `false` after trimming;
  - ungated: comma-separated registered score metrics, with no empty entry and no repeat.
  - Unset or blank means unset, as for the existing variables.
- **Version rule:**
  - setting either variable requires an explicit `AI_EVAL_POLICY_VERSION`;
  - fail-closed choice: that version may not be 1.7.0 or 1.7.1, the default versions whose hashes are pinned.
- **Errors:**
  - they name the variable and, where useful, an entry position, never the value;
  - `PolicyRules` validation errors in this path are rewrapped as locations and error types only (`_policy_rules_from_variables`);
  - the older `AI_EVAL_POLICY_METRIC_THRESHOLDS` messages, which quote the entry, are unchanged.
- **Unset means today:** `rules_from_environment({}) == PolicyRules()`, with the default hash and the existing thresholded and gated hashes unchanged (tested).
- **Documented in:**
  - `docs/policy/rules.md`: new "Environment configuration" section; the slice 7 statement that the environment cannot set the flag was corrected;
  - `.env.example`: new commented "Release policy" section listing all five `AI_EVAL_POLICY_*` variables. None was documented before.
- **Tests:**
  - `tests/policy/test_policy_environment_variables.py` (30).
  - `tests/release/test_policy_environment_gated_release.py` (1): a complete gated policy built only by `rules_from_environment` (version, threshold, ungated metrics, review false, gate JSON with `statistically_ungated_metrics`) reaches ALLOWED under 3.0.0 on 100 cases with 80%/80% on the same cases.
  - Both files together, before the implementation: 24 failed, 7 passed. The release test was among the failures. The 7 passes were the unset/blank and unchanged-hash guards, plus two default-version refusal cases that passed only because the variables were not recognised yet. After: 31 passed.

## Changed existing test lines, with reasons

No assertion was weakened, deleted or skipped.

| File | Change | Reason |
|---|---|---|
| `tests/integration/postgres_support.py` | `MIGRATIONS_DIR` → packaged; `apply_migrations` through the runner; `seed_release_data` 2 → 10 cases (docstring updated) | B/C; E (floor of 5) |
| `tests/integration/test_postgres_migration_bootstrap.py` | `APP_TABLES` 46 → 58 (comment corrected: 57 chain tables plus the runner's `schema_migrations`); path B excludes `LEDGER_TABLE` from both catalogs | Inventory: the chain through 0020 and the real runner's ledger. The ledger is not ORM metadata, and the old raw path never created it. Every other path B assertion is unchanged and passes. |
| `tests/integration/test_postgres_migrate_entrypoint.py` | `EXPECTED_MIGRATIONS = len(discover(DEFAULT_MIGRATIONS_DIR))` | D |
| `tests/integration/test_postgres_release_deployment.py` | `pg_seeded` 2 → 10 cases (docstring updated); repeatable test reads `DEFAULT_MIGRATIONS_DIR` | E; B/C |
| `tests/storage/test_run_lifecycle_postgres.py` | `MIGRATION_PATH` → packaged; unused `Path` import removed | B/C |
| `tests/observability/test_gauges_postgres.py`, `tests/worker/test_job_claim_postgres.py` | also create `tenants` | Stale fixture since 0013/0014 |
| `tests/integration/test_api_postgres_intake.py` | seed 1 → 5 cases with `expected_context_sources` | Stale fixture; matches the SQLite counterpart |

## Verification (after the final change)

**Container:**
- one new disposable container `r10-pgrepair-pg` (`postgres:17`, PostgreSQL 17.12);
- `127.0.0.1:55492`, tmpfs data, 0 mounts;
- random password via env file, never printed; logs scanned and redacted (0 occurrences remained);
- removed with `docker rm -f r10-pgrepair-pg`, and the secret files deleted;
- `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched and are still running.
- Each full run used a newly created empty database, because the shared `postgres` database accumulated state between runs. One earlier run there produced a correct `MigrationValidationError` (unsafe upgrade over foreign tables) and a spurious duplicate-plan error.

| Check | Result | Label |
|---|---|---|
| `migrate --check` on an empty database (0 tables) | exit 1, `ledger: schema_migrations (absent)`, `pending: 21` | TESTED AND PASSED |
| `migrate` | exit 0, `applied 21 migration(s); 0 already applied; lock=postgresql-advisory.` | TESTED AND PASSED |
| `migrate --check` | exit 0, `all migrations applied.` | TESTED AND PASSED |
| `migrate` again | exit 0, `applied 0 migration(s); 21 already applied` | TESTED AND PASSED |
| Ledger and schema | `schema_migrations`: 21 rows, 21 distinct versions `0000`–`0020`; 58 public tables; `trg_statistical_gate_evidence_tenant_parent` present; the `enforce_tenant_parent` body still contains `%I` | TESTED AND PASSED |
| PostgreSQL-gated tests, 24 modules, after the last code change | **1 failed, 183 passed, 13 skipped in 384.28 s**. The 13 skips are the Kafka tests: 7 in `tests/e2e/test_kafka_to_postgres.py` (no broker) and 6 in `tests/integration/test_real_kafka_integration.py`. The failure is the barrier test above. | TESTED AND FAILED (1, explained) |
| Concurrent intake test repeated after both race fixes | 10 of 10 passed | TESTED AND PASSED |
| Before the repair (slice 7, for comparison) | 17 failed, 139 passed, 13 skipped, 26 errors | — |
| Ruff CI gate (`--select F821 --exclude src/ai_eval_platform/scratchpad src tests tools`) | `All checks passed!` | TESTED AND PASSED |
| Ruff F401/F821/F841 on the changed files | 4 unused imports reported (`Agent` in `api_trigger.py`; `Any`, `Session`, `get_engine` in `test_api_postgres_intake.py`). All four are identical in the pre-change snapshots, so they predate this work; left alone. | INSPECTED ONLY |
| `python -m tools.packaging.import_check` | `RESULT: OK` | TESTED AND PASSED |
| Full suite without `DATABASE_URL` | **2963 passed, 106 skipped, 0 failed in 526.63 s** | TESTED AND PASSED |

**Count reconciliation for the full suite:**
- Passed: 2963 = 2922 (slice 7) + 4 (runner parameters) + 30 (environment variables) + 1 (environment release) + 3 (plan race) + 3 (baseline race).
- Skipped: 106 = 104 + 2 new PostgreSQL percent tests.

## STATUS_REPORT.md diff

Only the PostgreSQL result was added; the file stays CRLF.

```diff
@@ -785,3 +785,17 @@
 - Operators should not re-persist a pre-fix `plan_id`; create a new plan with a
   new `plan_id` instead. This behavior is intentional and unchanged; it is
   covered by `tests/release/test_plan_hash_legacy.py`.
+
+## 10. PostgreSQL path verification, 2026-12-22
+
+Dated result on a disposable PostgreSQL 17.12 container (removed afterwards; no Kafka broker). Details and labels: `docs/reports/postgres_path_repair.md`.
+
+| Check | Result |
+|---|---|
+| `ai-eval-platform-migrate --check` on an empty database | exit 1, `pending: 21` |
+| `ai-eval-platform-migrate` | exit 0, `applied 21 migration(s); 0 already applied; lock=postgresql-advisory` |
+| `ai-eval-platform-migrate --check` after apply | exit 0, `all migrations applied.` |
+| `ai-eval-platform-migrate` again | exit 0, `applied 0 migration(s); 21 already applied`; ledger holds 21 distinct versions `0000`-`0020` |
+| PostgreSQL-gated tests (24 modules, `DATABASE_URL` set, fresh database) | `1 failed, 183 passed, 13 skipped in 384.28s` |
+
+The 13 skips are the Kafka tests (no broker). The one failure is `tests/integration/test_postgres_concurrency_phase6.py::test_concurrent_conflicting_component_results_are_refused`. Its barrier assumes both writers reach the component-state lookup, but `record_component_result` locks the execution row first, so the second writer blocks and the barrier times out. This is a test synchronisation issue, not a product defect, and was left for an owner decision. Before this repair, the shipped runner could not apply `0014_tenant_ownership.sql` on PostgreSQL (`%I` read as a driver placeholder).
```

## Files

**Modified** (pre-change copies in the snapshot):
- `src/ai_eval_platform/migrations/runner.py`
- `src/ai_eval_platform/policy/engine.py`
- `src/ai_eval_platform/release/service.py`
- `src/ai_eval_platform/orchestration/api_trigger.py` (CRLF)
- `tests/integration/postgres_support.py`
- `tests/integration/test_postgres_migration_bootstrap.py`
- `tests/integration/test_postgres_migrate_entrypoint.py`
- `tests/integration/test_postgres_release_deployment.py`
- `tests/integration/test_api_postgres_intake.py`
- `tests/storage/test_run_lifecycle_postgres.py` (CRLF)
- `tests/observability/test_gauges_postgres.py`
- `tests/worker/test_job_claim_postgres.py`
- `docs/policy/rules.md`
- `.env.example`
- `STATUS_REPORT.md` (CRLF)

**New:**
- `tests/migrations/test_runner_driver_parameters.py`
- `tests/integration/test_postgres_runner_percent_sql.py`
- `tests/policy/test_policy_environment_variables.py`
- `tests/release/test_policy_environment_gated_release.py`
- `tests/release/test_persist_plan_race.py`
- `tests/release/test_empty_baseline_race.py`
- this report

## Open for the owner

1. **`test_concurrent_conflicting_component_results_are_refused`:** accept moving its synchronisation point to before the execution lock, or redesign it.
2. **`tests/migrations/test_discovery.py`:** it still validates the stale top-level `migrations/` copy (0000–0012). Decide whether to repoint it to the packaged chain or remove the top-level copy.
3. **`README.md`** still states "19 SQL files `0000`–`0018`". It was not changed here; it is outside this task's scope.
