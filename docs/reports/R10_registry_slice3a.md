# R10 registry slice 3a: migration 0021 `case_outcomes`, storage model and repository

Date: 2026-12-24. Workspace `/mnt/c/Users/user/ai-evaluation-platform`. No Git, no model calls, no pilot data read.
Snapshots of every modified file: `/mnt/c/Users/user/R10_2c_snapshots/registry_slice3a/` (new files listed in `NEW_FILES.txt`).

## Scope

As approved (B5), migration `0021` adds the `case_outcomes` table and nothing else. Its parts:
- `src/ai_eval_platform/migrations/0021_case_outcomes.sql`;
- the ORM model `storage.models.PersistedCaseOutcome`;
- the append-only `storage.repositories.CaseOutcomeRepository`.

There is no writer in the release service; that is 4.0.0 slice 2. The guard tests in this report assert that no runtime layer uses the repository yet. The design is documented in the new "Persistence" section of `docs/cases/case_outcomes.md`.

## What the row holds

There is one row per (evidence bundle, evaluation run, case id, revision), enforced by `uq_case_outcomes_bundle_run_case_revision`. Each row stores:
- `dataset_version_id`, `case_outcome_version`, `risk`, `outcome`, `outcome_rule` and `reason_codes`;
- the judge proof fields `judge_manifest_hash`, `judge_metric_name`, `judge_risk_level`, `judge_validated`, `judge_reason_code`, `judge_record_id`, `judge_record_content_hash`, `judge_resolved_at` and `judge_tenant_id` (the scope the judge validation was resolved in), plus the row's own `tenant_id`;
- `details`;
- `content_hash`, recomputed and verified on every read.

`judge_validated = true` without a non-empty record id and a 64-hex record content hash is refused at write, twice:
1. `CaseOutcomeRepository.record` refuses it in Python.
2. The `ck_case_outcomes_validated_has_record` CHECK refuses it in the database. On PostgreSQL the CHECK uses the regex `^[0-9a-f]{64}$`; the SQLite ORM CHECK tests the length only.

On PostgreSQL, `trg_case_outcomes_no_mutation` refuses UPDATE and DELETE. Three `enforce_tenant_parent` triggers tie the row tenant to its bundle, run and case.

## Fail-closed choices made without asking

- **Revisions.** The repository allocates revisions. A new result for the same bundle, run and case gets the next revision. An identical retry returns the current revision; the comparison ignores `computed_at` and `judge_resolved_at`. A concurrent duplicate revision is refused by the unique constraint.
- **Parent links.** The run must belong to the bundle's execution (`evaluation_run_ids`). The case must belong to the run's dataset version, and the run must have one. The bundle, run and case must have the same tenant scope.
- **Judge proof consistency.** The proof must be internally consistent:
  - a not-validated judge cannot cite a record;
  - the reason code must agree with `judge_validated`;
  - the manifest hash must be 64 hex characters;
  - the metric name must be non-empty;
  - the risk level must be LOW, MEDIUM or HIGH;
  - the resolution time must be timezone-aware;
  - `judge_tenant_id` must equal the row's tenant scope.
- **Value checks.** Unknown outcomes, rules, reason codes or versions are refused, as are naive timestamps and non-JSON details.
- **Read scope.** Reads need exactly one scope, a `tenant_id` or `unowned=True`. Calling with neither or both raises `ValueError`.
- **Extra tenant triggers.** `0021` adds tenant triggers against the run and the case as well as the bundle.
- **Model name.** The ORM model is `PersistedCaseOutcome`, not `CaseOutcomeRecord`, because `policy/engine.py:714` already defines a pydantic `CaseOutcomeRecord`.

## Owner decision taken during the slice: guard tests

Two earlier guard tests asserted that the pure modules have no caller at all. You chose "Allowlist storage" (asked during this slice). The changes:

- **`tests/cases/test_case_outcomes.py`.** `test_the_function_has_no_caller_and_no_persistence` is renamed `test_the_function_has_no_caller_and_only_the_storage_repository_persists_it`.
  - Its scan now skips `src/ai_eval_platform/storage/repositories.py`. That file must still not mention `derive_case_outcome`.
  - A new test, `test_no_runtime_layer_reads_or_writes_case_outcome_rows_yet`, asserts that no file in `release`, `policy`, `api`, `worker`, `orchestration`, `deployment` or `evaluation` mentions `CaseOutcomeRepository` or `PersistedCaseOutcome`.
  - A mutation check showed this new test fails when `release/judge_labels.py` imports `CaseOutcomeRepository`. The file was restored and compared with `cmp`.
- **`tests/validation/test_answer_outcomes.py::test_the_module_is_pure_and_has_no_caller`.** The "no caller" scan now skips `storage/repositories.py` (3a) and `storage/validation_registry.py` (3b). It also asserts that no runtime-layer file mentions `validation_registry` or `JudgeValidationRegistry`. The purity part, the import allowlist inside `validation/`, is unchanged.

## Version-set and latest expectations changed (listed as required)

| File | Change |
|---|---|
| `tests/migrations/test_statistical_gate_evidence_migration.py` | `test_0020_is_the_latest_packaged_migration_and_its_checksum_matches` is now `test_0020_is_packaged_before_0021_and_its_checksum_matches`. It asserts that 0021 follows 0020, plus the unchanged checksum check. |
| `tests/storage/test_models_and_tables.py` | `EXPECTED_TABLES` gains `case_outcomes`. |
| `tests/integration/test_postgres_migration_bootstrap.py` | `APP_TABLES` goes from 58 to 59, the existing `#:` note is updated to "59: the 58 tables of … 0000-0021", and the file list gains `0021_case_outcomes.sql`. PostgreSQL only; skipped here. |
| `tests/integration/test_postgres_statistical_gate_evidence.py` | `applied_versions[-1]` changes from "0020" to "0021". PostgreSQL only; skipped here. |

No expected reference value changed. No test was weakened beyond the owner-approved guard allowlist above, and none was deleted or skipped.

## `expectations.json` entry for 0021: hand-written, not PostgreSQL-verified (BLOCKED)

`DATABASE_URL` is not set. As you decided, the `0021` entry was written by hand like 0018–0020:
- checksum `0e473b464606aa429e5c59a32152e952350dd5866146a678f0d10e4a3978b061`, computed by `discovery.read_migration`;
- the table, the four named indexes and the six named constraints that the SQL declares (one unique, five CHECK).

The ORM satisfies the entry on SQLite (`check_expectations` returns no mismatch). It was not regenerated from a real PostgreSQL run.

## Files

New:
- `src/ai_eval_platform/migrations/0021_case_outcomes.sql` (LF)
- `tests/migrations/test_case_outcomes_migration.py` (9 tests)
- `tests/storage/test_case_outcomes_repository.py` (45 tests)
- this report

Modified (snapshotted):
- `src/ai_eval_platform/storage/models.py` (CRLF kept): `PersistedCaseOutcome`
- `src/ai_eval_platform/storage/repositories.py` (CRLF kept): `CaseOutcomeIntegrityError`, `CaseOutcomeRepository`
- `src/ai_eval_platform/migrations/expectations.json`
- `docs/cases/case_outcomes.md`
- the six test files listed above

## Verification

| Scenario | Label | Evidence |
|---|---|---|
| Tests written first and observed failing | TESTED AND FAILED (as intended, before implementation) | 8 of 8 migration tests failed; the repository test module failed at import with `cannot import name 'CaseOutcomeRecord'`, the model's name at the time |
| Slice 3a tests after implementation | TESTED AND PASSED | 53 passed, then the migration, storage, contract and guard directories: 821 passed, 23 skipped, plus the reruns after the rename |
| Mutation checks on the repository (6) | TESTED AND PASSED | Each mutation was caught, and each file was restored and checked with `cmp`: write refusal removed (3 failed); read hash check removed (5 failed); judge tenant scope check removed (1); parent tenant check removed (1); retry idempotency removed (1); explicit read scope removed (1). |
| Runtime-layer guard mutation | TESTED AND PASSED | Importing `CaseOutcomeRepository` into `release/judge_labels.py` made `test_no_runtime_layer_reads_or_writes_case_outcome_rows_yet` fail; restored |
| First full suite after the code change | TESTED AND FAILED | 2 failed, 5879 passed: the two "no caller" guards. Resolved by the owner-approved allowlist. |
| Full suite `env -u DATABASE_URL python -m pytest -q --tb=short -rs` after the final 3a change | TESTED AND PASSED | 5882 passed, 106 skipped, 21 xfailed, 0 failed in 1003.08 s |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | 287 modules found, 287 imported, `RESULT: OK` |
| Ruff F401/F821/F841 on all changed Python files | TESTED AND PASSED | `All checks passed!` |
| No code or SQL comments added | TESTED AND PASSED | Comment-line counts in `models.py` and `repositories.py` match the snapshots; `0021` has no `#` and no `--` |
| `expectations.json` 0021 entry against PostgreSQL | BLOCKED | `DATABASE_URL` not set. The entry is hand-written, not PostgreSQL-verified. |
| `ai-eval-platform-migrate --check` | BLOCKED | Requires `DATABASE_URL` |
| PostgreSQL UPDATE/DELETE refusal, tenant triggers, regex CHECK | BLOCKED | Written in `0021`. The PostgreSQL tests in `tests/integration/test_postgres_case_outcomes_and_registry.py` (added with slice 3b) skip without `DATABASE_URL`. |
| `test_postgres_migration_bootstrap.py` and `test_postgres_statistical_gate_evidence.py` with the new expectations | NOT TESTED | PostgreSQL only; skipped |

## PostgreSQL verification (2026-12-24)

The BLOCKED PostgreSQL items above were run against PostgreSQL 17.12 on 2026-12-24. Results, and the ORM CHECK fix they led to, are in `docs/reports/R10_registry_postgres_verification.md`.
