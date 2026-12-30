# Error handler, slice H1c: step limit and performance

Date: 2026-12-29. No Git command, no real model call, no key read. No migration was needed and nothing is BLOCKED.

## 1. Results

- **A: a `STEP_LIMIT` failure is asked once.** The job ends as `failed` after attempt 1 of 3, the run stays failed and its steps are kept. In the test the next answer would have been right and was never requested.
- **B: `check_steps(events, max_steps)`** returns steps, limit and `WITHIN`, `OVER`, `NO_LIMIT` or `UNKNOWN`. It is pure and stores nothing. No `model_output` is always `UNKNOWN`, also without a limit.
- **C: the comparison shows performance beside the decision**, in the printed result and under `performance` in `result.json`, where unknown is `null`.
- **Correction 1: an unfinished run enters no pair.** The case is left out as `unfinished_in_old`, `unfinished_in_new` or `unfinished_in_both`. Its steps still count for `OVER`.
- **Correction 2: the platform adds the tokens itself**, input + output for each `model_output`. The reported total is used only when one of them is missing.

Real output, from the Docker test with a leaking candidate and a fake provider:

```
DECISION: BLOCKED (rule pass_rate_regression)
PERFORMANCE: old is the baseline, new is the candidate
  These numbers do not change the decision, and one run per case does not show whether a difference is real.
  measure           median old   median new  median ratio  pairs
  model_calls                2            2             1      5
  input_tokens              80           80             1      5
  total_tokens             104          104             1      5
  total_seconds          0.753        0.619         0.865      5
  (the other 5 measures are printed the same way)
  steps, one for each model_output event:
    baseline 3.0.0: limit 8, 0 of 5 runs OVER
    candidate 1.0.0: limit 8, 0 of 5 runs OVER
```

## 2. Please check

1. **The median ratio is the median of the ratios per case**, not new median divided by old median. Above it is 0.865, not 0.822.
2. **Unfinished means** a `run_failed` event or no end time. The output says how many runs did not finish.
3. **`WITHIN` counts only stored events.** If an agent leaves out a `model_output`, the count is too low.
4. **The shop agent can make 9 model calls with a limit of 8** (one last call for the answer), so a run that hits its limit can show as `OVER`. INSPECTED ONLY.
5. A manual `reconcile` can still ask again, as in H1b. INSPECTED ONLY.

## 3. Changed files

| File | Why |
|---|---|
| `src/ai_eval_platform/evaluation/agent_stop.py` | New `never_repeated`: a claimed code or `STEP_LIMIT` |
| `src/ai_eval_platform/worker/evaluation_worker.py` | Uses it before a repeat; module description updated |
| `src/ai_eval_platform/evaluation/run_performance.py` | The two corrections |
| `src/ai_eval_platform/evaluation/step_limit.py`, new | Part B; takes the step count from `measure_run` |
| `tools/full_run/compare.py` | Part C; uses `measure_run`, `compare_versions` and the stored profile |
| `tests/evaluation/test_step_limit.py`, new | Tests for part B and for what is never repeated |
| `tests/worker/test_claimed_stop_codes.py` | `test_step_limit_is_still_repeated` pinned the old repeat. It now expects one question and is named `test_a_step_limit_is_asked_once_even_when_the_next_answer_would_be_right` |
| `tests/evaluation/test_run_performance.py` | New tests for the two corrections; no existing test changed |
| `tests/tools/test_compare_shop_versions.py` | 7 new tests for part C. The one that expected stopped runs in the numbers now expects them left out |
| `tests/tools/test_compare_shop_versions_full.py` | More checks in the first test |

## 4. Checks

After the corrections:

| Check | Result | Label |
|---|---|---|
| Tests of the corrections before the code | 7 of 41 and 7 of 67 failed; 5 of the last 7 only because the test rows no longer carry `stop` | Failed first, as required |
| `test_run_performance.py` with `test_step_limit.py`; `test_compare_shop_versions.py` | 41 passed; 67 passed | TESTED AND PASSED |
| Docker test: leaking candidate, provider error at request 17 | 2 passed; the second shows `unfinished_in_new` | TESTED AND PASSED |
| The other 5 Docker tests and the other folders | Not run again | NOT TESTED |

Before the corrections, not run again except where the table above says so, all TESTED AND PASSED: `tests/evaluation` 1408 passed, 4 xfailed; `tests/worker` 49 passed; comparison and `test_full_run.py` 86; release hashes, step limit and imports 13; all 7 Docker tests; packaging check. The first tests failed before the code, as required.

NOT TESTED: `OVER`, different limits and the 95th percentile in a Docker run (unit tests only); 5 PostgreSQL tests in `tests/worker`; the `full_run` scenarios.
