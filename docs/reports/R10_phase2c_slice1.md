# R10 Phase 2c Slice 1: declared metric scale

Date: 2026-12-22. Plan: `docs/reports/R10_phase2c_plan.md` §2.1 and §0c. Interpreter for every command: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe`. No Git, no installs.

## Baseline before slice 1

| Run | Result | Label |
|---|---|---|
| Full suite, first attempt | `2 failed, 2531 passed, 99 skipped in 1456.95s`. Both failures are timing benchmarks in `tests/observability/test_benchmarks.py`: `test_http_middleware_overhead_is_reported_and_bounded` (1038265 ns against < 1000000) and `test_worker_metrics_overhead_is_reported` (0.0605 s against < 0.05). Statistics prototypes were running in the scratchpad at the same time, which loaded the CPU. | TESTED AND FAILED (environmental) |
| Full suite, rerun with nothing else running | `1 failed, 2532 passed, 99 skipped in 1430.13s`. Only `test_http_middleware_overhead_is_reported_and_bounded` failed (1222568 ns against < 1000000). | TESTED AND FAILED (environmental) |
| `tests/observability/test_benchmarks.py` on its own | `1 failed, 3 passed`: middleware 1017584 ns against < 1000000. | TESTED AND FAILED (environmental) |

No project code had been changed at that point. The expected baseline was 2533 passed. The difference is this one timing benchmark, which today misses its bound by 2–22% on this machine, which now runs the suite in about 24 minutes against about 7 minutes in the previous session. The benchmark marker is documented in `pyproject.toml` as "thresholds are generous and not a CI gate". The bound was not changed.

**Choice made without the owner:** this pre-existing, code-independent failure does not block the slices. A slice counts as green when the only failure in a full run is this benchmark. Every full run in this phase reports it explicitly.

Logs: `/tmp/claude-1000/s/210005207869/scratchpad/p2c_baseline_full.log`, `/tmp/claude-1000/s/210005207869/scratchpad/p2c_baseline_full2.log`, `/tmp/claude-1000/s/210005207869/scratchpad/p2c_bench_isolated.log`.

## Change

`evaluation/metric_semantics.py`:
- `Scale = Literal["binary", "bounded_continuous", "unbounded"]` and `METRIC_SCALES`.
- `MetricSemantics.scale` is a required field with no default, so a scale is always declared and never inferred. `__post_init__` refuses unknown values.
- Registry: `exact_match` and `tool_usage` are binary; `groundedness`, `semantic_similarity`, `retrieval` and `citation` are bounded_continuous; `latency` is unbounded.

No behaviour change: nothing reads `scale` yet. The file keeps its CRLF line endings.

## Tests

New file `tests/policy/test_metric_scale.py` (12 tests):
- every metric declares the expected scale;
- the vocabulary is closed;
- the field has no default;
- the scale is consistent with bounds and `is_score`;
- binary metrics are declared on [0, 1];
- an unknown scale is refused.

## Verification

| Check | Label | Evidence |
|---|---|---|
| Failing first | TESTED AND FAILED (intended) | Collection error: `METRIC_SCALES` could not be imported (`p2c_s1_failing.log`). |
| Focused: `tests/policy/test_metric_scale.py tests/policy/test_metric_semantics.py tests/test_semantics_enforcement.py tests/policy/test_slice2_out_of_range.py` | TESTED AND PASSED | `79 passed in 6.59s` |
| `ruff check --isolated --select F401,F821` on the changed files | TESTED AND PASSED | `All checks passed!` |
| Full suite | NOT TESTED in this slice | Scheduled after slice 2, per the owner's instructions. |

## Snapshot

`/mnt/c/Users/user/R10_2c_snapshots/slice1/` holds `src/ai_eval_platform/evaluation/metric_semantics.py`. New file: `tests/policy/test_metric_scale.py`.
