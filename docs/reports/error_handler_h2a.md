# Error handler, slice H2a: the table for every request to an agent

Date: 2026-12-30. Nothing calls the new module yet. No Git command, no Docker, no real model call, no key read.

## 1. What was built

- **Migration `0027`**: table `agent_call_attempts`, the trigger that allows only open to closed, and `AGENT_CALL_FAILED` in both gap CHECK constraints. The model, `GapKind` and `expectations.json` match it.
- **`storage/agent_call_attempts.py`**: `open_attempt`, `close_attempt`, `close_lost_attempts`, `attempts_of_execution`. They use the caller's session, never commit and never hide a storage error.

## 2. Choices

1. **Attempt number:** next number, insert, and try again if another worker took it. The unique constraint decides, so no other table is locked. After 50 tries it raises.
2. **DELETE is refused**, as in the gap tables. All foreign keys are `RESTRICT`, as in `case_outcomes`.
3. **Tenant:** owner and version are copied from the run. Triggers refuse a run, execution or version of another tenant. **The case has only a foreign key**, because a tenant's job may use a dataset without an owner today, and a guard would refuse it.
4. **Failure and detail codes are also checked in the database**, so a new code needs a migration; a test fails if they differ. `detail_field` is checked only in Python.
5. **Added rules:** a detail needs a failure code, a field needs a detail, and the four whole-answer details take no field. HTTP status may be 100 to 999, because Python accepts that range from a server.
6. Error messages never repeat a refused value.

## 3. Checks

One process, `PYTHONPATH` set to this folder. **Without it, Python here loads the package from `ai-evaluation-platform`, so tests would check the wrong code.**

| Check | Result | Label |
|---|---|---|
| New storage and migration tests against a version without the rules | 54 failed, 48 passed | Failed first, as required |
| Storage tests for attempts, gaps and tables, and `tests/migrations` | 373 passed | TESTED AND PASSED |
| Decisions under 2.0.0 to 5.0.0 with attempt rows: hash as before, all other tables unchanged | 4 passed | TESTED AND PASSED |
| Seven PostgreSQL files, 69 tests, 24 of them new | 69 skipped | **NOT TESTED** |

The 5.0.0 hash was recorded on the old code before the first change. The decision test guards old behaviour; before the module existed it failed only on the import. The trigger, the tenant guards, the upgrade from `0026` and two workers at once exist only in the PostgreSQL tests, so **they are unproven until the reviewer runs them**.

Existing tests changed because `0027` is now the newest migration: version lists and counts in six PostgreSQL files, the "latest" check of `0026`, and the table list. The "ten kinds" test of `0025` still checks those ten and now also that `0025` does not contain the new one.

## 4. What the design got wrong or leaves open

1. **`INVALID_OUTPUT` is a stop reason, not a failure code.** The code is `INVALID_RESPONSE`, and that is what is stored.
2. **`STEP_REFUSED` and `CONFLICTING_FIELDS` are found after the invoker has returned** (`evaluation/plan_executor.py`), so the attempt must stay open until then. INSPECTED ONLY.
3. **An end before the start is refused.** If a clock steps back, closing raises, also for a lost worker. H2b must decide what happens then.
4. **H2b must lock the run and check that it is still running before it opens a repeat.** Otherwise a worker that lost its job can leave an open row that nobody closes.
5. The cause is not defined for a case that is asked for the first time in a repeated job: `FIRST` or `JOB`.

Not updated: the kind table in section 8 of the event contract, and the "27 migrations" line in `CLAUDE.md`.
