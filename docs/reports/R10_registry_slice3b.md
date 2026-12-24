# R10 registry slice 3b: migration 0022, registry storage and operator CLI

Date: 2026-12-24. Workspace `/mnt/c/Users/user/ai-evaluation-platform`. No Git, no model calls, no pilot data read.
Snapshots of every modified file: `/mnt/c/Users/user/R10_2c_snapshots/registry_slice3b/` (new files listed in `NEW_FILES.txt`).
Started only after slice 3a passed its full suite (5882 passed, 0 failed; `docs/reports/R10_registry_slice3a.md`).

## What was built

- **`0022_judge_validation_registry.sql`.** Creates the five registry tables of the Phase 3 plan, sections 3.1–3.5 as amended by sections 13 and 14:
  - `judge_validation_item_sets`
  - `judge_validation_label_sets`
  - `judge_validation_studies`
  - `judge_validation_item_set_exposures`
  - `judge_validation_records`

  The migration alters nothing that already exists. On PostgreSQL:
  - `judge_validation_registry_append_only()` refuses UPDATE and DELETE on all five tables;
  - `judge_validation_records_lineage()` refuses a successor with another tenant, manifest, metric or risk level, and anything but a fresh validation after a revocation;
  - `ux_judge_validation_records_root` allows one root per tenant scope and identity, and `uq_judge_validation_records_prior` prevents branching;
  - `ck_judge_validation_records_validity_window` caps the validity at 180 days;
  - six `enforce_tenant_parent` triggers tie each row's tenant to its parent rows.
- **ORM models in `storage/models.py`.** `JudgeValidationItemSetRecord`, `JudgeValidationLabelSetRecord`, `JudgeValidationStudyRecord`, `JudgeValidationExposureRecord` and `JudgeValidationRegistryRecord`.
- **`storage/validation_registry.py::JudgeValidationRegistry`.** Append-only writers: `add_item_set`, `add_label_set`, `register_study`, `record_exposure`, `append_record` and `revoke`. Readers: `current_tip`, which returns a `ValidationRecordView` for `validation/derivation.py`, `resolve`, which returns `judge_validated(…)` over verified rows, and `study_inputs`. A correction or a revocation is a new row; there is no update or delete method.
- **`validation/registry_records.py`.** A new pure module: `build_record`, `build_revocation` and `check_transition`.
  - It builds the record from verified evidence; a caller can never submit a record.
  - A confirmatory record is stored `VALIDATED` only if `judge_validated` accepts it at `valid_from`. Otherwise it is `INCONCLUSIVE`, with the blocking reason in `eligibility_findings`.
  - A breach gives `REJECTED` or `PILOT_REJECTED`, and a pilot is never validated.
- **`tools/registry/cli.py`, the operator-only CLI.**
  - `register-study --file` reads a `judge-validation-registration/1` file.
  - `record --file` reads a `judge-validation-scored-run/1` scored run file: the labels, per-item receipts, the output hash and the error counts.
  - The database comes from `DATABASE_URL`. A missing variable gives exit 2 and names the variable. Output contains ids, risk levels and statuses only. No API route, worker or background job calls the CLI.
- **Documentation.** The "Registry storage (migration `0022`, slice 3b)" section of `docs/evaluation/judge_validation_registry.md` describes the tables, writer, reader, CLI file formats and the choices below.

## Required tests (all TESTED AND PASSED on SQLite)

| Requirement | Tests |
|---|---|
| An external label set can never produce a VALIDATED record | `test_a_human_label_set_is_required_and_an_external_label_set_is_refused`: `add_label_set(ExternalLabelSet)` is refused, nothing is stored, `append_record` with its hash is refused, and resolution gives `RECORD_MISSING`. `test_the_database_refuses_a_label_set_that_is_not_human`: the CHECK. `test_an_external_label_file_never_produces_a_record` (CLI): exit 1, and no record, label set or exposure is written. |
| A mutable model alias gives `MODEL_BINDING_UNPINNED` | `test_a_mutable_model_alias_is_recorded_inconclusive_and_resolves_model_binding_unpinned`: stored `INCONCLUSIVE` with finding `MODEL_BINDING_UNPINNED`, and resolution gives `MODEL_BINDING_UNPINNED`. The CLI variant gives the same. |
| Tampered rows are refused | `test_tampered_rows_are_refused_and_never_resolve_validated` (8 statements across all five tables). `test_a_forged_status_with_a_recomputed_row_hash_is_still_refused`. `test_a_forged_identity_column_with_a_recomputed_row_hash_is_refused`. Each is refused on read, and resolution gives `RECORD_CONTENT_HASH_MISMATCH` or is not validated. |
| Cross-tenant and cross-risk lookups return nothing | `test_cross_tenant_and_cross_risk_lookups_return_nothing`: another tenant, unowned, another risk level or another metric gives `None` or `RECORD_MISSING`; a lookup without a scope raises. `test_a_study_from_another_tenant_cannot_be_used`. |

Also covered:
- a complete confirmatory study validates and resolves with the exact record id and hash;
- a pilot is never validated;
- a breach is rejected;
- corrections and revocations are new rows, the chain stays linear, and revoking twice or correcting after a revocation is refused;
- a pilot cannot supersede confirmatory evidence;
- an exact replay returns the existing record;
- the database refuses a second root;
- unresolved judge errors block a record, and a record needs a recorded exposure;
- prior results from another study prevent validation;
- writes need an explicit, existing tenant and timezone-aware times;
- a study needs a persisted manifest with the same metric;
- the registry exposes no update or delete method;
- the CLI refuses malformed input (7 variants, nothing written), refuses repeated JSON keys and prints no item, claim or label text.

## Fail-closed choices made without asking

- **Writes.** Every write needs an explicit tenant that exists; unowned writes are refused. Every read needs exactly one scope.
- **Model binding.** The binding is declared at study registration, copied into each record, and used as the `ManifestView` binding at resolution. `MUTABLE_ALIAS` can be recorded but never validates. A `VALIDATED` row with `MUTABLE_ALIAS` is also refused by the CHECK `ck_judge_validation_records_validated`.
- **Records.** `append_record` accepts no record from the caller; it rebuilds everything from stored, verified rows. Integrity failures during resolution return `RECORD_CONTENT_HASH_MISMATCH`, never a validation.
- **Row hashes.** Every row stores a `row_hash` over all its columns. A record also stores the plan's `content_hash` of the view. On read, the full chain is verified: row hash, payload hash, payload against columns, and a single root and tip.
- **Exposures.** Results must be seen after the study registration. A study whose latest exposure has unresolved errors gets no record; the CLI records the exposure and exits 1.
- **Dataset provenance.** Records carry `dataset_version_id = None` in this slice, so dataset provenance cannot be claimed without a verified dataset hash.
- **One record per level.** The CLI writes one record per risk level present in the study's risk assignment.
- **SQLite transactions in the CLI.** On a SQLite URL, the CLI applies SQLAlchemy's documented pysqlite recipe: driver autocommit off and an explicit `BEGIN`. Without it, pysqlite commits on `RELEASE SAVEPOINT`, and a refused run left an exposure row behind. The test `test_an_external_label_file_never_produces_a_record` found this.

## Guard and expectation changes (listed as required)

- **Guard allowlist (owner decision, also reported in slice 3a).** `tests/validation/test_answer_outcomes.py::test_the_module_is_pure_and_has_no_caller` lets `storage/validation_registry.py` import `ai_eval_platform.validation`. It also asserts that no runtime layer (`release`, `policy`, `api`, `worker`, `orchestration`, `deployment`, `evaluation`) mentions `validation_registry` or `JudgeValidationRegistry`. The new pure module `validation/registry_records.py` stays within the unchanged import allowlist.
- **`tests/migrations/test_case_outcomes_migration.py`.** `test_0021_is_the_latest_packaged_migration`, which was added in slice 3a, is now `test_0021_is_followed_by_the_registry_migration_0022`. The "latest" assertion moved to `test_0022_follows_0021_is_the_latest_and_its_checksum_matches`.
- **`tests/storage/test_models_and_tables.py`.** `EXPECTED_TABLES` gains the five registry tables.
- **`tests/integration/test_postgres_migration_bootstrap.py`.** `APP_TABLES` goes from 59 to 64, the `#:` note is updated to "64: the 63 tables of … 0000-0022", and the file list gains `0022_judge_validation_registry.sql`. PostgreSQL only.
- **`tests/integration/test_postgres_statistical_gate_evidence.py`.** `applied_versions[-1]` changes from "0021" to "0022". PostgreSQL only.

No expected reference value changed. No test was deleted or skipped.

## `expectations.json` entry for 0022: hand-written, not PostgreSQL-verified (BLOCKED)

The entry has checksum `c3b455e78a78afb735703efe0ca2c13b12debbf71950e57861f70fa6b9b94204`, computed by `discovery.read_migration`. Its 42 objects are the 5 tables, 12 named indexes and 25 named unique or CHECK constraints the SQL declares.

Two objects are left out, because the SQLite ORM cannot reflect them:
- the expression index `ux_judge_validation_records_root`, which SQLAlchemy skips with an `SAWarning` during `check_expectations`;
- the SQL-only CHECK `ck_judge_validation_records_validity_window`, which uses `INTERVAL`.

The ORM satisfies the entry on SQLite. It was not regenerated from a real PostgreSQL run, because `DATABASE_URL` is not set.

## Files

New:
- `src/ai_eval_platform/migrations/0022_judge_validation_registry.sql` (LF, no SQL comments)
- `src/ai_eval_platform/storage/validation_registry.py`
- `src/ai_eval_platform/validation/registry_records.py`
- `tools/registry/__init__.py` and `tools/registry/cli.py`
- `tests/migrations/test_judge_validation_registry_migration.py` (7 tests)
- `tests/storage/test_judge_validation_registry_storage.py` (28 tests)
- `tests/tools/test_registry_cli.py` (14 tests)
- `tests/integration/test_postgres_case_outcomes_and_registry.py` (5 PostgreSQL tests covering 0021 and 0022; they skip without `DATABASE_URL`)
- this report

Modified (snapshotted):
- `src/ai_eval_platform/storage/models.py` (CRLF kept)
- `src/ai_eval_platform/migrations/expectations.json`
- `docs/evaluation/judge_validation_registry.md`
- the five test files listed under guard and expectation changes

## Verification

| Scenario | Label | Evidence |
|---|---|---|
| Slice 3b tests on SQLite | TESTED AND PASSED | 49 passed (7 + 28 + 14) after the final change. The first run had 3 failures, fixed as follows. Two tamper/forge tests had written rows that the database CHECKs themselves refuse; the tests now forge CHECK-consistent rows. The CLI test found the pysqlite savepoint commit, fixed in the CLI. |
| Mutation checks (8) | TESTED AND PASSED | Each file was restored and checked with `cmp`. Caught: VALIDATED without derivation approval (3 failed); pilot after confirmatory allowed (1); tenant scope removed (1); row-hash verification removed (2); label-set type check removed (1); payload-versus-column check removed (1, after adding `test_a_forged_identity_column_with_a_recomputed_row_hash_is_refused`). One mutant is equivalent: removing the explicit "no exposure" check still refuses through `max()` on an empty list, so `test_a_record_needs_a_recorded_results_exposure` passes either way. |
| Full suite `env -u DATABASE_URL python -m pytest -q --tb=short -rs` after the final change | TESTED AND PASSED, except the accepted benchmark flake | 1 failed, 5930 passed, 111 skipped, 21 xfailed, 5 warnings in 1075.97 s. The failure is `tests/observability/test_benchmarks.py::test_http_middleware_overhead_is_reported_and_bounded` (1,180,500 ns against a 1,000,000 ns bound), the flake accepted in the working rules. Rerun alone: 1 passed in 11.72 s. The 5 warnings are the `SAWarning` for the expression index during `check_expectations`. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | 289 modules found, 289 imported (287 + `storage.validation_registry` + `validation.registry_records`), `RESULT: OK` |
| Ruff F401/F821/F841 on all new and changed Python files | TESTED AND PASSED | `All checks passed!` |
| No code or SQL comments added | TESTED AND PASSED | No `#` comment lines in the new files; the `models.py` comment count matches the snapshot; `0022` has no `--` |
| No `claim_support` literal in storage, validation or migrations | TESTED AND PASSED | grep returns nothing, and the guard test passed in the full suite |
| `expectations.json` 0022 entry against PostgreSQL | BLOCKED | `DATABASE_URL` not set. The entry is hand-written, not PostgreSQL-verified. |
| `ai-eval-platform-migrate --check` | BLOCKED | Requires `DATABASE_URL` |
| PostgreSQL append-only, lineage, root-uniqueness, validity-window and tenant triggers for 0022; the 0021 triggers and regex CHECK | BLOCKED | Written in SQL. `tests/integration/test_postgres_case_outcomes_and_registry.py` (5 tests) skipped without `DATABASE_URL`. |
| `test_postgres_migration_bootstrap.py` (64 tables) and `test_postgres_statistical_gate_evidence.py` (latest 0022) | NOT TESTED | PostgreSQL only; skipped |
| CLI against PostgreSQL | NOT TESTED | Tested only against a SQLite file database |

## Not done in this slice

- No writer in the release service.
- `judge_validated` is not wired into any decision. The runtime-layer guard asserts that no runtime layer references the registry.
- Dataset-version provenance on records is not built.

## PostgreSQL verification (2026-12-24)

The BLOCKED PostgreSQL items above were run against PostgreSQL 17.12 on 2026-12-24. Results, and the ORM CHECK fix they led to, are in `docs/reports/R10_registry_postgres_verification.md`.
