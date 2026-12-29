# Run Performance Measurement

## Results

| Check | Result | Label |
|---|---|---|
| Tests written first: `pytest tests/evaluation/test_run_performance.py -q --tb=short -rs` before the module existed | `1 error in 0.52s`; `ModuleNotFoundError: No module named 'ai_eval_platform.evaluation.run_performance'` during collection | TESTED AND FAILED |
| Defect tests written first: lifecycle-only run and `unknown_in_new` exclusion before the fix | `2 failed, 10 passed in 0.54s`; returned `model_calls=0`, `0.0` tokens and times instead of unknown | TESTED AND FAILED |
| Final test run, one process, only this test file, with `PYTHONPATH=C:\Users\user\aep-shop\src;C:\Users\user\aep-shop` | `12 passed in 0.25s` | TESTED AND PASSED |
| Module has no database read, no runtime caller, and no existing file was changed | Inspected on disk | INSPECTED ONLY |
| Integration with stored database events or any runtime caller | Out of scope by contract; none added | NOT TESTED |
| Blocked items | None | BLOCKED (none) |

## Corrections of 2026-12-29 (slice H1c)

- **Unfinished runs enter no pair.** `RunPerformance.completed` is false when the run has a `run_failed` event or no end time. `compare_versions` then leaves the case out of every measure as `unfinished_in_old`, `unfinished_in_new` or `unfinished_in_both`. A missing run is named first; unfinished is named before unknown.
- **The platform adds the tokens.** For each `model_output`, total = input + output when both are known, also when the agent reports another total. Otherwise the reported total is used. If neither is possible, the total of the run is unknown.
- `model_outputs_without_tokens` no longer counts an event that lacks only the reported total.

| Check | Result | Label |
|---|---|---|
| New tests before the code | 7 failed, 34 passed (with `test_step_limit.py`) | Failed first, as required |
| `test_run_performance.py` and `test_step_limit.py` | 41 passed | TESTED AND PASSED |
| `tests/tools/test_compare_shop_versions.py` | 67 passed | TESTED AND PASSED |

`tools/full_run/compare.py` now calls this module, so the lines about "no runtime caller" and "integration" above describe the first version only.

## What Was Built

- `src/ai_eval_platform/evaluation/run_performance.py`
  - `measure_run(events, *, started_at, ended_at)` returns one run's `model_calls`, `tool_calls`, token sums, `total_seconds`, `model_seconds`, `tool_seconds` and `other_seconds`, plus `model_outputs_without_tokens`.
  - Missing or invalid values are `None`, never `0`. An empty event list gives unknown calls, tokens and event-derived times. Without any `model_output`, `model_calls`, all token sums, `model_seconds` and `other_seconds` are unknown. Without any `tool_completed`, `tool_calls` and `tool_seconds` are `0` only when at least one `model_output` exists; otherwise they are unknown. `total_seconds` stays known. `other_seconds` is set only when total minus model minus tools is not negative.
  - `compare_versions(old, new, measures=MEASURES)` returns paired counts, excluded cases with reasons, medians per version, median of paired ratios `new/old`, 95th percentiles per version, and cases whose old value is `0`.
  - Fewer than 20 pairs makes both 95th percentiles unknown. Paired ratios with old value `0` are reported in `zero_old_cases`. No verdict field or wording is returned.
- `tests/evaluation/test_run_performance.py`
  - Hand-computed expectations for overlapping calls, missing tokens, missing latency, no events, lifecycle-only runs, one-version-only cases, unknown values, `unknown_in_new` exclusion, old value `0`, 19 pairs and 20 pairs.
- `docs/reports/run_performance.md`
  - This report.

## Contract Points That Were Not Clear

- Units were not stated: the module reports seconds and converts `latency_ms` by dividing by 1000.
- "If one model_output has no tokens" does not say whether the count is per event or per token field. The module marks each token sum unknown independently and counts an event missing any of `input_tokens`, `output_tokens` or `total_tokens`. The corrections above change this for the total.
- The original task did not state whether a non-empty run with no model outputs had `0` or unknown values; the follow-up clarified that they are unknown.
- With no events but valid start and end times, the module keeps `total_seconds` known and makes event-derived measures unknown.
- The plan says "platform" time while the task says "other time"; the module uses `other_seconds` for the remainder.
- The 95th percentile method is not named; the module uses linear interpolation, matching the existing descriptive statistics module.
- Exclusion reason codes and the exact result attribute names were not specified by the contract.
