# Stuck failed jobs: the attempt is counted where it ends

Date: 2026-12-30. No Git command, no Docker, no real model call, no key read. No migration. Nothing is BLOCKED.

## 1. Results

- **A job with attempts left no longer stays `failed`.** The release service writes the failure, the count and the next status (`retry_pending` or `failed`) in one transaction. In the test the worker process is killed right after it; the next worker finishes the job.
- **A failed lease renewal after that transaction loses nothing.** The attempt is already counted, and the worker only reports it.
- **`STEP_LIMIT` and claimed codes are never repeated.** `never_repeated` decides both, in one place (`FailedAttempt.count`). `stopped_at_step_limit`, `repeat_step_limit` and the special path in the worker are gone.
- **One failed attempt is counted once.** The worker counts only a failure that the service did not record.
- **A worker that lost its lease writes nothing**, and a failure outside a worker gives `failed` with `attempt_count` unchanged, as before.
- **No conflict markers remain** in `src`, `tests`, `tools` and `docs`. The two conflicts in `evaluation_worker.py` were the only ones.

## 2. Tests that expected a repeated `STEP_LIMIT`

**I found none in `tests/worker/test_stuck_failed_jobs.py`, so I did not change that file.** Its two tests with a `STEP_LIMIT` case already expect `failed` after attempt 1 of 3 and no new claim:

- `test_a_job_that_must_stay_failed_stays_failed_after_a_killed_worker`
- `test_a_failed_renewal_revives_no_job_that_must_stay_failed`

`test_a_step_limit_is_asked_once_even_when_the_next_answer_would_be_right` in `test_claimed_stop_codes.py` covers a living worker.

## 3. Changed files

Changed now:

| File | Why |
|---|---|
| `src/ai_eval_platform/worker/evaluation_worker.py` | Conflicts resolved: new counting kept, H1c behaviour kept through `FailedAttempt.count`; special `STEP_LIMIT` path removed |
| `src/ai_eval_platform/release/failed_attempt.py` | Uses `never_repeated`; `stopped_at_step_limit` and `repeat_step_limit` removed; `schedule` merged into `count`, its only remaining caller |
| `src/ai_eval_platform/release/service.py` | The call in `_mark_execution_failed` no longer passes `repeat_step_limit` |
| `docs/reports/stuck_job_fix.md`, new | This report |

Already there from the interrupted part and not changed now: the counting call in `_mark_execution_failed`, `tests/worker/test_stuck_failed_jobs.py` and `tests/worker/dying_worker.py`.

## 4. Checks

| Check | Result | Label |
|---|---|---|
| `tests/worker` and `tests/evaluation/test_step_limit.py`, one process, after the last code change | 77 passed, 9 skipped | TESTED AND PASSED |
| Search for conflict markers and for the removed names | No match | TESTED AND PASSED |
| 9 PostgreSQL tests: 5 in `test_job_claim_postgres.py`, 4 in `test_stuck_failed_jobs.py` (killed worker) | Skipped, no `DATABASE_URL` | NOT TESTED |
| Decisions, hashes, scores and events stay identical | No code that builds them was changed | INSPECTED ONLY |
| All other test folders, including `tests/release` and `tests/orchestration`, and the packaging check | Not run, as instructed | NOT TESTED |

The killed-worker tests passed on SQLite only.

## 5. Still open

The attempt of a worker that dies before `failed` is written is still not counted. That is H3.
