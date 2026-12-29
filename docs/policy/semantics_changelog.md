# Decision semantics changelog

## 1.0.0 -> 2.0.0

Owner decisions: section 4.1 Option C (zero cases blocked, small sample inconclusive) and section 4.2 Option A (dataset coverage split into population-invalid blocked and measurement-incomplete inconclusive).

| Rule | 1.0.0 | 2.0.0 | Reason |
|---|---|---|---|
| `evaluation_sample_below_floor` | — | inconclusive | Owner decision 4.1 Option C: 1 to below-floor cases is insufficient measurement. |
| `metric_threshold_not_measured` | blocked | inconclusive | Measurement insufficiency reclassified to inconclusive. |
| `declared_metric_unmeasured` | blocked | inconclusive | Measurement insufficiency reclassified to inconclusive. |
| `measurement_success_ratio_insufficient` | blocked | inconclusive | Measurement insufficiency reclassified to inconclusive. |
| `case_measurement_coverage_insufficient` | blocked | inconclusive | Measurement insufficiency reclassified to inconclusive. |
| `baseline_declared_metric_unmeasured` | blocked | inconclusive | Measurement insufficiency reclassified to inconclusive. |
| `baseline_measurement_success_ratio_insufficient` | blocked | inconclusive | Measurement insufficiency reclassified to inconclusive. |
| `baseline_case_measurement_coverage_insufficient` | blocked | inconclusive | Measurement insufficiency reclassified to inconclusive. |
| `dataset_case_coverage_incomplete` | blocked | — | Owner decision 4.2 Option A: replaced by the two split rules. |
| `dataset_case_population_invalid` | — | blocked | Owner decision 4.2 Option A: population integrity violations. |
| `dataset_case_measurement_incomplete` | — | inconclusive | Owner decision 4.2 Option A: measurement under-coverage. |
| `measurement_out_of_range` | — | inconclusive | Slice 2: an out-of-range bounded measurement or regression median is untrustworthy evidence (category `measurement_trust`, priority 95). |
| `metric_below_threshold` | blocked | blocked | Slice 2: `not_evaluated` with `precondition_unmet:out_of_range_measurement` when the only thresholded metrics not met are out of range. |
| `statistical_metric_regression` | blocked | blocked | Slice 2: blocks on trusted regressions only; `not_evaluated` with `precondition_unmet:out_of_range_measurement` when all are untrusted. |

Regression tests pinning these changes: `tests/policy/test_rule_catalog.py` (split outcomes, precedence, single-finding primary rule ids), `tests/release/test_remaining_integrity.py`, `tests/release/test_evidence_sufficiency.py`, and `tests/release/test_metric_thresholds.py`.

Slice 2 measurement changes in 2.0.0: `semantic_similarity` declares bounds `[-1, 1]` (raw cosine; the evaluator's computation is unchanged), thresholds are validated against each metric's declared bounds, out-of-range success rows are counted in `MetricMeasurement.out_of_range_rows` and excluded from `successful_rows`, `measured_rows`, `mean_score`, case coverage and dataset coverage, and non-success rows are counted by failure kind in `MetricMeasurement.failure_kind_counts`. Regression tests: `tests/policy/test_slice2_out_of_range.py` and `tests/release/test_slice2_out_of_range_release.py`.

2.0.0 covers slice 1 and slice 2; any 2.0.0 decision recorded during development before slice 2 cannot be distinguished.

Rules not listed kept their 1.0.0 outcome in 2.0.0.

## 2.0.0 -> 3.0.0

3.0.0 is selected only by a pinned ruleset that configures `statistical_gate` (`PolicyRules.statistical_gate`, environment variable `AI_EVAL_POLICY_STATISTICAL_GATE`, which requires `AI_EVAL_POLICY_VERSION`). A ruleset without it keeps 2.0.0 unchanged: same catalog, checks, findings, order and bytes, proven by `tests/policy/test_decision_semantics_2_golden.py`. Pinned policy hashes are unchanged because an absent gate is omitted from the serialised rules.

| Rule | 2.0.0 | 3.0.0 | Reason |
|---|---|---|---|
| `pass_rate_regression` | blocked | — | Owner decision 13: the composite case pass rate is descriptive only. |
| `statistical_metric_regression` | blocked | — | Replaced by paired non-inferiority with margins. |
| `metric_meaningful_regression` | — | blocked | Holm-adjusted margin test rejects non-inferiority (category `regression_gate`, priority 60). |
| `statistical_gate_configuration_invalid` | — | blocked | Gating metric not declared by the plan or without an evaluator (category `policy_configuration`, priority 85). |
| `metric_comparison_unmeasurable` | — | inconclusive | Gating metric cannot be compared (category `measurement_trust`, priority 97). |
| `metric_noninferiority_not_shown` | — | inconclusive | Gating metric UNDERPOWERED (new category `statistical_evidence`, priority 135). |

Also in 3.0.0: the `candidate_case_failures` reason text no longer claims that the pass rate did not regress, and `all_requirements_satisfied` records the pass rates as descriptive. `regression_tolerance` and `block_on_statistical_regression` are ignored. The deployer and the release route accept `2.0.0` and `3.0.0`, each checked against its own catalog (the route checks the catalog for 3.0.0 only, so 2.0.0 route behaviour is unchanged). Regression tests: `tests/policy/test_statistical_gate_engine.py`, `tests/policy/test_statistical_gate_rules.py`, `tests/deployment/test_deployment_semantics_3.py`, `tests/api/test_release_route_semantics_3.py`.

Rules not listed keep their 2.0.0 outcome, category and priority in 3.0.0.

### 3.0.0 amended in place (2026-12-22, owner decision D2)

3.0.0 had never been used for a real decision, so it was amended in place rather than given a new version. `StatisticalGateRules` gained `statistically_ungated_metrics` (default empty, serialised sorted). `statistical_gate_configuration_invalid` now also blocks when a release-critical score metric is neither gated nor listed there. Its finding gained `undecided_release_critical_metric_count` (observed and expected) and the metrics `statistically_ungated_metrics` and `undecided_release_critical_metrics`. `all_requirements_satisfied` records `statistically_ungated_metrics`. Because the gate rules always serialise the new field, the content hash of every gated ruleset changed. No 3.0.0 decision or gated ruleset existed outside tests. 2.0.0 is unchanged: an absent gate is still omitted from the serialised rules, and `tests/policy/test_decision_semantics_2_golden.py` replays the 2.0.0 golden output byte for byte. Regression tests: `tests/policy/test_statistical_gate_ungated_metrics.py`, `tests/release/test_statistical_gate_slice7.py`.

## 3.0.0 -> 4.0.0 (slice 1: catalog and pure engine)

4.0.0 is selected only by a ruleset that sets `PolicyRules.case_outcomes` (`CaseOutcomeRules`, three required per-risk resolved-case coverage minima). No environment variable selects it. A 4.0.0 ruleset must also configure `statistical_gate`, and it must not gate a metric produced by an `llm_judge` engine (`GATEABLE_LLM_JUDGE_METRICS`: `groundedness`; owner review R4; the other llm_judge metric, `claim_support`, has scale `unbounded` and is already refused by `StatisticalGateRules`). An absent `case_outcomes` is omitted from the serialised rules, so every pinned hash is unchanged. At slice 1, 4.0.0 was not yet deployable: `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` was still {2.0.0, 3.0.0}, and the version was not in `SUPPORTED_DECISION_SEMANTICS_VERSIONS`. Slice 4 changed both (below).

| Rule | 3.0.0 | 4.0.0 | Reason |
|---|---|---|---|
| `candidate_case_failures` | review | — | Replaced by per-case outcomes by risk (decision B1). |
| `dataset_not_fully_classified` | — | blocked | Unclassified, all-unclassified or missing classification (R2; category `dataset_integrity`, priority 175). |
| `case_outcome_failed` | — | blocked | HIGH-risk FAIL (B1; category `human_review`, priority 187). |
| `case_review_required` | — | review | HIGH-risk REVIEW_REQUIRED (B2; category `human_review`, priority 191). |
| `case_outcome_inconclusive` | — | inconclusive | HIGH-risk INCONCLUSIVE or missing outcome (B2; category `measurement_trust`, priority 192). |
| `case_risk_coverage_insufficient` | — | inconclusive | Resolved / declared below the minimum for a risk level (R3; category `measurement_sufficiency`, priority 193). |

`PolicySubject` gained `case_outcomes` and `dataset_classification`, both empty by default and omitted from its dump when empty. The engine reads them only under 4.0.0. Supplying them under 1.0.0, 2.0.0 or 3.0.0 raises `ValueError`. Rules not listed keep their 3.0.0 outcome, category and priority in 4.0.0. Regression tests: `tests/policy/test_decision_semantics_4_catalog.py`, `tests/policy/test_decision_semantics_4_engine.py`.

### 3.0.0 -> 4.0.0, slices 2 and 3: release evidence and registry proof

- Case outcomes are derived at evidence-snapshot time by the release service, from persisted results, the dataset classification and a registry resolution at one injected `now` (owner review R1). They are written to `case_outcomes` (migration `0021`) in the bundle's transaction. The policy reads `PolicySubject.case_outcomes` and `dataset_classification` from those rows only, never from the run pass-rate counters.
- A digest of the rows and judge proofs is part of the evidence snapshot and its content hash. It is re-verified on decision entry, and a tampered, deleted or re-revised row refuses the decision before the policy engine runs.
- `judge_validated` is true only through a current VALIDATED `judge_validation_records` record for the exact judge manifest, metric, risk level and tenant. Each row and the decision details store the proof: `manifest_hash`, `metric_name`, `risk_level`, `judge_validated`, `reason_code`, `record_id`, `record_content_hash`, `resolved_at` and `tenant_id`. A past decision reads its stored rows, so a later revocation does not change it.
- No rule, outcome, category or priority changed. Regression tests: `tests/release/test_decision_semantics_4_release.py`, `tests/release/test_decision_semantics_4_registry_proof.py`.

### 3.0.0 -> 4.0.0, slice 4: consumers (owner decision 8)

- `SUPPORTED_DECISION_SEMANTICS_VERSIONS` is {1.0.0, 2.0.0, 3.0.0, 4.0.0}. `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` is {2.0.0, 3.0.0, 4.0.0}; 1.0.0 stays non-deployable.
- The deployer accepts a 4.0.0 decision only when its recorded rule, outcome and category match the 4.0.0 catalog, exactly as for 2.0.0 and 3.0.0. A 4.0.0 decision naming `candidate_case_failures`, and a 2.0.0 or 3.0.0 decision naming a 4.0.0 rule, are refused as unknown rules.
- The release route catalog-checks `allowed` decisions of 3.0.0 and 4.0.0 (`CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS`). 2.0.0 route behaviour is unchanged (D4). 1.0.0 and unknown versions are reported `failed`.
- The decision API (`DecisionResponse`) and the outbox decision event pass `decision_semantics_version` `4.0.0`, its rule id and rule category through unchanged; neither keeps an acceptance set.
- 2.0.0 and 3.0.0 catalogs, outcomes, rules and pinned hashes are unchanged. At slice 4 no environment variable selected 4.0.0; see the selector below.
- Regression tests: `tests/deployment/test_deployment_semantics_4.py`, `tests/api/test_release_route_semantics_4.py`. Two exact-set assertions changed as intended (owner review R7): `tests/policy/test_decision_semantics_4_catalog.py` and `tests/policy/test_statistical_gate_engine.py::test_version_constants_and_selection`.

### 3.0.0 -> 4.0.0, environment selector (2026-12-24)

- `AI_EVAL_POLICY_CASE_OUTCOMES` (JSON `CaseOutcomeRules`) selects 4.0.0 from the environment. It requires `AI_EVAL_POLICY_STATISTICAL_GATE` and an explicit, non-default `AI_EVAL_POLICY_VERSION`.
- Unset or blank changes nothing: every existing ruleset and content hash is byte-identical.
- A malformed value refuses to start, and there is no fallback to 2.0.0 or 3.0.0.
- No rule, outcome, category or priority changed. Test: `tests/policy/test_policy_case_outcomes_environment.py`.

## 5.0.0 (run evidence)

5.0.0 is selected only by `PolicyRules.run_evidence` (`AI_EVAL_POLICY_RUN_EVIDENCE=enforced`). It adds two rules to whatever base the ruleset configures.

| Rule | 2.0.0 to 4.0.0 | 5.0.0 | Reason |
|---|---|---|---|
| `run_evidence_incomplete` | — | inconclusive | A run with a hole or a contradiction does not count as passed (priority 55). |
| `run_completeness_unknown` | — | review | Nothing proves that the run is complete (priority 195). |

- Every other rule keeps its outcome, category and priority. Rules, content hashes and decisions of 2.0.0, 3.0.0 and 4.0.0 are unchanged.
- 5.0.0 was added to the supported, deployable and catalog-checked sets. Six exact-set assertions were extended, and three tests that used `5.0.0` as an example of an unknown version now use `6.0.0`.
- Tests: `tests/policy/test_decision_semantics_5.py`, `tests/release/test_run_evidence_release.py`.

### 5.0.0 amended in place (2026-12-29)

5.0.0 is off by default and had not been used for a real release, so it was amended in place.

| Rule | Before | Now | Reason |
|---|---|---|---|
| Any INCONCLUSIVE rule together with any REVIEW rule | review | inconclusive | Less evidence never gives a softer outcome. BLOCKED stays BLOCKED. |
| `profile_capability_unknown` | — | review | UNKNOWN for `tools` or `retrieval`, or no stored profile of the candidate, can hide a missing check (priority 196). |
| `profile_check_removed` | — | review | The candidate profile no longer selects a check of the baseline profile (priority 197). |

- 5.0.0 has one own outcome order: BLOCKED, INCONCLUSIVE, REVIEW, ALLOWED. The shared outcome precedence of 2.0.0, 3.0.0 and 4.0.0 is unchanged.
- The evidence holds `profile_comparison`. A 5.0.0 evidence bundle stored before this change and not yet decided is refused (`run_evidence.unchanged`) and needs a new execution.
- Plans, rules, content hashes and decisions of 2.0.0, 3.0.0 and 4.0.0 are unchanged.
- Four tests expected the old behaviour and were updated: the exact list of new rules, two that expected `allowed` with `retrieval` UNKNOWN, and `test_a_failure_in_a_run_with_a_hole_still_counts`, which expected `review`. Three tests about something else now store a profile. The same expectation changed in one PostgreSQL test.
- Tests: `tests/policy/test_run_rules_combinations.py`, `tests/release/test_profile_comparison_release.py`.
