# Error handler, slice H2b: a row for every request to an agent

Date: 2026-12-30. No Git command, no Docker, no real model call, no key read. Migration `0027` is unchanged.

## 1. What was built

- **`evaluation/run_attempts.py`** opens the first row in the transaction that starts the run and closes the open row in the one that ends it. A repeat takes one extra transaction.
- **The invoker knows nothing about the database.** It gets a `RepeatListener` with two methods: `request_failed`, and `may_repeat` directly before the repeat is sent. Only an invoker with `accepts_repeat_listener` gets one, so other invokers and test fakes need no change.
- **`reached_agent`** comes from a connection class that notes when connecting, with TLS, has succeeded. Proxies, TLS checks and redirects still use the standard Python handlers.
- **Cause:** the worker says `RECLAIM`, `reconcile` says `PERSON`, everything else is `JOB`. The attempt number decides `FIRST`.
- `close_lost_runs` closes open rows as `WORKER_LOST`. A clock that steps back gives an end equal to the start.
- The kind table of the event contract and the migration count in `CLAUDE.md` are updated.

## 2. Choices

1. **The repeat is stored after the pause, not before it.** So a run closed during the pause is noticed, and there is no row for a request that was never sent. If the worker dies in the pause, the row says `WORKER_LOST`, not the failure that was seen.
2. **Lock order: first the job, then the run.** A claim locks the job and then the run. The other order could end in a deadlock, because a new row also locks its job.
3. **Storing a repeat is not counted in the agent's latency.** Failed requests and pauses still are, as before.
4. `RECLAIM` and `PERSON` apply to every case asked again in that pass, also to cases that already had an answer.
5. If the agent answered but the platform could not store the answer, the row is `WORKER_LOST` with `YES`, like the stop reason of the run.
6. A proxy that opens no tunnel is `NO`: the request was never sent.

## 3. Checks

One process at a time, `PYTHONPATH` set to this folder, run after the last code change.

| Check | Result | Label |
|---|---|---|
| New attempt and connection tests on the old code | 42 failed, 2 passed | Failed first; the two guard old behaviour |
| New attempt and connection tests, storage tests | 111 passed | TESTED AND PASSED |
| Invoker, executor, run lifecycle, worker, reconcile, decision hashes 2.0.0 to 5.0.0 | 437 passed, 9 PostgreSQL cases skipped | TESTED AND PASSED on SQLite |
| Dead worker, race and lock order in `test_postgres_call_attempts_of_workers.py` | 3 skipped | **NOT TESTED** |
| Other release tests and the full suite | not run, laptop limit | **NOT TESTED** |

Row locks exist only on PostgreSQL, so choice 2 is unproven until the reviewer runs that file. A worker process that was really killed was tested on SQLite.

Two existing tests changed. An end before the start is now stored as the start, as you decided. The decision test expects 180 rows, not 120, because the executor now adds one per question; its hashes are the same.

## 4. What the design got wrong or leaves open

1. **`reconcile` does not close the runs of a lost worker**, only a worker's claim does. Such a run stays `running` and its row stays open. This was so before for the run; I did not change it.
2. A redirect is followed inside one request, so it is one row, although two servers are asked.
3. A job that was asked before this version has no older rows, so its next request is `FIRST`.
