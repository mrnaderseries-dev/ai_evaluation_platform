# Error handler, slices H2c and H2d, with the fixes after review

Date: 2026-12-30. No Git command, no Docker, no real model call, no key read. No migration changed.

## 1. What was built

- **H2c:** every refused answer carries `detail_code` and, where one field is the reason, `detail_field`. A run with a failed request has at most one `AGENT_CALL_FAILED` entry, with the code of its first failure.
- **H2d:** `call_numbers` gives the numbers per version; `compare` shows them after performance:

```
REACHING THE AGENT: a wrong answer counts as a success here
  This part does not change the decision.
  baseline old: asked 5 of 100 planned cases, reached at the first attempt 4 of 5, at the last attempt 5 of 5
    repeats: 1 HTTP after SERVICE_UNAVAILABLE
  candidate new: not asked, 100 planned cases
```

## 2. Fixes after review

1. **Unstorable text** is `INVALID_RESPONSE`, `OUT_OF_RANGE`, with the field, checked before anything of the answer is stored:

| Text | NUL | Unpaired surrogate such as `\ud800` |
|---|---|---|
| `content` (text column) | refused | refused |
| resource, model, version, provider, tool name, error code | refused for a tenant | refused (the event contract takes none) |
| citation, context text, tool arguments, result and error, `events` | refused for a tenant | refused for a tenant |
| a value that is not stored, such as a citation without a resource | accepted | accepted |

   The tenant matters because the trigger of migration `0014` runs `to_jsonb` on each event of a tenant, and `jsonb` takes neither. Without a tenant the escaped text is stored as before. `NaN` and endless numbers in tool arguments and results are refused too: PostgreSQL never stored them. A surrogate in a typed field inside `events` stays `STEP_REFUSED`.
2. **Unreadable answers** are `OUT_OF_RANGE`: more than 200 levels or 4300 digits, counted in the text before Python reads it. `MAX_ARGUMENT_DEPTH` (100) exists only in `tools/standins`; it also counts without recursion. 200 leaves room for the levels around the arguments. Arguments sent as JSON text had the same defect and are refused with the field `tool_calls`.
3. **Database errors:** both engines use `hide_parameters`. That is not enough on PostgreSQL, whose `DETAIL` line repeats the whole row, so only the main message is kept.
4. **Numbers:** planned cases are shown; "not asked" and "not recorded" are separate.
5. **Ledger rule:** changed as decided, read from the row of the first failed request. The old test for 503 and then a refused step was changed on purpose. Contract section 8 is updated; section 4.2 names the new limits.

## 3. Checks

One process at a time, `PYTHONPATH` set to this folder, after the last code change.

| Check | Result | Label |
|---|---|---|
| New tests on the old code | 90 failed (14 of them by a mistake in a test helper, now fixed) | Failed first |
| New tests, invoker, executor, worker, ledger, compare, decision hashes | 932 passed, 64 PostgreSQL cases skipped | TESTED AND PASSED on SQLite |
| PostgreSQL: 48 new cases in `test_postgres_unusual_answers.py`, 16 older ones | skipped | **NOT TESTED** |
| Full suite, `test_compare_shop_versions_full.py` | not run | **NOT TESTED** |

The `DETAIL` fix was tested with a real psycopg error object, and the tenant rule with a check that imitates PostgreSQL. Both still need the PostgreSQL run.

## 4. Open

1. An answer with 201 to about 900 levels was accepted before and is now refused.
2. An answer that is not JSON, and the body of an HTTP error, still put up to 300 characters into the job error and the worker log. This is old behaviour, not a database error, so it was not changed.
3. A broken HTTP status line is `INVALID_RESPONSE` without a detail. A lost run that nobody closes (H3) has no entry yet.
