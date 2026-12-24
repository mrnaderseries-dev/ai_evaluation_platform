# R10 Phase 2c Slice 6: release wiring of the statistical gate

Date: 2026-12-22. Plan: `docs/reports/R10_phase2c_plan.md` §1b, §6 and §0c (decisions 3, 6, 8, 11, 12, 13). Interpreter: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe`. No Git, no installs.

**Result: TESTED AND PASSED.** The full suite has no failures.

## What was built

New module `src/ai_eval_platform/release/statistical_gate.py` (LF):

### `assemble_statistical_gate_report(session, *, execution_id, plan, rules, policy_content_hash, evaluation_run_ids, release_critical_metrics)`

It is pure reads plus `statistics/paired_gate.py`.

- **Pairing.** Cases are paired by `(dataset_version_id, case_id)`. The case universe is every case of every selected dataset version.
- **Per-side status.** Each side's row for the metric is classified with the release service's own helpers (`measurement_status`, `_measurement_is_out_of_range`, `_measurement_is_usable`, `_metric_value`) as one of:
  - a usable value;
  - `missing`, `not_success`, `out_of_range`, `unusable` or `duplicate_result`.
- **Unpaired accounting by reason.** Each case counts once, under `candidate_<x>`, otherwise `baseline_<y>`.
- **Unpairable design.** More than one run per version and dataset raises `statistical_gate.design`.
- **UNMEASURABLE reasons** fed into `classify_gate`, so Holm runs over the planned family with p = 1 for these metrics:

  | Reason | Meaning |
  |---|---|
  | `no_baseline` | decision 12 |
  | `metric_not_declared` | |
  | `no_evaluator` | no rows on either side; the metric is also listed in `metrics_without_evaluator` |
  | `out_of_range_measurement` | |
  | `design_unpairable` | |
  | `evaluator_identity_unknown` / `evaluator_identity_mismatch` | candidate and baseline must each use exactly one, identical, evaluator manifest hash |
  | `judge_not_validated` | the manifest's `engine_kind` is `llm_judge` (decision 6) |
  | `evaluator_undeclared` | engine kind `undeclared` or unknown |
  | `unpaired_fraction_above_maximum` | decision 8: with the default 0.0, a single unpaired case makes the metric UNMEASURABLE |
  | `scale_violation` | binary values other than 0/1 |

- **Estimates.**
  - Binary: Newcombe method 10, its inversion, McNemar mid-p and Tango (D1).
  - Bounded continuous: the studentized sign-flip test on candidate − baseline, with `difference_range` = upper − lower, and the gate's `permutation_resamples`, `seed` and `exact_enumeration_max_pairs`.

### `StatisticalGateReport`

Frozen pydantic model, `report_schema_version` `statistical-gate-report/1`. It holds:
- execution, policy version and policy hash, candidate and baseline, run ids;
- the full gate configuration and the Holm family;
- per-metric `GateMetricReport`: paired cases, unpaired by reason and fraction, manifest hashes per side, engine kinds, and the full `GateMetricResult` (estimate, interval, b/c, raw and adjusted p-values, method, seed and resamples);
- the engine-facing `StatisticalGateEvidence`;
- `descriptive` pass rates (decision 13).

`content_hash` is the sha256 of its canonical JSON.

### Persistence, verification and details

- `persist_statistical_gate_report` writes through the insert-only repository from slice 5.
- `verify_statistical_gate_evidence` checks, in order:
  1. the snapshot context carries the report and its hash;
  2. the report parses;
  3. its hash matches the context hash;
  4. execution, policy version, policy hash, gate configuration, candidate and baseline match;
  5. the persisted row exists, its stored report re-hashes to its `content_hash`, and its hash and canonical report equal the bundle's.

  Failure codes: `statistical_gate.evidence_present`, `.evidence_valid`, `.evidence_verified` and `.persisted`.
- `statistical_gate_decision_details` provides the decision-details block: evidence hash, method version, alpha, Holm family, per-metric evidence and descriptive pass rates.

### `release/service.py` (LF)

- **`snapshot_evidence`**
  - After the reliability evidence, `_statistical_gate_report` loads the pinned rules from the matrix, as `decide()` does. If the rules configure a gate, it assembles the report; any exception becomes `SnapshotValidationError`, so there is no bundle and no decision.
  - The report and its hash go into the snapshot context, so the bundle content hash covers them.
  - The report is persisted **in the same transaction as the bundle**, before it. A failed bundle write rolls back the gate row, and a different-content retry raises `SnapshotValidationError`.
- **`decide()`**
  - After `verify_reliability_evidence`, a gated pinned ruleset requires `verify_statistical_gate_evidence`; a failure raises `CompletionBarrierError` with the code.
  - An ungated pinned ruleset whose bundle contains gate evidence is refused (`statistical_gate.unexpected_evidence`); ungated flows never produce such bundles.
  - The verified evidence goes to `PolicySubject.statistical_gate`. Decision details gain `statistical_gate` only when gated.

## Choices made without the owner (fail-closed)

1. **Pinned-rules failure in the snapshot.** If loading the pinned rules fails inside `snapshot_evidence`, no gate report is computed, and `decide()` then raises the same `PinnedPolicyError` it raised before this slice. Ungated behaviour is unchanged, and a gated release still cannot be decided.
2. **Identity requirement.** Evaluator identity requires exactly one manifest hash per side and equality across sides. A missing hash on a row is `evaluator_identity_unknown`.
3. **Undeclared evaluators.** An undeclared or unknown evaluator engine is UNMEASURABLE (`evaluator_undeclared`). This also applies to the fixture's deterministic groundedness stand-in, which has no manifest.
4. **No evaluator.** "No evaluator in the plan produces it" is operationalised as "a release-critical gating metric with no result row on either side".
5. **No duplicate counting.** A case missing or failing on both sides is counted once, under its candidate reason.
6. **Persist before the bundle.** The gate row is written before the bundle in one transaction, rather than after the bundle, so a bundle can never reference unpersisted gate evidence.

## Tests

`tests/release/test_statistical_gate_release.py` has 18 tests, using a 100-case dataset fixture (a 10-case one for the small-sample case). All run through `ReleaseEvaluationService.run` (the production path the worker reaches via `ApiTriggerService`) or call `decide()` on its bundle.

| Requirement | Test(s) |
|---|---|
| ALLOWED end to end | `test_an_unchanged_candidate_is_allowed_end_to_end`: 100/100 pairs, b = c = 0, NON_INFERIOR, version 3.0.0, one persisted row. |
| BLOCKED end to end | `test_a_meaningful_regression_is_blocked_end_to_end`: b = 30, `metric_meaningful_regression`. |
| INCONCLUSIVE end to end | `test_an_underpowered_comparison_is_inconclusive_end_to_end` (b = 3, review disabled, `metric_noninferiority_not_shown`); `test_too_few_pairs_is_inconclusive_and_unmeasurable` (10 pairs < 15, `effective_pairs_below_minimum`); `test_a_gated_metric_with_an_undeclared_evaluator_is_unmeasurable_end_to_end`. |
| Tampered report refused | `test_a_tampered_persisted_report_is_refused`, `test_a_rehashed_tampered_report_is_refused` (hash recomputed after tampering; still refused because it differs from the bundle), `test_a_missing_persisted_report_is_refused`. All give `CompletionBarrierError` with `statistical_gate.persisted`. |
| Retry gives the same hash | `test_a_retry_gives_the_same_decision_bundle_and_hash` (same decision, bundle and gate hash; one row); `test_recomputing_the_report_gives_the_same_hash` (fresh assembly gives the identical content hash). |
| Ungated release unchanged | `test_an_ungated_release_is_unchanged`: 2.0.0, ALLOWED, no gate keys in the bundle or details, no rows. The 2.0.0 golden replay (slice 4) and the full suite also pass. |
| Computation failure gives no decision | `test_a_gate_computation_failure_produces_no_decision`: no decision row, no gate row. |
| Other plan §8 items | unpaired accounting by reason (`{"candidate_missing": 2}` gives `unpaired_fraction_above_maximum`); evaluator identity mismatch; `llm_judge` gives `judge_not_validated`; a gating metric the plan does not declare gives BLOCKED `statistical_gate_configuration_invalid`; REVIEW outranks an underpowered gate when candidate cases fail. |

During the failing-first run, two problems in my new tests were fixed:
- the plan's `policy_version` had to be set to the gated version, following the existing pattern in `tests/release/test_metric_thresholds.py`;
- the judge test was split once the fixture's groundedness evaluator turned out to be undeclared. `judge_not_validated` is now tested at report level, with a declared `llm_judge` manifest on both sides.

Before wiring, gated runs were INCONCLUSIVE (`no_gate_evidence`), never ALLOWED, which confirms the fail-closed engine default from slice 4.

## Verification

| Check | Label | Evidence |
|---|---|---|
| Failing first | TESTED AND FAILED (intended) | 12 failed, 5 passed before the service wiring (`p2c_s6_failing.log`). The 5 passes were the ungated test and assertions satisfied by the fail-closed default. |
| New release tests | TESTED AND PASSED | 18 tests; see the focused run below. |
| `tests/release tests/api/test_release_routes.py tests/policy/test_decision_semantics_2_golden.py` | TESTED AND PASSED | `335 passed in 320.80s` (`p2c_s6_focused.log`) |
| ruff F401/F821 on `release/service.py`, `release/statistical_gate.py` and the test file | TESTED AND PASSED | `All checks passed!` |
| Full suite | TESTED AND PASSED | `2905 passed, 99 skipped in 668.50s` (`p2c_s6_full.log`). The pre-existing benchmark `test_http_middleware_overhead_is_reported_and_bounded` passed in this run; it is timing-dependent and unchanged. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | `RESULT: OK` (`p2c_s6_import_check.log`) |
| Worker → `ApiTriggerService` → service with a gated `AI_EVAL_POLICY_STATISTICAL_GATE` | INSPECTED ONLY | The worker reaches `ReleaseEvaluationService` (`orchestration/api_trigger.py`), which these tests exercise. No worker-process test sets the variable. |
| PostgreSQL | NOT TESTED | No `DATABASE_URL` (99 skips) |

## Snapshot

`/mnt/c/Users/user/R10_2c_snapshots/slice6/src/ai_eval_platform/release/service.py`. New files:
- `release/statistical_gate.py`;
- the test file;
- this report.
