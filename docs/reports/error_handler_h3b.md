# Error handler, slice H3b: one place decides about every repeat

Date: 2026-12-30. No Git command, no Docker, no real model call, no key read. No migration, rule, latency or existing hash changed.

## 1. What was built

- **One rule.** `decide_repeat` is asked by the HTTP call and by the job. `never_repeated` and `RETRYABLE_STATUSES` are gone. The new `evaluation/question_repeats.py` reads what the rule needs. An unknown stored value is never repeated.
- **HTTP.** The invoker asks its listener and knows no codes. A call sends 2 requests at most; `AI_EVAL_AGENT_MAX_ATTEMPTS` can only lower that. A refused repeat does not wait.
- **Job.** The raised error carries the run id, and `FailedAttempt.count` reads that stored row in its own transaction. The repeated job asks the rule again before it sends, so a new profile counts at once. An error without a run id has nothing to do with the agent and is repeated as before. A `RefusalCode` stops the job.
- **Undeclared tools** are found in the stored steps, not in the `TOOL_UNDECLARED` gaps. A gap names no tool, and none is written while there is no profile.
- **What the user sees** in the error text of the job: the failure, `Not repeated: <code>.`, the fixed text, and `First failure: <code>, HTTP <status>.` The worker logs only codes and error types; it used to log the error text.

## 2. New numbers in `tools/full_run/scenarios.py`

| Scenario | Attempts, requests | Why |
|---|---|---|
| 401, body not JSON, unknown stop code | 3, 18 → 1, 6 | 5 answers, then one request that is never repeated |
| connection closes mid answer | 3, 18 → 2, 8 | 5 answers once, then 2 requests in the first job and 1 in the second; 7 runs |
| agent slow, event refused, write handling missing | 3 → 1 attempts | Timeout, invalid output and a refusal are never repeated |
| agent stopped | 3 → 2 attempts | 2 requests, then the third |

HTTP 500 once stays at 21 requests. Four scenarios now also expect the `AGENT_CALL_FAILED` entries that exist since H2.

## 3. Checks

`PYTHONPATH` set, one process at a time, `python -m pytest -q -p no:cacheprovider <files>`, no source change afterwards.

| Files | Result | Label |
|---|---|---|
| `test_repeated_questions.py` on the old code (49 tests then) | 40 failed, 9 passed | Failed first; the 9 guard old behaviour |
| `test_repeated_questions.py`, `test_one_repeat_rule.py` | 71 passed | TESTED AND PASSED on SQLite |
| Invoker, attempts, ledger, rule, fault proxy (12 files) | 376 passed | TESTED AND PASSED |
| Worker, jobs, kept answers, claimed stops, stored answers (16 files) | 299 passed, 4 skipped | TESTED AND PASSED on SQLite; the 4 need PostgreSQL |
| Executor, run lifecycle, steps (6 files) | 121 passed | TESTED AND PASSED on SQLite |
| Release service, resume, reconcile, change trigger, worker metrics (15 files) | 116 passed | TESTED AND PASSED on SQLite |
| `test_postgres_repeated_questions.py` (5), `..._call_attempts_of_workers.py` (3), `..._kept_answers.py` (3) | skipped | **NOT TESTED** |
| `tests/tools/test_full_run.py`, imports the changed scenarios | 22 passed | TESTED AND PASSED, without Docker |
| Full suite, full-run scenarios | not run | **NOT TESTED** |

Existing tests changed on purpose:

| Test | Old → new |
|---|---|
| `test_agent_failure_codes.py` | 429, 500, 502, 503, refused connection: 3 → 2 requests; 504: 3 → 1; lost connection: 1 → 2 |
| `test_run_attempts.py` | Three rows now need two jobs; refused connection 3 → 2 rows; connect timeout 1 → 2; pause 1500 → 500 ms |
| `test_http_invoker.py`, `test_http_invoker_connection.py`, `test_full_run_6a_faults.py` | Setting 4 → 2; proxy error 3 → 2; lost answer 1 → 2 |
| `test_claimed_stop_codes.py`, `test_write_handling_refusal.py` | Unknown code and refusal: 3 → 1 attempts |
| `test_kept_answers.py` | A closed good row whose run is not completed: asked again → job stops |
| `test_step_limit.py`, `test_repeat_policy.py` | Two tests of `never_repeated` and one of the status mapping now test the rule and the public function |
| `kept_answer_support.py`, `dying_worker.py`, `test_call_attempt_causes.py`, `test_compare_agent_calls.py`, `test_failed_call_ledger*.py`, two PostgreSQL files | Same numbers; the agent now fails in a way that may be repeated |

## 4. Files

- New: `src/ai_eval_platform/evaluation/question_repeats.py`, `tests/evaluation/repeat_support.py`, `tests/evaluation/test_one_repeat_rule.py`, `tests/worker/repeat_support.py`, `tests/worker/test_repeated_questions.py`, `tests/integration/test_postgres_repeated_questions.py`, this report.
- Changed in `src/ai_eval_platform/`: `evaluation/` `agent_failure.py`, `agent_stop.py`, `engines/http_invoker.py`, `plan_executor.py`, `repeat_cause.py`, `repeat_policy.py`, `run_attempts.py`; `release/` `failed_attempt.py`, `service.py`; `storage/` `agent_call_attempts.py`, `coverage_gaps.py`; `worker/evaluation_worker.py`.
- Changed elsewhere: `tools/full_run/scenarios.py`; all existing tests in the table above, with `tests/integration/test_postgres_call_attempts_of_workers.py` and `test_postgres_kept_answers.py`.

## 5. Open questions

1. **The API does not show the reason.** `GET /executions/{id}` returns only the status, so the code is visible only in the job row. Should the API return the code and the fixed text?
2. **An answer that the database could not store** is treated like a lost worker: asked again only when harmless, because the agent already did its work. Is that right?
3. Rows of lost workers count as requests here, because they are in `agent_call_attempts`. Reclaim and reconcile can still go over 3 until H3d.
4. The scenarios expect `FIELD_MISSING run_settings`; the code writes `run_started.run_settings` and more fields. INSPECTED on SQLite only and not changed; a full run may fail there.
5. The search for undeclared tools reads all tool steps of a version once per failed case. Its cost on a large PostgreSQL table was not measured.
6. `src/ai_eval_platform/scratchpad/` holds old scripts, two of which are not valid Python. The rule test skips the folder. Can it go?
