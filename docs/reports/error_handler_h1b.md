# Error handler, slice H1b: the agent says why it could not finish

Date: 2026-12-29. No Git command, no real model call, no key read, no container touched. No migration was needed and no point is BLOCKED.

## 1. Results

- **The agent can send `claimed_stop_code`**: `CONTEXT_LIMIT`, `INVALID_STEPS`, `MODEL_UNAVAILABLE` or `TOOL_UNAVAILABLE`. The run fails with `AGENT_ERROR` and the code, and its steps are kept.
- **The worker asks once.** In the test the second answer would have been right, and it was never requested. `STEP_LIMIT` is still asked 3 times, as you decided.
- **An unknown code is `INVALID_OUTPUT` with one `EVENT_REFUSED` gap per run.** It is still repeated like any invalid output, so one job can leave 3 gaps. A value that does not match the pattern is stored as `UNKNOWN_CLAIMED_STOP_CODE`.
- **`agent_stop(events)` works out `EMPTY_ANSWER` and the support** when a run is read. Nothing is stored, and no score or decision uses it.
- **Old runs:** recorded rows, scores, hashes and decisions are identical in the tests.

## 2. Please check

1. **I changed one existing test.** `test_the_29_earlier_payloads_are_those_recorded_before_this_phase` pins a hash of the event schemas, and the new field changes `run_failed`. My design missed this. The test now checks the exact new field, removes only that, and still requires the old hash.
2. **Nothing shows the result of `agent_stop` yet.** No API route or command displays a single run.
3. **Two ways to ask again remain.** A manual `reconcile` repeats every failed job, also these. If the worker process dies after the run is closed but before the job is marked failed, the job is taken over and asked again. INSPECTED ONLY.
4. **The support check is a little stricter than the contract text**, as in the design table: a call must come before the failure, and any later model answer removes the support, also from another model.
5. An agent that refuses with an empty text is not `EMPTY_ANSWER`, because a refusal is a result.

## 3. Changed files

| File | Why |
|---|---|
| `docs/contracts/agent_event_contract_v1.md` | New section 4.3 |
| `src/ai_eval_platform/schemas/events/lifecycle_events.py` | The four codes and the optional field, allowed only with `AGENT_ERROR` |
| `src/ai_eval_platform/evaluation/agent_stop.py`, new | Reads the code from an error; works out the empty answer and the support |
| `src/ai_eval_platform/evaluation/engines/http_invoker.py` | Hands the sent value to the executor |
| `src/ai_eval_platform/evaluation/plan_executor.py` | Accepts or refuses the value, records the gap, keeps the steps |
| `src/ai_eval_platform/evaluation/run_lifecycle.py` | Writes the code into `run_failed` |
| `src/ai_eval_platform/worker/evaluation_worker.py` | Does not repeat a job that failed with a claimed code |
| `tests/evaluation/test_agent_stop.py`, new | 56 tests, most through a real local HTTP server |
| `tests/worker/test_claimed_stop_codes.py`, new | 7 tests with the real worker and a real local HTTP server |
| `tests/contract/test_plan_and_memory_events.py` | See section 2, point 1 |

## 4. Checks

| Check | Result | Label |
|---|---|---|
| New tests before the code | Evaluation: import error. Worker: 5 failed; 2 passed because they pin old behaviour | Failed first, as required |
| `tests/evaluation` | 1379 passed, 4 xfailed | TESTED AND PASSED |
| `tests/worker` | 49 passed | TESTED AND PASSED |
| `tests/contract`, `tests/conformance` | First run: 1 failed (section 2, point 1). After the test change: 454 passed | TESTED AND PASSED |
| `tests/ingestion`; `tests/monitoring/behavior` with the import test | 410 passed; 258 passed | TESTED AND PASSED |
| Release: recorded decisions and hashes; step limit and limits | 6 passed; 5 passed | TESTED AND PASSED |
| Packaging import check | OK | TESTED AND PASSED |
| 5 PostgreSQL tests in `tests/worker` | Skipped, no `DATABASE_URL` | NOT TESTED |
| Other test folders, the rest of `tests/release`, `full_run` | Not run | NOT TESTED |
