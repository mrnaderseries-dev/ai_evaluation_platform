# R10 Phase 2c, slice 7 (2026-12-22)

Decisions: `docs/reports/R10_phase2c_plan.md` §0e, appended verbatim. Snapshot: `/mnt/c/Users/user/R10_2c_snapshots/slice7/`, which holds the pre-change copies of every modified file plus `NEW_FILES.txt`.

## Result

| Item | Status |
|---|---|
| D2. No silently ungated metric | Implemented. TESTED AND PASSED (the engine tests failed first: 11 failed, 1 passed). |
| D3. Failed cases under a gated policy | Documented; end-to-end pair TESTED AND PASSED. Environment gap reported. |
| D4. Route catalog check for 2.0.0 | Left as is; the deployer check is documented. INSPECTED ONLY (the deployer tests already exist and pass). |
| D5. Tenant guard on 0020 | Trigger added. TESTED AND PASSED on PostgreSQL 17.12 via `psql`. The pytest versions are TESTED AND FAILED, because of a pre-existing runner defect (see D6). |
| D6. PostgreSQL verification | Done on a disposable container. The shipped runner cannot migrate an empty database: TESTED AND FAILED (pre-existing, not Phase 2c). All PostgreSQL failures trace to pre-Phase 2c code. |
| Focused tests, ruff, full suite, import_check | TESTED AND PASSED. |

The gate is still not enabled by default anywhere. Phase 2b and Phase 3 were not started.

## D2. No silently ungated metric

**Rules** (`src/ai_eval_platform/policy/statistical_gate.py`):
- New field `StatisticalGateRules.statistically_ungated_metrics: frozenset[str] = frozenset()`, serialised as a sorted list.
- Validation:
  - it must not overlap `gating_metrics`; the error names the overlapping metrics;
  - every name must have registered semantics;
  - every name must be a score metric (`is_score`).
- The score requirement is stricter than §0e, which asks only for registered metrics. I chose it fail-closed, matching `PolicyRules.ungated_metrics`: a non-score metric such as `latency` can never be gated, so waiving it means nothing.
- The field is part of the gate JSON, so `AI_EVAL_POLICY_STATISTICAL_GATE` can set it.

**Engine** (`src/ai_eval_platform/policy/engine.py`):
- New function `_undecided_release_critical_metrics`: every release-critical metric whose semantics are registered with `is_score`, and that is neither gated nor waived.
- `statistical_gate_configuration_invalid` (BLOCKED) now also matches for each such metric:
  - a reason naming the metric;
  - missing requirement `statistical_gate.metric_decided:<metric>`;
  - observed and expected `undecided_release_critical_metric_count`.
- The finding metrics now always carry `statistically_ungated_metrics` and `undecided_release_critical_metrics`, also when not matched.
- Metrics without registered semantics are left to `metric_semantics_missing`.

**Where the waiver is recorded:**
- the gated `all_requirements_satisfied` metrics;
- the decision details, under `statistical_gate.statistically_ungated_metrics` (`release/statistical_gate.py`);
- the hashed gate report `configuration`, which is the gate dump re-verified by `decide()`.

**3.0.0 amended in place.** This is recorded in `docs/policy/semantics_changelog.md`. Every gated ruleset hash changes, because the new field is always serialised. No 3.0.0 decision or gated ruleset exists outside tests.

**2.0.0 is unchanged.** An absent gate is still omitted from the serialised rules, and the golden replay `tests/policy/test_decision_semantics_2_golden.py` passed in the full suite.

**Tests:**
- `tests/policy/test_statistical_gate_ungated_metrics.py` (12):
  - undecided metric blocks;
  - every undecided metric is named;
  - a waived metric does not block, and the waiver is recorded;
  - a non-score metric needs no decision;
  - a waiver for an undeclared metric is harmless;
  - overlap is rejected;
  - unregistered and non-score metrics are rejected;
  - sorted serialisation;
  - the hash changes;
  - the environment path;
  - the ungated ruleset is unchanged.
- `tests/release/test_statistical_gate_slice7.py`:
  - `test_the_waiver_is_visible_in_the_decision_and_the_persisted_report`;
  - `test_an_undecided_release_critical_metric_blocks_end_to_end`.
- These release tests were written after the engine change, so they are not failing-first.

**Consequence for slice 6 tests.** The fixture plan declares `citation`, `groundedness` and `retrieval` (score metrics) besides `exact_match`. Under D2, five slice 6 tests that gate only `exact_match` became BLOCKED:
- `test_an_unchanged_candidate_is_allowed_end_to_end`
- `test_an_underpowered_comparison_is_inconclusive_end_to_end`
- `test_too_few_pairs_is_inconclusive_and_unmeasurable`
- `test_failed_candidate_cases_are_review_when_the_gate_is_only_underpowered`
- `test_a_gated_metric_with_an_undeclared_evaluator_is_unmeasurable_end_to_end`

Their rule builders now declare the waiver explicitly:
- `_gated_rules`: `{citation, groundedness, retrieval}`;
- `_judge_rules`: `{citation, retrieval}`.

This is a test input change required by D2. No asserted outcome, rule id or value changed, and all 18 pass.

## D3. Failed cases under a gated policy

- **Default unchanged:** `review_on_candidate_case_failure=True`.
- **Documentation:** `docs/policy/rules.md`, `candidate_case_failures` entry, "Gated policies" paragraph. A gated policy should set the flag to `False` explicitly. That is safe only together with two protections:
  - D2: every release-critical score metric is gated or waived, otherwise the release blocks;
  - absolute `metric_thresholds`: non-inferiority compares only with the baseline, so an unchanged but poor agent is non-inferior.
- **Gap, reported as instructed (no variable added).** The environment cannot set `review_on_candidate_case_failure`, and cannot set `PolicyRules.ungated_metrics` either. `rules_from_environment` builds only `metric_thresholds`, `policy_version` and `statistical_gate`. A gated policy that disables the review, or that uses thresholds with waived metrics, must therefore be constructed in code. The new `statistically_ungated_metrics` can be set through the environment, as part of the gate JSON.
- **End-to-end tests** (`tests/release/test_statistical_gate_slice7.py`), real release service on SQLite:
  - setup: 100 cases; baseline and candidate both fail q1–q20 (80%, the same cases); `exact_match` gated at margin 0.05; threshold `exact_match` 0.75; `citation`, `groundedness` and `retrieval` waived both as thresholds and statistically;
  - review disabled: ALLOWED, `all_requirements_satisfied`, semantics 3.0.0, `exact_match` NON_INFERIOR with n = 100 and b = c = 0, descriptive pass rates 0.8 / 0.8, `metric_below_threshold` not matched;
  - review enabled, same data: REVIEW, `candidate_case_failures`, `failed_cases` 20.

## D4. Route catalog check for 2.0.0

- **Left as is.** The release route (`GET /api/v1/executions/{execution_id}`, field `status`) checks the catalog for 3.0.0 only.
- **Documented** at the top of `docs/policy/rules.md` and in the changelog paragraph that already described the route: the deployer performs the check for 2.0.0 and 3.0.0.
- **Evidence:** `deployment/deployer.py` `_require_current_semantics` refuses a decision when:
  - its version is not in {2.0.0, 3.0.0};
  - its rule id is missing or unknown;
  - its outcome differs from `outcome_for(rule, version)`;
  - its category differs from `category_for(rule, version)`.
- **Tests:** `tests/deployment/test_deployment_semantics.py` and `tests/deployment/test_deployment_semantics_3.py`, both passing in the full suite.

## D5. Tenant guard

**Inspection of 0014 and later:**
- 0014 adds `tenant_id` to 18 tables. It also defines `enforce_tenant_parent()` and installs a `BEFORE INSERT OR UPDATE … WHEN (NEW.tenant_id IS NOT NULL)` guard trigger on every tenant-owned child table.
- The comparable table is `evidence_bundles`, another child of `plan_executions(execution_id)`. Its guard is `trg_bundles_tenant_parent`, calling `enforce_tenant_parent('plan_executions', 'execution_id', 'execution_id')`.
- Migrations 0015–0019 create no tenant-owned table (0018's `evaluator_manifests` has no `tenant_id`).

**Evidence that 0020 had not been applied anywhere:**
- 0020 was created in slice 5 of this run.
- `DATABASE_URL` was unset throughout slices 1–6, and slice 5 recorded `migrate --check` as BLOCKED.
- No PostgreSQL server was used from this workspace before D6.
- The only other copy of the file is the build artefact `build/lib/ai_eval_platform/migrations/expectations.json`, which still holds the old checksum; I did not edit it.
- Other applications' databases (the `aidledger-*` containers) were not inspected, by instruction.

**Change:**
- 0020 gains `DROP TRIGGER IF EXISTS` / `CREATE TRIGGER trg_statistical_gate_evidence_tenant_parent`, with the same form and arguments as the bundle guard. No new function.
- `expectations.json` checksum for 0020: `be10c02f…a79c` → `24708c691cae23eed2fe7bda027a67f59b15b2872c0ae4f2663e35580b04b220`. The manifest has no trigger kind; 0014's triggers are not declared there either.

**Changed existing assertion** (`tests/migrations/test_statistical_gate_evidence_migration.py`, authorised by D5):
- `test_the_0020_sql_creates_no_trigger_function_or_data_change` asserted that there is no trigger.
- It became `test_the_0020_sql_adds_only_the_tenant_guard_trigger_and_no_function_or_data_change`, which asserts the exact statement types (table, 2 indexes, drop trigger, create trigger), no function, and the trigger text.
- Added `test_the_0020_guard_matches_the_evidence_bundle_guard_from_0014`.

**Verification on PostgreSQL 17.12** (all 21 packaged files applied with `psql -1 -v ON_ERROR_STOP=1`; outputs recorded):

| Check | Result |
|---|---|
| `\d statistical_gate_evidence` | columns, PK, UNIQUE(execution_id), both FKs ON DELETE RESTRICT, both indexes, trigger present |
| `pg_trigger` | exactly `trg_statistical_gate_evidence_tenant_parent` → `enforce_tenant_parent` |
| row of tenant-b on tenant-a execution | `ERROR: cross-tenant parent reference refused on statistical_gate_evidence` |
| tenant-a row on unowned execution | `ERROR: tenant-owned row cannot reference an unowned parent (statistical_gate_evidence)` |
| tenant-a row on tenant-a execution | `INSERT 0 1` |
| unowned row on unowned execution | `INSERT 0 1` |
| update tenant-a row to tenant-b | `ERROR: cross-tenant parent reference refused` |

`tests/integration/test_postgres_statistical_gate_evidence.py` (5, PostgreSQL-only) checks the same through the shipped runner, plus ORM parity of the 0020 table. All five are TESTED AND FAILED, at `MigrationRunner.upgrade()` on 0014 (cause A below), before reaching 0020. They skip without `DATABASE_URL`.

## D6. PostgreSQL verification

**Container:**
- new container `r10-2c-slice7-pg` from the local `postgres:17` image (no pull, no install), PostgreSQL 17.12;
- bound to `127.0.0.1:55491`;
- data on tmpfs, with no mounts or volumes;
- random 24-byte password passed by env file, never printed;
- Docker reached through `docker.exe` (the WSL `docker` shim reports that WSL integration is disabled).

**Cleanup:**
- Logs were scanned for the password and redacted in place; `DATABASE_URL` was never printed.
- The container was removed with `docker rm -f r10-2c-slice7-pg`, and the password and env files were deleted.
- `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched and are still running.

**Migrate from empty** (database `r10_slice7_migrate`, 0 tables):

| Step | Result |
|---|---|
| `migrate --check` before | exit 1, `pending: 21`, as expected on an empty database. TESTED AND PASSED |
| `migrate` (psycopg 3, the documented driver) | exit 1: `Migration '0014_tenant_ownership.sql' failed at statement 35 of 53: ProgrammingError: only '%s', '%b', '%t' are allowed as placeholders, got '%I'`. TESTED AND FAILED |
| `migrate --check` after | exit 1, 0014–0020 still pending (0000–0013 applied) |
| `migrate` with psycopg2 (database `r10_slice7_migrate_pg2`) | exit 1, same statement: `TypeError: immutabledict is not a sequence`. TESTED AND FAILED |
| `psql` on all 21 files (database `r10_slice7_psql`) | every file `ok`, 57 public tables. TESTED AND PASSED |

**Cause.**
- Statement 35 of 0014 is `CREATE OR REPLACE FUNCTION enforce_tenant_parent()`, whose body uses `format('… %I …')`.
- The runner sends each statement through `exec_driver_sql` (`migrations/runner.py`, lines 839/940/943), and both drivers treat `%` as a parameter marker.
- The SQL is valid, as `psql` proves.
- Neither 0014 nor `runner.py` was changed in Phase 2c, so this is pre-existing. `STATUS_REPORT.md` records no earlier PostgreSQL run that included 0014.
- Not fixed, per D6.
- **Consequence:** the shipped `ai-eval-platform-migrate` cannot bring an empty PostgreSQL database past 0013. That affects every deployment, not only 0020.

**PostgreSQL-gated tests** (24 modules, `DATABASE_URL` set, no Kafka): 17 failed, 139 passed, 13 skipped (Kafka), 26 errors in 150.26 s. Each failure maps to one cause, and none was caused by Phase 2c.

| Cause | Pre-Phase 2c? | Tests |
|---|---|---|
| A. Runner `%` placeholder defect at 0014 statement 35 | yes (0014, `runner.py`) | `test_postgres_migrate_entrypoint.py`: 4 of its 5 failures (`check_after_apply`, `second_apply`, `apply_exits_0`, `two_concurrent_applies`); `test_postgres_migration_runner.py`: 3; `test_postgres_statistical_gate_evidence.py`: 5 (new; they fail here before reaching 0020) |
| B. Fixtures apply the stale top-level `migrations/` directory (only 0000–0012; `tests/integration/postgres_support.py` `MIGRATIONS_DIR = REPO_ROOT / "migrations"`), then write ORM rows with columns from 0013/0014 (`tenant_id of relation "agents" does not exist`, `relation "tenants" does not exist`) | yes (the directory stopped at 0012 before Phase 2c) | 26 setup errors: `test_api_postgres_intake.py` (7), `test_postgres_concurrency_phase6.py` (14), `test_gauges_postgres.py` (1), `test_job_claim_postgres.py` (4); also `test_path_a_schema_accepts_orm_writes` |
| C. Same stale directory against inventories | yes. Before Phase 2c the expected list already named 0013–0019, which the directory lacks; slice 5 only appended 0020 | `test_migration_runner_applies_every_file_exactly_once_in_order`, `test_path_b_metadata_schema_matches_the_migration_chain` |
| D. Hard-coded `pending: 13` | yes (20 pending before Phase 2c, 21 now) | `test_check_on_an_empty_database_reports_every_pending_migration` |
| E. Fixture seeds 2 cases, below `MIN_RELEASE_CASES = 5`, so `evaluation_sample_below_floor` gives INCONCLUSIVE; the cause is INSPECTED ONLY (rule id read from the code, not printed) | yes (the floor and the fixture predate Phase 2c; ungated 2.0.0 path) | `test_release_and_deployment_path_runs_on_postgresql` |

Phase 2c's share:
- slice 5 appended 0020 to the cause C list and to `EXPECTED_TABLES`;
- slice 7 added the five 0020 PostgreSQL tests (cause A).

Fixing causes A to E is an owner decision. It needs changes to `runner.py` or 0014, to `postgres_support.py`, and to several pre-Phase 2c tests.

## FINISH checks (after the final change)

| Check | Result |
|---|---|
| D2 engine tests before the implementation | 11 failed, 1 passed (failing first) |
| `tests/policy/test_statistical_gate_ungated_metrics.py` | 12 passed |
| `tests/release/test_statistical_gate_slice7.py` | 4 passed |
| `tests/release/test_statistical_gate_release.py` | 18 passed |
| `tests/migrations` + repository tests | 197 passed |
| Focused: `tests/policy tests/release tests/deployment tests/api/test_release_route_semantics_3.py tests/api/test_release_routes.py tests/migrations tests/storage tests/statistics` + the new PostgreSQL module | 1134 passed, 23 skipped in 264.33 s. TESTED AND PASSED |
| **Full suite** (nothing else running) | **2922 passed, 104 skipped, 0 failed in 530.58 s**. TESTED AND PASSED. The benchmark `test_http_middleware_overhead_is_reported_and_bounded` passed in this run; it was not edited. |
| `ruff check --isolated --select F821 --exclude src/ai_eval_platform/scratchpad src tests tools` (the CI gate) | `All checks passed!` |
| ruff F401/F821/F841 on the changed files | `All checks passed!` |
| `python -m tools.packaging.import_check` | `RESULT: OK` |

**Count reconciliation:**
- Passed: 2922 = 2905 (slice 6) + 12 + 4 + 1 (new 0020 guard-parity unit test).
- Skipped: 104 = 99 + 5 new PostgreSQL-only tests.

**Ruff with the project's full `pyproject.toml` rule set** reports existing style findings in `engine.py` and the slice 6 test file (UP037, I001, C408, B017). These predate this slice and are not the CI gate; they were left alone.

## CLAUDE.md diff

Only the factually wrong line in "Implemented and not wired" was changed, and the missing gate entry was added:

```diff
@@ -89,7 +89,8 @@
 
 - evaluation worker runtime (`ai-eval-platform-evaluation-worker`) with pending job claiming, per-attempt lease renewal, retry scheduling and lease-token fencing;
 - durable pending-job boundary for API-triggered evaluations (`POST /evaluations/trigger` → pending row → worker);
-- 18 packaged SQL migrations (`0000`–`0017`), the migration runner and the tenancy-admin CLI;
+- 21 packaged SQL migrations (`0000`–`0020`), the migration runner and the tenancy-admin CLI;
+- statistical release gate (decision semantics 3.0.0: `statistics/paired_gate.py`, `policy/statistical_gate.py`, `release/statistical_gate.py`, evidence table from migration `0020`), wired into the release service but used only when the pinned ruleset configures `statistical_gate` (`AI_EVAL_POLICY_STATISTICAL_GATE` with `AI_EVAL_POLICY_VERSION`); it is not enabled by default, and without it decisions stay on 2.0.0;
 - `HttpAgentInvoker` production HTTP transport for the agent under evaluation.
```

`CLAUDE.md` still says the runner exists. That is true, but given cause A it cannot apply the chain on PostgreSQL. That is a status fact, which belongs in `STATUS_REPORT.md`, not here, so it was not added.

## Files

**Modified** (pre-change copies in the snapshot):
- `src/ai_eval_platform/policy/statistical_gate.py`
- `src/ai_eval_platform/policy/engine.py`
- `src/ai_eval_platform/release/statistical_gate.py`
- `src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql`
- `src/ai_eval_platform/migrations/expectations.json`
- `tests/migrations/test_statistical_gate_evidence_migration.py`
- `tests/release/test_statistical_gate_release.py`
- `docs/policy/rules.md`
- `docs/policy/semantics_changelog.md`
- `docs/reports/R10_phase2c_plan.md`
- `docs/reports/R10_phase2c_summary.md`
- `CLAUDE.md`

**New:**
- `tests/policy/test_statistical_gate_ungated_metrics.py`
- `tests/release/test_statistical_gate_slice7.py`
- `tests/integration/test_postgres_statistical_gate_evidence.py`
- this report

Line endings: the modified files were LF and stay LF; the new files are LF.

## Choices made without the owner

1. Waived names must be score metrics as well as registered (stricter than §0e, fail-closed).
2. The "metric decided" requirement skips metrics without registered semantics, which `metric_semantics_missing` already handles. It also skips non-score metrics, and accepts a waiver for a metric the plan does not declare (recorded, harmless).
3. The new field is always serialised, even when empty, so every gated hash changed. This is acceptable because 3.0.0 has never been used for a real decision.
4. The slice 6 release tests received explicit waivers as input (outcomes unchanged).
5. The PostgreSQL proof of 0020 used `psql`, because the shipped runner fails at 0014. The pytest PostgreSQL tests for 0020 use the shipped runner on purpose, so they fail until cause A is fixed rather than pass through a workaround.
6. A psycopg2 attempt was added to establish that cause A does not depend on the driver.
