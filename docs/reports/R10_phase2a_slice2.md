# R10 Phase 2a Slice 2: out-of-range measurements and regression trust

Date: 2026-12-21. Plan: `docs/reports/R10_phase2a_plan.md` §0b (owner decisions and approved plan), §6. Interpreter for every command: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe`. Nothing was installed. No Git command was run.

## Owner decisions applied

- Decision semantics version stays `2.0.0`. There is no version bump and no deployer change. `docs/policy/semantics_changelog.md` states: "2.0.0 covers slice 1 and slice 2; any 2.0.0 decision recorded during development before slice 2 cannot be distinguished."
- `semantic_similarity` declares bounds `[-1, 1]` (raw cosine). The evaluator's computation is unchanged.

## What changed

| Plan item | Change | Files |
|---|---|---|
| 1 | `semantic_similarity` bounds are now -1.0/1.0. `MetricSemantics` gains `has_declared_bounds`, `bounds_text` and `contains(value)`. New `value_outside_declared_bounds(metric_name, value)` returns True only for a finite value outside both declared bounds; it returns False for unknown metrics, metrics without both bounds such as latency, and non-finite or non-numeric values. New `threshold_bounds_rejection(metric_name, threshold)` is used by threshold validation. `[0, 1]` wording is replaced by declared-bounds wording, except one historical sentence in the module docstring that describes pre-registry behaviour. | `evaluation/metric_semantics.py` |
| 2 | `PolicyRules._sanity` and `parse_metric_thresholds` validate each threshold against the metric's declared bounds. In `parse_metric_thresholds` the bounds check now runs after the duplicate and semantics checks, so a non-score or unregistered metric still gets its semantic rejection message. No `PolicyRules` field was added, and the pinned rules hashes in `tests/policy/test_rule_catalog.py` pass unchanged. | `policy/engine.py` |
| 3 | `MetricMeasurement.out_of_range_rows: int = 0` (ge=0) and `failure_kind_counts: dict[str, int]`. Keys must be `MeasurementFailureKind` values, `missing` or `unknown`; counts must be positive integers; keys are stored and serialized sorted. New invariant: `successful_row_count + out_of_range_rows <= total_rows`. New property `out_of_range` is true when `out_of_range_rows > 0` or a mean lies outside the declared bounds. Existing constructors are unchanged. | `policy/engine.py` |
| 4 | `_measurement_is_usable` rejects out-of-range success rows through the shared helper, which also excludes them from case coverage and dataset coverage. `_metric_measurements_for_version` counts every row in `total_rows`. Out-of-range success rows go to `out_of_range_rows` and are excluded from `successful_rows`, `measured_rows` and `mean_score`. Non-success rows are counted in `failure_kind_counts` from `metrics["failure_kind"]` (`missing` if absent, `unknown` if not a recognised kind). The `metric_thresholds` observation keys are unchanged (asserted by a test). | `release/service.py` |
| 5 | New rule `measurement_out_of_range`: category `measurement_trust`, outcome inconclusive, priority 95, in the 2.0.0 catalog only (absent from 1.0.0). It matches when any bounded candidate or baseline measurement has `out_of_range_rows > 0` or a mean outside bounds, or when a regression is untrusted, with or without thresholds. Missing requirement: `measurement.in_range:<metric>`. Observed and expected values in the trace are numeric only. | `policy/rule_catalog.py`, `policy/engine.py` |
| 6 | A thresholded metric with out-of-range candidate evidence is not compared against its threshold. If no other metric falls below its threshold, `metric_below_threshold` is `not_evaluated` with `precondition_unmet:out_of_range_measurement`. A trusted metric below its threshold still blocks. `metric_threshold_not_measured` is not suppressed: when it applies it stays matched next to `measurement_out_of_range`, and priority makes the latter primary. | `policy/engine.py` |
| 7 | A regression is untrusted when its metric has out-of-range candidate or baseline evidence, or when either median is outside bounds. `statistical_metric_regression` blocks on trusted regressions only and names only trusted metrics. If every regression is untrusted it is `not_evaluated` with `precondition_unmet:out_of_range_measurement`. Untrusted metrics are listed in the `measurement_out_of_range` finding's `untrusted_regressions`. | `policy/engine.py` |
| 8 | Manifest inspection: the `semantic_similarity` manifest has `implementation_version="semantic_similarity/1"`, `output_schema_version="cosine_similarity/1"` and no scale or bounds field, and `EvaluatorManifest` has none either. `cosine_similarity` in `evaluation/engines/embedding_similarity.py` already clamps to `[-1, 1]`. Nothing in the manifest encodes `[0, 1]`, so `output_schema_version` was not bumped, the manifest hash is unchanged, and existing runs stay reusable. | none (INSPECTED ONLY) |
| 9 | `docs/policy/rules.md`: new `measurement_out_of_range` entry ("Introduced in: 2.0.0"), which also documents `semantic_similarity` `[-1, 1]`. Updated limitations for `metric_below_threshold`, `metric_threshold_not_measured` and `statistical_metric_regression`. `docs/policy/semantics_changelog.md`: three rows, a slice 2 paragraph, and the owner sentence. | docs |
| 10 | `tests/api/test_release_routes.py`: `reported["status"] in {"allowed", "blocked"}` becomes `== "allowed"`. | tests |

## Deviation from the requested file names

The release-side tests are in `tests/release/test_slice2_out_of_range_release.py`, not `tests/release/test_slice2_out_of_range.py`. The test directories have no `__init__.py`, and pytest refused to collect two modules with the basename `test_slice2_out_of_range` ("import file mismatch"). No other test basenames are duplicated in the repository. Adding `__init__.py` would change how every module in those directories is imported, so I renamed the one new file instead. The policy-side file has the requested name, `tests/policy/test_slice2_out_of_range.py`.

## Tests added

`tests/policy/test_slice2_out_of_range.py` (41 tests) covers:
- the bounds helper (including NaN and ±inf), `contains`, `bounds_text`, and which metrics are bounded;
- signed thresholds through both the `PolicyRules` and environment-parsing paths (`semantic_similarity=-0.5` accepted; `groundedness=-0.1`/`1.5` and `semantic_similarity=±1.5` rejected);
- `MetricMeasurement` defaults, invariants, failure-kind key and count validation, and sorted serialization;
- catalog entry and absence from 1.0.0;
- direct-caller INCONCLUSIVE `measurement_out_of_range` from rows, from a mean, and from the baseline, plus no firing for latency or in-range negative similarity;
- the numeric-only trace;
- below-threshold `not_evaluated`, a trusted below-threshold metric still blocking, and `metric_threshold_not_measured` staying matched alongside;
- unchanged threshold observation keys;
- precedence: BLOCKED (`execution_not_completed`) and REVIEW (`candidate_case_failures`) win over out-of-range;
- regression trust: trusted, untrusted by evidence, untrusted by median, and mixed;
- a negative in-range `semantic_similarity` gated normally.

`tests/release/test_slice2_out_of_range_release.py` (9 tests) runs the production path: `ReleaseEvaluationService`, `EvaluationPlanExecutor`, SQLite, and a scripted groundedness evaluator. It covers:
- row accounting: 10 total, 1 out of range, 6 successful/measured, mean 0.8, `failure_kind_counts` `{missing: 1, timeout: 1, unknown: 1}` sorted;
- the production decision: INCONCLUSIVE `measurement_out_of_range`, semantics 2.0.0, category `measurement_trust`;
- an out-of-range row not covering its case (case coverage and dataset coverage both 9 of 10);
- a clean run recording `out_of_range_rows == 0`;
- `_measurement_is_usable` with declared bounds;
- latency staying usable.

## Verification

| Check | Label | Evidence |
|---|---|---|
| Baseline full suite, before any slice 2 source edit | TESTED AND PASSED | `2483 passed, 99 skipped in 511.60s`, EXIT=0 (`/tmp/claude-1000/s/210005207869/scratchpad/s2_baseline_full.log`). Caveat: this run was still going while the first source edits were made. Its test modules had already been collected and imported, but a test that starts a fresh interpreter could have loaded edited code. The counts match the expected baseline exactly. |
| New tests fail before implementation | TESTED AND FAILED (intended) | Policy file: collection `ImportError: cannot import name 'value_outside_declared_bounds'`. Release file: `5 failed, 4 passed`. The failures were the `KeyError: 'out_of_range_rows'` cases, coverage `'not_matched' == 'matched'`, and usability for `semantic_similarity=-1.5` and `groundedness=1.5`. The 4 tests that passed pin behaviour that was already correct (NaN, in-range values, negative in-range similarity, latency). Log: `/tmp/claude-1000/s/210005207869/scratchpad/s2_failing_first.log`. |
| New tests after implementation | TESTED AND PASSED | `50 passed in 4.96s` |
| `tests/api/test_release_routes.py` after item 10 | TESTED AND PASSED | `21 passed in 13.44s` |
| Focused suites `tests/policy tests/release tests/test_semantics_enforcement.py tests/evaluation` | TESTED AND PASSED after the docs change; earlier run TESTED AND FAILED | Before the docs were written: `1 failed, 713 passed`. The only failure was `test_docs_cover_every_rule_id`, because the new rule had no `rules.md` entry yet. That was fixed by item 9 and is covered by the final full run below. |
| Full suite after the final code and docs change | TESTED AND PASSED | `2533 passed, 99 skipped in 415.54s`, EXIT=0 (`/tmp/claude-1000/s/210005207869/scratchpad/s2_final_full.log`). 2533 = 2483 + 50 new. |
| Skips | NOT TESTED | All 99 skips are for missing `DATABASE_URL` / `KAFKA_BOOTSTRAP_SERVERS`. PostgreSQL and Kafka behaviour was not validated. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | `RESULT: OK`, EXIT=0 (`/tmp/claude-1000/s/210005207869/scratchpad/s2_import_check.log`) |
| `ruff check --isolated --select F401,F821 --no-cache` on the 4 changed source files and 3 changed test files | TESTED AND PASSED | `All checks passed!` |
| Manifest output schema (item 8) | INSPECTED ONLY | No `[0, 1]` encoding; no bump. |
| Pinned rules hashes unchanged | TESTED AND PASSED | `tests/policy/test_rule_catalog.py` in the full run. |

## Changed files

- `src/ai_eval_platform/evaluation/metric_semantics.py`
- `src/ai_eval_platform/policy/engine.py`
- `src/ai_eval_platform/policy/rule_catalog.py`
- `src/ai_eval_platform/release/service.py`
- `tests/policy/test_slice2_out_of_range.py` (new)
- `tests/release/test_slice2_out_of_range_release.py` (new)
- `tests/api/test_release_routes.py`
- `docs/policy/rules.md`
- `docs/policy/semantics_changelog.md`
- `docs/reports/R10_phase2a_plan.md` (§0b appended)
- `docs/reports/R10_phase2a_slice2.md` (this report)

## Notes

- `policy/engine.py` was briefly rewritten with CRLF line endings by a Windows `write_text` call during implementation. LF was restored immediately and the final line-ending check shows 0 CRLF lines. The full run happened after that.
- Decision details gain `out_of_range_rows` and `failure_kind_counts` inside each `metric_measurements[]` entry. These are additive fields; no existing key changed.
