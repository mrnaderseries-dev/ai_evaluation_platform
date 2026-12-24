# R10 Phase 2c Slice 4: 3.0.0 catalog, engine version selection, consumers, docs

Date: 2026-12-22. Plan: `docs/reports/R10_phase2c_plan.md` §3, §4 and §0c (decisions 2, 6, 7, 9, 10, 11, 12, 13). Interpreter: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe`. No Git, no installs.

**Result: TESTED AND PASSED.** The only full-suite failure is the known pre-existing benchmark.

## 2.0.0 golden output (captured before any engine edit)

1. **Capture.** The runner `/mnt/c/Users/user/R10_2c_snapshots/slice4/golden/capture.py` wrapped `policy.engine.evaluate_release_policy` and ran `tests/policy`, `tests/release` and `tests/test_semantics_enforcement.py` on the unedited engine (`344 passed`). It recorded every distinct call: subject, rules, pass rates, rule order, the full `PolicyEvaluation` dump and `serialize_findings`. That gave 115 distinct calls; all subjects and rules round-trip through JSON.
2. **Clean replay.** The inputs were replayed in a clean process, still on the unedited engine. 114 of 115 matched the capture. Record 108 differed because `tests/test_semantics_enforcement.py` had deleted `groundedness` from `METRIC_SEMANTICS` with monkeypatch while it was captured, so its output depended on process-global state. The golden output is therefore defined as the clean-process replay on the unedited engine. Raw and clean files are kept in the snapshot folder.
3. **Fixture and test.** The fixture is `tests/policy/golden/decision_semantics_2_0_0.json` (sha256 `1ea9b2e0804d27d6e393059d26a15e1ee3cb1e2b7979c2c83b53d23750c74a23`). `tests/policy/test_decision_semantics_2_golden.py` replays each record and requires the identical evaluation dump, identical serialised findings and version 2.0.0.
   - Before the engine edit: `116 passed`.
   - After it: passing in every later run, including the full suite.

## What was built

`policy/rule_catalog.py` (LF):
- **Category and rules:** new category `statistical_evidence`, and four rule ids:

  | Rule | Outcome | Category | Priority |
  |---|---|---|---|
  | `metric_meaningful_regression` | blocked | `regression_gate` | 60 |
  | `statistical_gate_configuration_invalid` | blocked | `policy_configuration` | 85 |
  | `metric_comparison_unmeasurable` | inconclusive | `measurement_trust` | 97 |
  | `metric_noninferiority_not_shown` | inconclusive | `statistical_evidence` | 135 |

- **3.0.0 catalog:** the 2.0.0 entries without `pass_rate_regression` and `statistical_metric_regression`, plus the four new rules. Priorities are unique.
- **Version constants:**
  - `STATISTICAL_DECISION_SEMANTICS_VERSION = "3.0.0"`;
  - `SUPPORTED_DECISION_SEMANTICS_VERSIONS` = {1.0.0, 2.0.0, 3.0.0};
  - `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` = {2.0.0, 3.0.0}.
- The 1.0.0 and 2.0.0 catalogs are untouched. `DECISION_SEMANTICS_VERSION` stays `"2.0.0"`, the ungated version.

`policy/statistical_gate.py`: new evidence models, both pure pydantic with no numpy.
- `StatisticalGateMetricEvidence`:
  - fields: status, reasons, margin, n_pairs, estimate, lower, upper, b, c, adjusted margin and zero p-values, regression flag, limitations;
  - an UNMEASURABLE result needs a reason and no regression flag;
  - a measured result needs its p-values, and a decisive result needs its interval.
- `StatisticalGateEvidence`: method version, alpha, sorted unique metrics, `metrics_without_evaluator`.

`policy/engine.py` (LF):
- **Version selection.** `decision_semantics_version_for(rules)` returns 2.0.0 when `statistical_gate is None` and 3.0.0 otherwise. `PolicyEvaluation.decision_semantics_version` records the version used.
- **`PolicySubject.statistical_gate`.** Optional, and omitted from dumps when `None`, so existing subject dumps are unchanged.
- **Ungated rules with gate evidence** raise `ValueError`.
- **Evidence check under 3.0.0.** The engine checks the evidence against the pinned rules: method version, alpha, gating-metric set, margins, scales per the registry, MEANINGFUL_REGRESSION ⇒ adjusted margin p < α, NON_INFERIOR ⇒ adjusted margin p ≥ α, and regression flag ⇔ adjusted zero p < α. Any mismatch raises `ValueError` (`statistical gate evidence does not match the pinned rules: …`), so no decision is produced.
- **Engine-side UNMEASURABLE overrides (fail closed).** A gating metric becomes UNMEASURABLE when:
  - there is no baseline (`no_baseline`, decision 12);
  - there is no evidence (`no_gate_evidence`);
  - its candidate or baseline measurement is out of range (`out_of_range_measurement`).

  Holm is not recomputed after an override. An override can only add an INCONCLUSIVE finding; it never makes another metric less likely to block (see choice 3).
- **The four checks.** Each carries per-metric `metrics.statistical_gate`, the lists `regression_detected_underpowered` and `regression_within_margin`, numeric observed values (estimate, lower, upper, n_eff, b, c, p_margin_adjusted, p_zero_adjusted) and expected values (margin, alpha).
  - MEANINGFUL_REGRESSION and non-inferiority-not-shown are `not_evaluated` (`precondition_unmet:no_baseline`) without a baseline.
  - The configuration check matches a gating metric that is not release-critical (`statistical_gate.metric_declared:<m>`), or that the evidence reports as having no evaluator (`statistical_gate.metric_evaluator:<m>`).
- **Checker coverage.** The checker set is filtered per version and must cover the version's catalog exactly, or the engine raises.
- **Text changes under 3.0.0 only.**
  - The `candidate_case_failures` reason text no longer claims that the pass rate did not regress.
  - `all_requirements_satisfied` has its own reason text and records the pass rates with `pass_rate_role: descriptive` (decision 13), together with any `regression_within_margin`.
  - 2.0.0 text is unchanged, as the golden replay proves.

Consumers:
- `deployment/deployer.py`: a version must be in `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS`; the per-version catalog checks are unchanged. A 3.0.0 decision naming a retired rule, or a 2.0.0 decision naming a 3.0.0 rule, is refused as an unknown rule.
- `api/release_routes.py` `_status`: an allowed 2.0.0 decision is reported exactly as before. An allowed 3.0.0 decision is reported `allowed` only if its rule id exists in the 3.0.0 catalog with outcome allowed; otherwise it is `failed`.
- Category consumers were inventoried:
  - observability labels outcomes only (`_bounded_decision_label`);
  - the API passes `rule_category` through as a string;
  - RCA does not use policy categories;
  - so none needed changes.
- `ingestion/outbox.py` already passes the version through unchanged.

Docs:
- `docs/policy/rules.md` (LF):
  - an `Outcome in 3.0.0` line on all 24 existing entries, generated from the catalog (`—` for the two retired rules);
  - notes on `pass_rate_regression`, `statistical_metric_regression`, `candidate_case_failures` and `all_requirements_satisfied`;
  - four new entries.
- `docs/policy/semantics_changelog.md` (LF): a new "2.0.0 -> 3.0.0" section.

## Choices made without the owner

1. **Route catalog check for 3.0.0 only.** Decision 9 says "each validated against its own catalog". The existing assertion `_status(PolicyDecision(outcome="allowed", decision_semantics_version="2.0.0")) == "allowed"` (no rule id, in `tests/policy/test_slice1_consumers.py`) shows that the route does not check the 2.0.0 catalog today. Adding the check for 2.0.0 would change ungated behaviour, which the unattended rules forbid. **Owner decision needed** if the 2.0.0 route should also check the catalog.
2. **Missing evidence under a gated policy** gives UNMEASURABLE `no_gate_evidence` (INCONCLUSIVE), not an exception. The engine is pure and stays total. Until slice 6, a gated release through the service is therefore INCONCLUSIVE, never ALLOWED.
3. **Engine overrides without re-running Holm.** Adding p = 1 for an overridden metric could only raise the other metrics' adjusted p-values. Keeping the persisted values can therefore make a block more likely, never an ALLOWED. Slice 6 feeds out-of-range and no-baseline reasons into `classify_gate` before classification, so in production the override does not change anything.
4. **Evidence inconsistent with the pinned rules raises.** It is an integrity failure, not a data condition.
5. **Worked example (decision 10) with the release-level REVIEW rule.** With 28 failed cases and `review_on_candidate_case_failure=True`, REVIEW outranks INCONCLUSIVE, so the outcome is REVIEW. The finding `metric_noninferiority_not_shown` still matches and lists exact_match in `regression_detected_underpowered`. With review disabled, δ = 0.03 gives INCONCLUSIVE (primary `metric_noninferiority_not_shown`) and δ = 0.01 gives BLOCKED (`metric_meaningful_regression`). All three are tested.

## Tests

New:
- `tests/policy/test_decision_semantics_2_golden.py`: 116 tests (115 replays and 1 coverage check).
- `tests/policy/test_statistical_gate_engine.py`: 41 tests covering:
  - catalogs per version;
  - each new rule matched, not matched and not evaluated;
  - precedence: existing BLOCKED > gate, REVIEW > INCONCLUSIVE, MEANINGFUL_REGRESSION > REVIEW, out-of-range primary over unmeasurable, unmeasurable over underpowered;
  - no baseline, missing evidence, configuration errors;
  - 8 evidence/rules mismatch refusals;
  - the regression lists, pass rate ignored, thresholds still applied;
  - shuffle determinism, order validation, a numeric trace;
  - the worked example end to end through the real `paired_gate` functions.
- `tests/deployment/test_deployment_semantics_3.py`: 8 tests.
- `tests/api/test_release_route_semantics_3.py`: 5 tests.

Existing assertions changed: **none**. No existing test hardcodes the supported version set as a whole: `test_rule_catalog.py` checks individual versions and the route test checks 1.0.0 and 9.9.9 as refused. Every existing assertion passes unchanged.

## Verification

| Check | Label | Evidence |
|---|---|---|
| Golden replay before the engine edit | TESTED AND PASSED | `116 passed in 0.68s` (`p2c_s4_golden_before.log`) |
| Failing first: engine tests | TESTED AND FAILED (intended) | Collection error on the new imports (`p2c_s4_failing.log`) |
| Failing first: consumer tests | TESTED AND FAILED (intended) | 4 failed, 9 passed: 3.0.0 refused by the deployer and reported `failed` by the route (`p2c_s4_consumers_failing.log`) |
| Engine and golden tests after the change | TESTED AND PASSED | `157 passed in 7.02s` |
| `tests/policy tests/deployment tests/api tests/ingestion` | TESTED AND PASSED | `621 passed in 264.22s` (`p2c_s4_focused.log`) |
| ruff F401/F821 on all changed and new Python files | TESTED AND PASSED | `All checks passed!` |
| Full suite | TESTED AND PASSED except the pre-existing failure | `1 failed, 2865 passed, 99 skipped in 1133.93s` (`p2c_s4_full.log`) |
| `test_http_middleware_overhead_is_reported_and_bounded` | TESTED AND FAILED (pre-existing) | The only failure. It failed before any Phase 2c change and was not edited. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | `RESULT: OK` (`p2c_s4_import_check.log`) |
| PostgreSQL and Kafka paths | NOT TESTED | 99 skips: no `DATABASE_URL` or `KAFKA_*` |

## Snapshot

`/mnt/c/Users/user/R10_2c_snapshots/slice4/` holds the pre-slice versions of:
- `policy/engine.py`, `policy/rule_catalog.py`, `policy/statistical_gate.py`;
- `deployment/deployer.py`, `api/release_routes.py`;
- `docs/policy/rules.md`, `docs/policy/semantics_changelog.md`.

It also has `golden/` with the capture runner, the raw and clean captures, and the sha256. New files:
- `tests/policy/golden/decision_semantics_2_0_0.json`;
- `tests/policy/test_decision_semantics_2_golden.py`;
- `tests/policy/test_statistical_gate_engine.py`;
- `tests/deployment/test_deployment_semantics_3.py`;
- `tests/api/test_release_route_semantics_3.py`;
- this report.
