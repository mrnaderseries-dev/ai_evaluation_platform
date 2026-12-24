# R10 Phase 2c Slice 5: migration 0020, ORM model, insert-only repository

Date: 2026-12-22. Plan: `docs/reports/R10_phase2c_plan.md` §6.3. Interpreter: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe`. No Git, no installs. No migration was applied to any real database.

**Result: TESTED AND PASSED on SQLite.** PostgreSQL is NOT TESTED.

## What was built

- **Migration.** `src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql` (LF) holds plain DDL, three statements:
  - **Table** `statistical_gate_evidence`, with these columns:
    - `statistical_gate_evidence_id` (PK)
    - `execution_id` (NOT NULL, `UNIQUE`, FK `plan_executions` `ON DELETE RESTRICT`)
    - `tenant_id` (nullable, FK `tenants` `ON DELETE RESTRICT`, per the 0014 convention)
    - `policy_version` VARCHAR(100)
    - `policy_content_hash`
    - `method_version` VARCHAR(32)
    - `candidate_version_id`
    - `baseline_version_id` (nullable)
    - `evaluation_run_ids` JSON
    - `report` JSON
    - `content_hash`
    - `created_at` TIMESTAMPTZ
  - **Indexes:** `ix_statistical_gate_evidence_content_hash` and `ix_statistical_gate_evidence_tenant_id`.
  - It has no triggers, functions or data changes. It ships through the existing package-data glob `"*.sql"` (`pyproject.toml:108`).
- **Manifest.** `migrations/expectations.json` gains entry `0020`: checksum `be10c02f98b46adf1b13636e0055a4d881124f24efed187e99ae2f3551f7a79c`, objects table + 2 indexes. The file's existing JSON formatting (indent 2, trailing newline) was reproduced byte for byte before appending.
- **ORM model.** `storage/models.py` (CRLF preserved) gains `StatisticalGateEvidenceRecord(TenantOwnedMixin, Base)`, which mirrors the DDL. The unique constraint on `execution_id` is unnamed, so PostgreSQL gives it the same default name from either path.
- **Repository.** `storage/repositories.py` (CRLF preserved) gains `StatisticalGateEvidenceIntegrityError(ValueError)` and `StatisticalGateEvidenceRepository`, which is insert-only. Its public API is `create`, `get`, `get_for_execution` and `verified`; there is no update or delete.
  - `create` refuses a `content_hash` that does not equal the sha256 of the canonical JSON of `report`, and refuses an unknown execution.
  - It copies `tenant_id` from the execution and derives the id from the execution: sha256 of `{"execution_id", "kind"}`.
  - On a retry it returns the existing row only if policy version, policy hash, method version, candidate, baseline, run ids and content hash are all identical; otherwise it raises. A concurrent insert is resolved through `begin_nested` and the same comparison.
  - `verified` recomputes the hash of the stored report.

## Choices and deviations made without the owner

1. **`baseline_version_id` is nullable**, unlike the plan DDL. Under a gated policy a release without a baseline is UNMEASURABLE (`no_baseline`, decision 12), and slice 6 persists that report too, so the decision stays reproducible from persisted evidence.
2. **`policy_version` is VARCHAR(100)**, not the plan's 64, to match `evaluation_plans.policy_version` (String(100)).
3. **`tenant_id` and its index were added.** The plan said "tenant column per the 0014 convention". The 0014 parent/child guard triggers were **not** replicated: the plan specified none, and trigger SQL could only be tested on PostgreSQL. The repository copies the tenant from the execution. **Known limitation:** there is no database-level tenant-consistency trigger for this table.
4. **Deterministic id**, derived from the execution, so concurrent retries collide on both the primary key and `UNIQUE (execution_id)`.

## Existing assertions changed (inventories that list every table or migration)

- `tests/storage/test_models_and_tables.py`: `EXPECTED_TABLES` gains `"statistical_gate_evidence"`, and the comment count goes from 47 to 48. Before the change this test failed with the new table present (`p2c_s5_inventory_before.log`).
- `tests/integration/test_postgres_migration_bootstrap.py::test_migration_runner_applies_every_file_exactly_once_in_order`: the expected file list gains `"0020_statistical_gate_evidence.sql"`. The module skips without `DATABASE_URL`, so this change is NOT TESTED.

No other existing assertion changed.

## Tests

- `tests/migrations/test_statistical_gate_evidence_migration.py` (6 tests):
  - 0020 is packaged and is the latest migration, and its checksum matches;
  - the declared objects;
  - ORM against manifest via `check_expectations` on SQLite;
  - SQL and ORM name the same columns, nullability, PK, unique constraint and foreign keys;
  - only CREATE TABLE and CREATE INDEX statements, with no trigger or function;
  - SQLite unique constraint on `execution_id`.
- `tests/storage/test_statistical_gate_evidence_repository.py` (15 tests):
  - create and read back, the deterministic id, tenant copied;
  - an identical retry is idempotent, and 6 different-content retries are refused;
  - hash mismatch refused, unknown execution refused;
  - a tampered stored report fails `verified`;
  - the public API is insert-only, and absent rows read as `None`.

During the failing-first run I corrected one new test: its keyword check flagged `DELETE ` inside `ON DELETE RESTRICT`. It now checks statement types instead, which is stricter.

## Verification

| Check | Label | Evidence |
|---|---|---|
| Failing first | TESTED AND FAILED (intended) | The repository test failed collection (missing model and repository); the migration test had 6 failures (missing 0020) (`p2c_s5_failing.log`). |
| New tests | TESTED AND PASSED | `21 passed in 4.05s` |
| `tests/storage tests/migrations tests/integration/test_postgres_migration_bootstrap.py tests/policy/test_slice1_consumers.py` | TESTED AND PASSED | `394 passed, 23 skipped in 57.70s` (`p2c_s5_focused.log`); the skips are PostgreSQL-only |
| ruff F401/F821 on changed and new Python files | TESTED AND PASSED | `All checks passed!` (after adding the local `PersistedPlanExecution` import that ruff F821 caught) |
| Applying 0020 on PostgreSQL; PostgreSQL ORM and migration parity | NOT TESTED | No `DATABASE_URL` |
| `ai-eval-platform-migrate --check` | BLOCKED | `configuration error: DATABASE_URL is not set.` |
| Full suite | NOT TESTED in this slice | Per the owner, it runs after slices 4 and 6 only. |

## Snapshot

`/mnt/c/Users/user/R10_2c_snapshots/slice5/` holds the pre-slice versions of:
- `storage/models.py` and `storage/repositories.py`;
- `migrations/expectations.json`;
- `tests/storage/test_models_and_tables.py`;
- `tests/integration/test_postgres_migration_bootstrap.py`.

New files are listed in `NEW_FILES.txt`: the SQL file, the two test files and this report.
