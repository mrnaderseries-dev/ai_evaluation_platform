# Error handler, slice H3d: lost workers are counted

Date: 2026-12-31. No Git command, no Docker, no real model call, no key read. No migration, latency, decision, hash or `repeat_policy.py` changed.

## 1. What was built

- **One recovery**, `release/job_recovery.py`, used by the worker, `reconcile` and a direct `resume`. In one transaction, with the job row locked, it checks status, token and lapsed lease, closes the lost runs and requests, counts the attempt once and asks the rule. Then it hands the job over or ends it as `failed`. The check and the count are one conditional update, so a second finder changes nothing.
- **What the user sees:** `Not repeated: <code>. First failure: WORKER_LOST.` If the same question failed earlier in another way, that earlier failure is named.
- **Failed jobs:** `reconcile`, the change trigger and `resume` continue one only when attempts are left and the rule allows its last failed question. Otherwise they report the code (`skipped`, `refused`) and change nothing. A sweep reports a lost job that it ended as `ended`.
- **Lease check**, `evaluation/held_lease.py`: the last step of the transaction that opens a run compares owner and token. A caller without a lease is not checked.
- **Every repeat under a lease asks the rule**, also after a takeover or by a person. Before, only job repeats did.

## 2. Choices

1. A failure outside a worker is now counted too, and the job stays `failed`. Otherwise sweeps would have no limit.
2. A lost run without a stored request row (before H2) counts as one request that may have reached the agent.
3. A job that stopped with a `RefusalCode` may be continued by a sweep within the 3 attempts, because the cause can be repaired. A refusal that still holds sends nothing.
4. `claim_jobs` leaves `running` jobs alone unless its caller gives it the recovery.

## 3. Scenario `worker_killed`

Attempts 0 → **1**: the lost attempt counts. Requests, now checked: **21** = 20 questions + the interrupted one again. Measured cases stay 20. No other scenario kills a worker or sweeps, so no other number changes. INSPECTED ONLY.

## 4. Checks

`PYTHONPATH` set, under the shared lock, one process: `python -m pytest -q --tb=short -p no:cacheprovider <files>`. The three passing rows ran after the last source change.

| Files | Result | Label |
|---|---|---|
| `test_lost_workers.py` on the old code (33 tests then) | 31 failed, 2 passed | Failed first; the 2 guard old behaviour |
| `tests/worker` (with 35 tests in `test_lost_workers.py`) | 276 passed, 9 skipped | TESTED AND PASSED on SQLite |
| `tests/orchestration`, 4 of `tests/observability`, 11 of `tests/evaluation`, attempt storage, `test_full_run.py`, `test_compare_agent_calls.py` | 504 passed | TESTED AND PASSED on SQLite |
| 20 of `tests/release`, decision rules 2, 4 and 5, `test_evaluations_api.py`, `test_semantics_enforcement.py` | 414 passed | TESTED AND PASSED on SQLite |
| `test_postgres_lost_workers.py` (10), the other PostgreSQL files below | not run | **NOT TESTED** |
| Full suite, full-run scenarios | not run | **NOT TESTED** |

The race of two workers and a sweep also passed once on SQLite. That proves the count, not the PostgreSQL locks.

Existing tests changed on purpose:

| Test | Old → new |
|---|---|
| `test_stuck_failed_jobs.py`, execution outside a worker | 0 → 1 attempts |
| `test_kept_answers.py`, step limit and claimed stop code | second `resume` asks again (2 requests) → refused (1) |
| `test_call_attempt_causes.py` | `PERSON`: job at 3 attempts → at 1; `RECLAIM`: now with a profile |
| `test_worker_lost_runs.py` | its runs now have a version with a harmless profile |
| `test_postgres_worker_crash.py` | seeded attempts 1 → 0, profile added |
| `test_postgres_call_attempts_of_workers.py` | attempts set to 0 each round; the takeover uses the recovery |
| `test_job_claim_postgres.py` | the claim of a `running` job passes a recovery |

## 5. Files

- New: `src/ai_eval_platform/release/job_recovery.py`, `src/ai_eval_platform/evaluation/held_lease.py`, `tests/worker/lost_worker_support.py`, `tests/worker/test_lost_workers.py`, `tests/integration/test_postgres_lost_workers.py`, this report.
- Changed in `src/ai_eval_platform/`: `evaluation/` `question_repeats.py`, `repeat_cause.py`, `run_attempts.py`; `release/` `domain.py`, `failed_attempt.py`, `service.py`; `storage/` `agent_call_attempts.py`, `repositories.py`; `worker/evaluation_worker.py`; `orchestration/change_trigger.py`.
- Changed elsewhere: `docs/operations.md`, `tools/full_run/scenarios.py`, `tests/worker/dying_worker.py`, and the seven test files above.

## 6. Known limit

A worker that dies after its claim but before the job is `running` is not counted. The lease of a job waiting in a batch lapses in the same way without a loss, so counting it could fail healthy jobs. Decided by the owner: it stays as it is.

## 7. After the review (714 tests with PostgreSQL passed, committed)

**One bad job no longer blocks the queue.** The worker, `reconcile` and a direct `resume` recover each job in its own savepoint. When it fails, nothing of that job changes and one log line names the execution id and the error type, never the text. The next job takes its place, so this also works with a batch size of 1. `reconcile` reports the bad job as `skipped` with `RECOVERY_FAILED`; it does not count towards the limit, so a report can hold more than `limit` jobs.

**`reconcile` reads in a new order:** `running` jobs with a lapsed lease, oldest first; then `failed` jobs with attempts left, newest first. A `failed` job at its attempt limit is not read. "Newest first" is applied to the failed jobs only: every recovered lost job leaves the list, so oldest first is fair there.

| Files | Result | Label |
|---|---|---|
| 8 new or changed tests on the old code | 8 failed | Failed first |
| `tests/worker`, `test_lease_and_reconcile.py`, `test_resume_path.py`, after the last source change | 298 passed, 9 skipped (PostgreSQL) | TESTED AND PASSED on SQLite |
| `test_postgres_lost_workers.py`: 3 new tests, a bad job in front of a good one | not run, only collected | **NOT TESTED** |
| The other files of section 4 | not run again | NOT TESTED after this change |

Tests changed on purpose: `test_a_crash_during_the_recovery_counts_nothing`: the worker raises → it goes on, and nothing is changed. `test_sweeps_stop_at_three_attempts`: a job at 3 attempts is reported as `skipped` by every sweep → it is not read (`scanned == 0`), and a direct `resume` still names `LIMIT_REACHED`.

Files changed: `release/job_recovery.py`, `release/service.py`, `storage/repositories.py`, `worker/evaluation_worker.py` (all in `src/ai_eval_platform/`), `docs/operations.md`, `tests/worker/lost_worker_support.py`, `tests/worker/test_lost_workers.py`, `tests/integration/test_postgres_lost_workers.py`, this report.

## 8. Open questions

1. A failed job that has attempts left but may never be repeated (`NEVER_REPEATED`, `NOT_PROVEN_HARMLESS`) is still read. 25 newer ones of these can hide an older job that may continue. Should the reason be stored, so that `reconcile` can leave them out?
2. A bad job is tried again at every claim and every sweep, without a pause or a limit, and logs one line each time. Should it wait longer after each failure, or end after some failures?
