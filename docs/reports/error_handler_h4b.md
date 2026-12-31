# Error handler, slice H4b: storage for investigations

Date: 2026-12-31. No Git command, no Docker, no real model call, no key read. Nothing calls the new code yet.

## 1. What was built

- **Migration 0028**: `case_investigations` (one row per failed run) and `investigation_requests` (one row per request, stored before it is sent). Triggers: a request changes once, from open to closed; an ended investigation never changes; what it is about never changes; nothing is deleted; job, run, both agent versions and the investigation of a request have the same tenant.
- **`storage/case_investigations.py`**: create, claim, renew, open, close, finish, read. It uses the caller's session and never commits. Opening locks the job, then the investigation, checks the token and the lease, and counts.
- **`worth_investigating`** in `investigation.py`: the table of design section 4, with a stable reason code. An undecided code sends nothing and makes a test fail.

## 2. Choices

1. **The limit of 6 counts per case and job**, not per investigation. Two failed runs of one case share the 6. The control request counts for the case that is investigated.
2. **A failure not worth a request is stored at once** as `NOT_INVESTIGATED` with its reason, so every failed case can be listed.
3. **The verdict is computed from the stored rows**; the caller cannot pass one in.
4. "Not proven harmless" has two codes, one per version, so no extra column is needed.
5. One investigation has at most one open request. It cannot end while one is open.
6. A lapsed lease may not send. It may still store a result that arrived, as long as nobody took over.
7. A case, its dataset version and the control case have only their foreign key, as in migration 0027 (owner decision after the review): a tenant's job may use a dataset without an owner.
8. `renew_lease` extends a lease for the same owner and token and refuses everybody else. It never makes a lease shorter. A lapsed lease can be renewed while nobody took over, like the lease of a job.

## 3. Checks

`PYTHONPATH` set to this folder, one process, under the test lock, `python -m pytest -q -p no:cacheprovider <files>`.

| Check | Result | Label |
|---|---|---|
| Four new or extended test files before the code existed | 4 import errors | Failed first, but only because the code was missing |
| Each of 21 rules broken once in a copy of the code | a test failed 21 of 21 times | TESTED AND PASSED; shows that the tests guard the rules |
| Review of the first version, reported by the owner | 714 passed with PostgreSQL | before the changes below; not run by me |
| New owner-check test against the old migration | 2 failed | Failed first, for the right reason |
| New renewal tests before `renew_lease` existed | import error | Failed first, but only because the code was missing |
| 8 mistakes put into the renewal, one at a time, in a copy | a test failed 8 of 8 times | TESTED AND PASSED |
| Rules, storage, table list, `tests/migrations`, decisions and hashes of 2.0.0 to 5.0.0 with investigation rows | 875 passed | TESTED AND PASSED on SQLite, after the last code change |
| `test_postgres_case_investigations.py` after the changes (58 tests) | loaded only, not run | **NOT TESTED** |
| Full suite | not run | **NOT TESTED** |

Triggers, `SKIP LOCKED`, the locks behind both limits and the tenant check exist only on PostgreSQL. On SQLite only the logic and the SQL text were tested. So the SQLite test of a dataset without an owner could not fail before the change; its PostgreSQL twin is the real proof. The entry in `expectations.json` was made from the migration text, not from a PostgreSQL catalog as its documentation asks. It lists no triggers, so only its checksum changed after the review.

Tests that pin the newest migration or the table list, changed on purpose: `test_agent_call_attempts_migration.py` (0027 is no longer the newest), `test_models_and_tables.py` (two tables more), and in `tests/integration/test_postgres_`: `agent_call_attempts`, `event_producers`, `limits_and_resolutions`, `profiles_and_gaps`, `semantics_4_release`, `statistical_gate_evidence`, `migration_bootstrap` (28 → 29 migrations, 68 → 70 tables).

## 4. Files

- New: `src/ai_eval_platform/migrations/0028_case_investigations.sql`, `src/ai_eval_platform/storage/case_investigations.py`, `tests/storage/investigation_support.py`, `tests/storage/test_case_investigations.py`, `tests/migrations/test_case_investigations_migration.py`, `tests/release/test_investigations_never_change_a_release.py`, `tests/integration/test_postgres_case_investigations.py`, this report.
- Changed: `src/ai_eval_platform/migrations/expectations.json`, `src/ai_eval_platform/storage/models.py`, `src/ai_eval_platform/evaluation/investigation.py`, `tests/evaluation/test_investigation.py`, and the nine pinned tests above.
- Changed after the review: migration 0028, `expectations.json`, `storage/case_investigations.py`, `CLAUDE.md` (29 migrations, `0000` to `0028`), `investigation_support.py`, `test_case_investigations.py`, `test_case_investigations_migration.py`, `test_postgres_case_investigations.py`, this report.

## 5. Open questions

1. The database now also accepts a case of **another tenant**, not only one without an owner, as migration 0027 does. Should H4d check that the case belongs to the job before it creates an investigation?

Decided by the owner: two failed runs of one case share the 6 requests; a lease can be renewed; a dataset without an owner is allowed.
