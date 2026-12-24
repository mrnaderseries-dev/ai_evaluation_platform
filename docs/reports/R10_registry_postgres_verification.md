# R10 Step 1: PostgreSQL verification of migrations 0021 and 0022 (2026-12-24)

This closes the PostgreSQL items marked BLOCKED in `docs/reports/R10_registry_slice3a.md` and `docs/reports/R10_registry_slice3b.md`. The container procedure followed `docs/reports/postgres_path_repair.md`.

## Container

- One new disposable container, `r10-registry-pg`: image `postgres:17`, PostgreSQL 17.12 (Debian 17.12-1.pgdg13+1).
- Published on `127.0.0.1:55493`, a free port chosen by probing. Data on tmpfs. 0 mounts (`docker inspect`: `mounts=0`).
- A random password was generated into an env file under `C:\Users\user\AppData\Local\Temp\r10reg\` and never printed. Every command ran through a wrapper that replaced the password in its output before printing.
- Each full run used a newly created empty database (`r10v_<random>`). The gated tests also create and drop their own databases.
- `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched. `docker ps` showed them running before and after.
- Removal (container, env file, connection file): see Cleanup below.

## Migrations on an empty database

| Check | Result | Label |
|---|---|---|
| `ai-eval-platform-migrate --check` on an empty database | exit 1; `ledger: schema_migrations (absent)`; `pending: 23`, listing `0000`–`0022` | TESTED AND PASSED |
| `ai-eval-platform-migrate` | exit 0; `applied 23 migration(s); 0 already applied; lock=postgresql-advisory.` | TESTED AND PASSED |
| `ai-eval-platform-migrate --check` | exit 0; `all migrations applied.` | TESTED AND PASSED |
| `ai-eval-platform-migrate` again | exit 0; `applied 0 migration(s); 23 already applied` | TESTED AND PASSED |
| Ledger and catalog | 23 ledger versions `0000`–`0022`; 64 public tables; `MigrationRunner.verify()` returned no mismatch | TESTED AND PASSED |

## Hand-written 0021 and 0022 expectations against the live schema

`check_expectations` ran against the migrated database for the `0021` and `0022` manifest entries. Both returned **0 mismatches**. The entries were not changed, and `expectations.json` is byte-identical to its slice 3b state.

Live objects not in the entries, compared one by one:
- **The same for all six tables:** primary keys, their `_pkey` indexes and unnamed foreign keys. The manifest convention for other migrations does not list these either.
- **`ux_judge_validation_records_root`:** an expression index that SQLite reflection cannot read, so it was left out on purpose in 3b. It is present on PostgreSQL.
- **`ck_judge_validation_records_validity_window`:** a PostgreSQL-only CHECK, left out of the manifest on purpose in 3b. It is present on PostgreSQL.

Triggers present as written:
- `case_outcomes`: `trg_case_outcomes_no_mutation` and three `enforce_tenant_parent` triggers (bundle, run, case).
- Registry: five `*_no_mutation` triggers (`judge_validation_registry_append_only`), `trg_judge_validation_records_lineage` and six tenant-parent triggers.

Label: TESTED AND PASSED. The hand-written entries are now PostgreSQL-verified. No difference had to be corrected.

## Defect found and fixed: ORM metadata missing three CHECKs

The first full PostgreSQL run failed one test: `tests/integration/test_postgres_migration_bootstrap.py::test_path_b_metadata_schema_matches_the_migration_chain`. Path B (`Base.metadata.create_all`) lacked three CHECKs that the migrations create:

| Constraint | Migration text | ORM before | ORM after |
|---|---|---|---|
| `ck_case_outcomes_validated_has_record` | `judge_validated = FALSE OR (judge_record_id IS NOT NULL AND judge_record_content_hash ~ '^[0-9a-f]{64}$')` | a portable `length(...) = 64` variant on every dialect | the exact migration text on PostgreSQL (`ddl_if(dialect="postgresql")`); the portable variant kept on SQLite only (`ddl_if(dialect="sqlite")`) |
| `ck_judge_validation_label_sets_isolation` | `annotation_isolation_attested = TRUE` | `annotation_isolation_attested` | `annotation_isolation_attested = TRUE` on every dialect |
| `ck_judge_validation_records_validity_window` | `valid_until IS NULL OR valid_until <= valid_from + INTERVAL '180 days'` | absent | declared for PostgreSQL only (SQLite has no `INTERVAL`) |

Fail-closed choices, made without asking:
- The ORM now matches the migration chain exactly on PostgreSQL. No allowlist entry was added to the bootstrap test.
- SQLite keeps an equivalent check where the PostgreSQL syntax cannot run.

Test change: `tests/migrations/test_judge_validation_registry_migration.py` had `SQL_ONLY_CHECKS = {"ck_judge_validation_records_validity_window"}` and compared `checks == in_sql - SQL_ONLY_CHECKS`. The exemption existed only because the ORM lacked the check. It is removed, so the test now requires the ORM to declare every SQL CHECK. That makes it stricter. Pre-change copies of `models.py` and this test are in `/mnt/c/Users/user/R10_2c_snapshots/pg_verification/`.

## PostgreSQL-gated tests

There are 27 test modules that reference `requires_postgres` or `DATABASE_URL`. That covers the 26 from earlier slices plus the new `tests/integration/test_postgres_registry_cli.py`. They include:
- the 5 tests in `tests/integration/test_postgres_case_outcomes_and_registry.py`;
- the migration-chain tests in `test_postgres_migration_bootstrap.py` (64 tables, latest `0022`) and `test_postgres_statistical_gate_evidence.py` (latest `0022`);
- the registry CLI against PostgreSQL.

| Run | Result | Label |
|---|---|---|
| First full run, before the ORM fix | 1 failed (path B, above), 180 passed, 7 skipped in 693.29 s | TESTED AND FAILED (fixed) |
| `test_postgres_migration_bootstrap.py` after the ORM fix | 5 passed in 34.61 s | TESTED AND PASSED |
| New PostgreSQL tests alone: `test_postgres_case_outcomes_and_registry.py` (5) and `test_postgres_registry_cli.py` (7) | 12 passed in 153.36 s | TESTED AND PASSED |
| **Final full run, after the last code change of Steps 1–3** | **181 passed, 7 skipped, 0 failed in 786.56 s** | TESTED AND PASSED |

The 7 skips are all in `tests/e2e/test_kafka_to_postgres.py`: no Kafka broker (`KAFKA_BOOTSTRAP_SERVERS` unset). Kafka was not in scope.

### New: `tests/integration/test_postgres_registry_cli.py` (7 tests)

The registry CLI against PostgreSQL, through `DATABASE_URL`:
- `register-study` plus `record` produce a `VALIDATED` record that `JudgeValidationRegistry.resolve` returns as `VALIDATED`;
- a `MUTABLE_ALIAS` binding records `INCONCLUSIVE` and resolves `MODEL_BINDING_UNPINNED`;
- a refused run (an external label set) exits 1 and leaves no exposure, label set or record. The PostgreSQL transaction rollback was verified;
- 4 parametrized cases: UPDATE or DELETE on rows written by the CLI is refused by the append-only trigger (`is append-only`), and the record still resolves `VALIDATED` afterwards.

## Cleanup

| Item | Result |
|---|---|
| Container logs scanned for the password before removal | 0 occurrences |
| `docker rm -f r10-registry-pg` | removed; it no longer appears in `docker ps -a` |
| Secret files (`pg.env`, `conn.txt`) and their directory | deleted |
| Other containers | not touched. Afterwards `docker ps -a` lists only `aidledger-c1-db-1` (Up 7 days, healthy) and `aidledger-t4-pg` (Up 2 weeks). |

## Not covered

- The 4.0.0 release writer (Step 3) on PostgreSQL. Its tests use the SQLite release fixtures. The PostgreSQL triggers it relies on (append-only, tenant parent) are covered by the 0021 tests above, not through the release service. Label: NOT TESTED.
- Kafka end-to-end: NOT TESTED (no broker).

## Full suite and import check

The full suite without `DATABASE_URL`, after the final change of Steps 1–3, gave 1 failed (the accepted benchmark flake), 5963 passed, 118 skipped and 21 xfailed. `import_check` found 290 modules, `RESULT: OK`. Details are in `docs/reports/R10_semantics_4_slice2.md`.
