# Error handler, slice H4b: storage for investigations

Date: 2026-12-31. No Git command, no Docker, no real model call, no key read. Nothing calls the new code yet.

## 1. What was built

- **Migration 0028**: `case_investigations` (one row per failed run) and `investigation_requests` (one row per request, stored before it is sent). Triggers: a request changes once, from open to closed; an ended investigation never changes; what it is about never changes; nothing is deleted; every parent has the same tenant.
- **`storage/case_investigations.py`**: create, claim, open, close, finish, read. It uses the caller's session and never commits. Opening locks the job, then the investigation, checks the token and the lease, and counts.
- **`worth_investigating`** in `investigation.py`: the table of design section 4, with a stable reason code. An undecided code sends nothing and makes a test fail.

## 2. Choices

1. **The limit of 6 counts per case and job**, not per investigation. Two failed runs of one case share the 6. The control request counts for the case that is investigated.
2. **A failure not worth a request is stored at once** as `NOT_INVESTIGATED` with its reason, so every failed case can be listed.
3. **The verdict is computed from the stored rows**; the caller cannot pass one in.
4. "Not proven harmless" has two codes, one per version, so no extra column is needed.
5. One investigation has at most one open request. It cannot end while one is open.
6. A lapsed lease may not send. It may still store a result that arrived, as long as nobody took over.
7. Case and dataset must have the same owner as the run, as in migration 0021. Migration 0027 does not check the case.

## 3. Checks

`PYTHONPATH` set to this folder, one process, under the test lock, `python -m pytest -q -p no:cacheprovider <files>`.

| Check | Result | Label |
|---|---|---|
| Four new or extended test files before the code existed | 4 import errors | Failed first, but only because the code was missing |
| Each of 21 rules broken once in a copy of the code | a test failed 21 of 21 times | TESTED AND PASSED; shows that the tests guard the rules |
| Rules, storage, table list, `tests/migrations`, decisions and hashes of 2.0.0 to 5.0.0 with investigation rows | 862 passed | TESTED AND PASSED on SQLite, after the last change |
| `test_postgres_case_investigations.py` and the 7 PostgreSQL files with new version numbers | loaded only, not run | **NOT TESTED** |
| Full suite | not run | **NOT TESTED** |

Triggers, `SKIP LOCKED`, the locks behind both limits and the tenant check exist only on PostgreSQL. On SQLite only the logic and the SQL text were tested. The entry in `expectations.json` was made from the migration text, not from a PostgreSQL catalog as its documentation asks.

Tests that pin the newest migration or the table list, changed on purpose: `test_agent_call_attempts_migration.py` (0027 is no longer the newest), `test_models_and_tables.py` (two tables more), and in `tests/integration/test_postgres_`: `agent_call_attempts`, `event_producers`, `limits_and_resolutions`, `profiles_and_gaps`, `semantics_4_release`, `statistical_gate_evidence`, `migration_bootstrap` (28 → 29 migrations, 68 → 70 tables).

## 4. Files

- New: `src/ai_eval_platform/migrations/0028_case_investigations.sql`, `src/ai_eval_platform/storage/case_investigations.py`, `tests/storage/investigation_support.py`, `tests/storage/test_case_investigations.py`, `tests/migrations/test_case_investigations_migration.py`, `tests/release/test_investigations_never_change_a_release.py`, `tests/integration/test_postgres_case_investigations.py`, this report.
- Changed: `src/ai_eval_platform/migrations/expectations.json`, `src/ai_eval_platform/storage/models.py`, `src/ai_eval_platform/evaluation/investigation.py`, `tests/evaluation/test_investigation.py`, and the nine pinned tests above.

## 5. Open questions

1. **A lease cannot be renewed.** It must be longer than all requests of one investigation, or H4c adds a renewal. The trigger allows one.
2. Should two failed runs of one case really share 6 requests? I took the stricter reading.
3. A tenant's run with a case or dataset that has no owner is refused (choice 7). H4d must not let that refusal undo the end of the job.
4. `CLAUDE.md` still says 28 migrations up to `0027`. I did not change it.
