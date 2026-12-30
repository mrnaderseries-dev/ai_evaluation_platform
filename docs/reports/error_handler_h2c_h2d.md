# Error handler, slices H2c and H2d: what was invalid, and numbers per version

Date: 2026-12-30. No Git command, no Docker, no real model call, no key read. No migration changed.

## 1. What was built

- **H2c, detail:** every refused answer is raised with `refused_answer(message, detail_code, detail_field)`. The detail travels on the error into the row. All real refusals fit the existing names. A test fails if the invoker or executor refuses an answer another way.
- **H2c, ledger:** `record_failed_call` writes at most one `AGENT_CALL_FAILED` per run, in the transaction that ends the run, through the same savepoint as the other gaps. Its code is the first failure stored for the run. Section 8 of the contract is updated.
- **H2d:** `call_numbers` in `storage/agent_call_numbers.py` returns the numbers per version, or nothing for an execution without rows. `compare` shows them after performance:

```
REACHING THE AGENT: a wrong answer counts as a success here
  This part does not change the decision.
  baseline old: not recorded
  candidate new: reached at the first attempt 95 of 100 cases, at the last attempt 99 of 100
    repeats: 4 HTTP after SERVICE_UNAVAILABLE, 1 JOB after no failure
    asked again although already answered: 1 (case-1)
    not finished, counted as neither: 1 (case-2)
```

## 2. Choices

1. `DetailCode` moved to `evaluation/agent_failure.py`, so the invoker does not import storage. The old import still works.
2. An exceeded event limit is also `STEP_REFUSED`, because it leaves an `EVENT_REFUSED` gap with the exact code.
3. A 503 followed by a refused step leaves only `EVENT_REFUSED`. The 503 is still in the attempt rows.
4. A 503 followed by a step limit or claimed stop code does leave an entry, because not every request was answered.
5. A case with any open row counts as neither success, but stays in the denominator.
6. "Already had an answer" means an earlier request without a failure in a completed run. A step limit is not an answer.

## 3. Checks

One process at a time, `PYTHONPATH` set to this folder. No tested code changed after its run.

| Check | Result | Label |
|---|---|---|
| New H2c tests on the old code | failed: no detail, no entry | Failed first; tests that guard old behaviour passed |
| New H2d tests before the code | failed: module missing | Failed first |
| Ledger, invoker, executor, lifecycle, worker, decision hashes 2.0.0 to 5.0.0 | 589 passed, 9 skipped | TESTED AND PASSED on SQLite |
| New H2c and H2d tests, attempt rows, compare | 264 passed, 14 skipped (the two rows below) | TESTED AND PASSED on SQLite |
| `tests/integration/test_postgres_failed_calls.py` | 7 skipped | **NOT TESTED** |
| `test_compare_shop_versions_full.py` (needs the shop agent and Docker) | skipped | **NOT TESTED** |
| Full suite | not run, laptop limit | **NOT TESTED** |

## 4. What the design got wrong or leaves open

1. Section 4 gives `stop_reason` and `claimed_stop_code` only `UNKNOWN_VALUE`. A number there is `WRONG_TYPE`.
2. Section 6 counts a completed run as first-attempt success. After 503, 200 the run is completed, but attempt 1 failed. The code also requires that the attempt has no failure, as you asked.
3. A broken HTTP status line is `INVALID_RESPONSE` without a detail: no answer was read, so none was refused.
4. A lost run that nobody closes (`reconcile`, H3) has no entry yet, and its case shows as not finished.
