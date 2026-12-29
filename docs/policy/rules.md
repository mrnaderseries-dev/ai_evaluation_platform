# Policy rules

Every `PolicyRuleId` has one entry below. Outcomes are shown per decision semantics version; a dash means the rule does not exist in that version. Precedence is `blocked > review > inconclusive > allowed`, with ties among the winning outcome broken by the catalog priority field.

Catalog check at deployment: the deployer (`deployment/deployer.py`, `_require_current_semantics`) refuses a decision whose semantics version is not deployable (`DEPLOYABLE_DECISION_SEMANTICS_VERSIONS`: 2.0.0, 3.0.0, 4.0.0 or 5.0.0), that records no rule id or an unknown rule, or whose recorded outcome or category differs from that version's catalog. This applies to 2.0.0 to 5.0.0 alike; 1.0.0 and unknown versions are refused. The release route (`GET /api/v1/executions/{execution_id}`, status field) checks an `allowed` decision against its version's catalog for 3.0.0, 4.0.0 and 5.0.0 (`CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS`), reports 2.0.0 decisions as before, and reports `failed` for 1.0.0 and unknown versions; the deployer remains the enforcing check for 2.0.0 (owner decision D4, slice 7). 4.0.0 was added to both sets in slice 4 (owner decision 8). Tests: `tests/deployment/test_deployment_semantics.py`, `tests/deployment/test_deployment_semantics_3.py`, `tests/deployment/test_deployment_semantics_4.py`, `tests/api/test_release_route_semantics_3.py`, `tests/api/test_release_route_semantics_4.py`.

## Environment configuration

`rules_from_environment` (`policy/engine.py`) builds the pinned ruleset from these variables. All are unset by default. Unset or blank gives exactly the default ruleset `PolicyRules()` (policy 1.7.0, decision semantics 2.0.0) and its content hash. Errors stop configuration and name the variable.

| Variable | Sets | Format | Requires `AI_EVAL_POLICY_VERSION` |
|---|---|---|---|
| `AI_EVAL_POLICY_METRIC_THRESHOLDS` | `metric_thresholds` | `<metric>=<score>,...` | no (default 1.7.1) |
| `AI_EVAL_POLICY_STATISTICAL_GATE` | `statistical_gate` (selects 3.0.0) | JSON object of `StatisticalGateRules`, including `statistically_ungated_metrics` | yes |
| `AI_EVAL_POLICY_CASE_OUTCOMES` | `case_outcomes` (selects 4.0.0) | JSON object of `CaseOutcomeRules`: exactly `min_resolved_coverage_high`, `min_resolved_coverage_medium` and `min_resolved_coverage_low` | yes, and `AI_EVAL_POLICY_STATISTICAL_GATE` |
| `AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE` | `review_on_candidate_case_failure` | exactly `true` or `false` | yes |
| `AI_EVAL_POLICY_UNGATED_METRICS` | `ungated_metrics` | comma-separated registered score metrics, no empty entry, no repeat | yes |
| `AI_EVAL_POLICY_RUN_EVIDENCE` | `run_evidence` (selects 5.0.0) | exactly `enforced` | yes |
| `AI_EVAL_POLICY_VERSION` | `policy_version` | non-empty string | — |

Rules for the last two variables:
- Setting either one requires an explicit `AI_EVAL_POLICY_VERSION`.
- That version may not reuse a default version (1.7.0, 1.7.1), whose content hashes are already pinned.
- Their errors name only the variable (with an entry position or a validation location), never the value. Model validation errors, such as a metric that is both thresholded and waived, are reported as locations and error types only.
- The older `AI_EVAL_POLICY_METRIC_THRESHOLDS` errors still quote the offending entry. That is unchanged.

A complete gated policy can therefore be configured from the environment alone, for example:
- `AI_EVAL_POLICY_VERSION`;
- `AI_EVAL_POLICY_METRIC_THRESHOLDS=exact_match=0.75`;
- `AI_EVAL_POLICY_UNGATED_METRICS=citation,groundedness,retrieval`;
- `AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE=false`;
- `AI_EVAL_POLICY_STATISTICAL_GATE` gating `exact_match` and listing the same three metrics in `statistically_ungated_metrics`.

Tests: `tests/policy/test_policy_environment_variables.py`, `tests/release/test_policy_environment_gated_release.py`.

## Decision semantics 5.0.0

5.0.0 is selected only by `PolicyRules.run_evidence = "enforced"`. An absent value is omitted from the serialised rules, so every earlier content hash is unchanged. It works on top of the ungated ruleset, the statistical gate, or the gate with case outcomes.

- Its catalog holds every rule of 2.0.0, 3.0.0 and 4.0.0 with the same outcome, category and priority, plus `run_evidence_incomplete`, `run_completeness_unknown`, `profile_capability_unknown` and `profile_check_removed`. The per-rule entries below therefore do not repeat 5.0.0.
- A rule that the configured base does not use is `not_evaluated`: `pass_rate_regression` and `statistical_metric_regression` with a gate, `candidate_case_failures` with case outcomes, the gate rules without a gate, the case rules without case outcomes.
- Pass rates stay as measured. A failure in an incomplete run counts, and the decision shows for each version how many passes were measured and how many count. With case outcomes, a PASS from an incomplete run is not a resolved case.
- Less evidence never gives a softer outcome. The order inside 5.0.0 is BLOCKED, INCONCLUSIVE, REVIEW, ALLOWED, for every rule. The shared precedence of the older versions, where REVIEW comes before INCONCLUSIVE, is unchanged.
- The profile rules hold for every agent type. A candidate without a stored profile counts as UNKNOWN for `tools` and `retrieval`. A missing baseline profile is only shown. A plan made from a profile uses exactly that profile of the candidate; if it is gone or changed there is no decision (`run_evidence.planned_profile`). Otherwise the newest profile counts. The baseline always uses its newest profile.
- `run_evidence.profile_comparison` shows the changed capabilities, tools, tool effects and limits. Its status is `COMPARED`, `UNKNOWN` (a version has no stored profile) or `NO_BASELINE_VERSION`.
- The marks and the profile comparison are stored in the evidence bundle and compared again when the decision is made. A changed mark, or a new newest profile, stops the decision (`run_evidence.unchanged`).
- The decision details hold `run_evidence` (versions, affected runs, claimed metrics, capability gaps, profile comparison) and `limitations` in words. Both numbers are shown when the shares of incomplete runs differ; no threshold applies.
- A metric is listed as claimed when at least one measured run has no event that somebody other than the agent observed, of the types the metric reads (`evaluation/metric_semantics.py`). This never changes the outcome.
- Tests: `tests/policy/test_decision_semantics_5.py`, `tests/policy/test_run_rules_combinations.py`, `tests/release/test_run_evidence_release.py`, `tests/release/test_profile_comparison_release.py`.

## Decision semantics 4.0.0 selector

4.0.0 is selected by `decision_semantics_version_for` (`policy/engine.py`) only when the pinned ruleset sets `PolicyRules.case_outcomes` (`CaseOutcomeRules`). From the environment, `rules_from_environment` sets it only from `AI_EVAL_POLICY_CASE_OUTCOMES` (owner decision on open point 2 of `docs/reports/R10_semantics_4_slice4.md`). An existing 2.0.0 or 3.0.0 ruleset is never switched to 4.0.0: with the variable unset or blank, every ruleset and content hash is byte-identical to before.

`AI_EVAL_POLICY_CASE_OUTCOMES`, for example `{"min_resolved_coverage_high":1.0,"min_resolved_coverage_medium":0.95,"min_resolved_coverage_low":0.90}`:
- It requires `AI_EVAL_POLICY_STATISTICAL_GATE` and an explicit `AI_EVAL_POLICY_VERSION` that is not a default version (1.7.0, 1.7.1). It composes with the other policy variables.
- Parsing is strict, and a refusal stops the process: `DEFAULT_RULES` is built at import, so no runtime starts. The refusals are: invalid JSON (including `NaN` and `Infinity`), anything but a JSON object, a missing minimum, a minimum that is not a number in [0, 1] (strings, booleans and null included), and an unknown key. There is never a fallback to 2.0.0 or 3.0.0.
- Errors name the variable and give only validation locations and error types, never a value. An unknown key is reported as `unknown_key`, without its name.
- A gate that gates an `llm_judge` metric is refused together with this variable (R4).
- Tests: `tests/policy/test_policy_case_outcomes_environment.py`.

- `CaseOutcomeRules` has three required fields with no defaults: `min_resolved_coverage_high`, `min_resolved_coverage_medium` and `min_resolved_coverage_low`. Each must be a number in [0, 1] (a boolean, a non-number or a non-finite value is refused). A missing or invalid value refuses the ruleset.
- A 4.0.0 ruleset must also configure `statistical_gate`: 4.0.0 inherits the 3.0.0 gate and has no ungated path. A ruleset with `case_outcomes` and no gate is refused.
- The gate must not gate a metric produced by an `llm_judge` engine (`groundedness`; owner review R4), because the inherited gate marks such a metric `judge_not_validated`.
- Like every gated ruleset, it needs an explicit policy version that is not a default version.
- An absent `case_outcomes` is omitted from the serialised rules, so every 2.0.0 and 3.0.0 content hash is unchanged.

Under 4.0.0 the release service derives one case outcome per classified candidate case at evidence-snapshot time and writes them to `case_outcomes`, bound to the evidence bundle; the policy reads only those rows (see `docs/cases/case_outcomes.md`, "Release evidence"). The run pass-rate counters remain descriptive.

### First releases under 4.0.0

A first release has no baseline. The inherited gate then reports every gating metric `UNMEASURABLE` with reason `no_baseline`, so `metric_comparison_unmeasurable` makes the decision INCONCLUSIVE whatever the case outcomes are. Because 4.0.0 has no ungated path, a first release cannot be ALLOWED under 4.0.0; it must be decided under an explicit ungated 2.0.0 policy, or wait until a baseline exists (plan section 6.2, owner decision 4). Test: `tests/policy/test_decision_semantics_4_engine.py::test_a_first_release_without_baseline_is_inconclusive_under_4_0_0`.

### No reviewer until Phase 4

Until Phase 4 no reviewer exists: every case has `review_status = NOT_REQUIRED` and `reviewer_available = false` (B5). A HIGH-risk case always needs review, so a HIGH-risk case that would otherwise pass is INCONCLUSIVE with `reviewer_unavailable`, and `case_outcome_inconclusive` makes the release INCONCLUSIVE. `case_review_required` (REVIEW) is therefore unreachable with no reviewer. A HIGH-risk trusted FAIL still blocks through `case_outcome_failed`. This is a deliberate fail-closed dead end (owner decision 5, Option A): HIGH-risk review is never waived, and unresolved HIGH-risk cases are never excluded. As rollout guidance only (Option E, documentation, not enforced in code), do not pin 4.0.0 for datasets with HIGH-risk cases before Phase 4 unless INCONCLUSIVE decisions are accepted. Likewise, while no judge record is VALIDATED, a case that consults a judge is INCONCLUSIVE (owner review R6), so a 4.0.0 ALLOWED needs LOW or MEDIUM cases with deterministic verification and no judge. Tests: `tests/release/test_decision_semantics_4_release.py` (an unresolved HIGH case gives `case_outcome_inconclusive`), `tests/release/test_decision_semantics_4_registry_proof.py`.

## `execution_not_completed`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Execution must have completed before any release decision.

- Prevents: Releasing on a running or failed execution.

- Outcome in 1.0.0: blocked (category `execution_integrity`)

- Outcome in 2.0.0: blocked (category `execution_integrity`)

- Outcome in 3.0.0: blocked (category `execution_integrity`, priority 10)

- Outcome in 4.0.0: blocked (category `execution_integrity`, priority 10)

- Known limitations: Only the recorded execution status is considered; it does not inspect partial results.

- Related tests: tests/release/test_evidence_integrity.py

## `no_evaluation_results`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Zero evaluated cases cannot support a release decision.

- Prevents: Treating an empty run as evidence.

- Outcome in 1.0.0: blocked (category `execution_integrity`)

- Outcome in 2.0.0: blocked (category `execution_integrity`)

- Outcome in 3.0.0: blocked (category `execution_integrity`, priority 20)

- Outcome in 4.0.0: blocked (category `execution_integrity`, priority 20)

- Known limitations: Applies only when total_cases is exactly zero in semantics 2.0.0.

- Related tests: tests/release/test_remaining_integrity.py; tests/policy/test_rule_catalog.py

## `evaluation_sample_below_floor`

- Introduced in: unknown (pre-2.0.0)

- Purpose: A sample of 1 to min_total_cases-1 cases is too small to decide.

- Prevents: Deciding a release from a token sample.

- Outcome in 1.0.0: — (category `—`)

- Outcome in 2.0.0: inconclusive (category `measurement_sufficiency`)

- Outcome in 3.0.0: inconclusive (category `measurement_sufficiency`, priority 25)

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 25)

- Known limitations: The floor is the configured min_total_cases, not a statistical power calculation.

- Related tests: tests/policy/test_rule_catalog.py

## `missing_required_evidence`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Candidate (and declared baseline) evidence must exist.

- Prevents: Skipping regression comparison because a baseline is absent.

- Outcome in 1.0.0: blocked (category `evidence_integrity`)

- Outcome in 2.0.0: blocked (category `evidence_integrity`)

- Outcome in 3.0.0: blocked (category `evidence_integrity`, priority 30)

- Outcome in 4.0.0: blocked (category `evidence_integrity`, priority 30)

- Known limitations: Presence is counted from persisted evidence rows.

- Related tests: tests/release/test_remaining_integrity.py

## `evidence_version_mismatch`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Evidence must belong to the versions under decision.

- Prevents: Deciding from another version's evidence.

- Outcome in 1.0.0: blocked (category `evidence_integrity`)

- Outcome in 2.0.0: blocked (category `evidence_integrity`)

- Outcome in 3.0.0: blocked (category `evidence_integrity`, priority 40)

- Outcome in 4.0.0: blocked (category `evidence_integrity`, priority 40)

- Known limitations: Only version identity is checked here.

- Related tests: tests/release/test_evidence_integrity.py

## `evidence_not_validated`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Evidence must be validated and complete.

- Prevents: Allowing unproven evidence to support a release.

- Outcome in 1.0.0: blocked (category `evidence_integrity`)

- Outcome in 2.0.0: blocked (category `evidence_integrity`)

- Outcome in 3.0.0: blocked (category `evidence_integrity`, priority 50)

- Outcome in 4.0.0: blocked (category `evidence_integrity`, priority 50)

- Known limitations: Unknown validation fails closed.

- Related tests: tests/release/test_evidence_integrity.py

## `pass_rate_regression`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Candidate pass rate must not regress beyond tolerance.

- Prevents: Shipping a candidate worse than baseline.

- Outcome in 1.0.0: blocked (category `regression_gate`)

- Outcome in 2.0.0: blocked (category `regression_gate`)

- Outcome in 3.0.0: —

- Outcome in 4.0.0: —

- Known limitations: Aggregate rate only; per-metric regressions are a separate rule. Retired in 3.0.0: with a statistical gate configured the case pass rate is descriptive only (owner decision 13); `regression_tolerance` is ignored by 3.0.0 evaluation and is kept in `PolicyRules` for 2.0.0 policies.

- Related tests: tests/release/test_release_slice.py

## `statistical_metric_regression`

- Introduced in: unknown (pre-2.0.0)

- Purpose: A persisted significant metric regression blocks.

- Prevents: Hiding a metric-level regression behind aggregate pass rate.

- Outcome in 1.0.0: blocked (category `regression_gate`)

- Outcome in 2.0.0: blocked (category `regression_gate`)

- Outcome in 3.0.0: —

- Outcome in 4.0.0: —

- Known limitations: Trusts the persisted comparison's alpha and adjusted p-value. In 2.0.0 a regression is trusted only if its metric has no out-of-range candidate or baseline evidence and both medians lie within the metric's declared bounds. Trusted regressions still block and the finding names only trusted metrics; untrusted ones are listed under `untrusted_regressions` in the `measurement_out_of_range` finding. If every regression is untrusted the rule is `not_evaluated` with reason code `precondition_unmet:out_of_range_measurement`. Retired in 3.0.0: replaced by the paired non-inferiority rules; `block_on_statistical_regression` is ignored by 3.0.0 evaluation and is kept in `PolicyRules` for 2.0.0 policies.

- Related tests: tests/release/test_statistical_regression_gate.py

## `metric_semantics_missing`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Release-critical metrics must have registered semantics when thresholds are configured.

- Prevents: Gating on a metric whose unit/direction is unknown.

- Outcome in 1.0.0: blocked (category `policy_configuration`)

- Outcome in 2.0.0: blocked (category `policy_configuration`)

- Outcome in 3.0.0: blocked (category `policy_configuration`, priority 80)

- Outcome in 4.0.0: blocked (category `policy_configuration`, priority 80)

- Known limitations: Only evaluated when thresholds are configured.

- Related tests: tests/test_semantics_enforcement.py

## `metric_threshold_missing`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Every release-critical score metric must be thresholded or explicitly waived when value gating is on.

- Prevents: Silently ungated score metrics.

- Outcome in 1.0.0: blocked (category `policy_configuration`)

- Outcome in 2.0.0: blocked (category `policy_configuration`)

- Outcome in 3.0.0: blocked (category `policy_configuration`, priority 90)

- Outcome in 4.0.0: blocked (category `policy_configuration`, priority 90)

- Known limitations: Non-score metrics are excluded by the registry.

- Related tests: tests/release/test_metric_thresholds.py

## `measurement_out_of_range`

- Introduced in: 2.0.0

- Purpose: A bounded score metric whose candidate or baseline evidence contains success rows with values outside the metric's declared bounds, a mean outside those bounds, or a significant regression whose medians lie outside them, is not trustworthy and makes the decision inconclusive. Rows are classified with `value_outside_declared_bounds` in `evaluation/metric_semantics.py`; the declared bounds are `[0, 1]` for `citation`, `exact_match`, `groundedness`, `retrieval` and `tool_usage`, and `[-1, 1]` (raw cosine similarity) for `semantic_similarity`. `latency` has no upper bound and is never out of range.

- Prevents: Treating an evaluator that violated its own output contract as a pass or a fail, for example a negative or above-one groundedness score passing or failing a threshold, or covering a case.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: inconclusive (category `measurement_trust`, priority 95)

- Outcome in 3.0.0: inconclusive (category `measurement_trust`, priority 95)

- Outcome in 4.0.0: inconclusive (category `measurement_trust`, priority 95)

- Missing requirements: `measurement.in_range:<metric>` for each affected metric.

- Evidence: `metric_measurements[].out_of_range_rows` and `failure_kind_counts` in decision details; the finding's trace carries numeric observed values (`<metric>.<side>.out_of_range_rows`, `<metric>.<side>.mean_score`, `<metric>.regression.<median>`) and expected bounds (`<metric>.lower_bound`, `<metric>.upper_bound`).

- Known limitations: Fires even when no threshold is configured. It does not suppress `metric_threshold_not_measured`. Metrics without both declared bounds and unregistered metrics are never out of range. Non-finite values are handled by usability, not by this rule.

- Related tests: tests/policy/test_slice2_out_of_range.py; tests/release/test_slice2_out_of_range_release.py

## `metric_threshold_not_measured`

- Introduced in: unknown (pre-2.0.0)

- Purpose: A configured threshold needs a successful measurement.

- Prevents: Passing a gate that was never exercised.

- Outcome in 1.0.0: blocked (category `measurement_sufficiency`)

- Outcome in 2.0.0: inconclusive (category `measurement_sufficiency`)

- Outcome in 3.0.0: inconclusive (category `measurement_sufficiency`, priority 100)

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 100)

- Known limitations: Mean is over successful, in-range rows only. Out-of-range success rows are excluded from `measured_rows` and `mean_score`, so a metric whose only success rows are out of range is unmeasured here. In 2.0.0 this rule is not suppressed by `measurement_out_of_range`: both stay matched and the catalog priority (95 before 100) makes `measurement_out_of_range` the primary rule.

- Related tests: tests/release/test_metric_thresholds.py

## `metric_below_threshold`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Measured score must clear its configured threshold.

- Prevents: Releasing below the operator's quality floor.

- Outcome in 1.0.0: blocked (category `metric_gate_failure`)

- Outcome in 2.0.0: blocked (category `metric_gate_failure`)

- Outcome in 3.0.0: blocked (category `metric_gate_failure`, priority 110)

- Outcome in 4.0.0: blocked (category `metric_gate_failure`, priority 110)

- Known limitations: In 2.0.0, a thresholded metric with out-of-range candidate evidence is not compared against its threshold. If no other metric falls below its threshold, the rule is `not_evaluated` with reason code `precondition_unmet:out_of_range_measurement` and `measurement_out_of_range` reports the metric. A trusted metric below its threshold still blocks.

- Related tests: tests/release/test_metric_thresholds.py; tests/policy/test_metric_threshold_config.py

## `declared_metric_unmeasured`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Declared release-critical metrics must have successful measurements.

- Prevents: Dropping a required metric from evidence.

- Outcome in 1.0.0: blocked (category `measurement_sufficiency`)

- Outcome in 2.0.0: inconclusive (category `measurement_sufficiency`)

- Outcome in 3.0.0: inconclusive (category `measurement_sufficiency`, priority 120)

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 120)

- Known limitations: Uses successful row counts.

- Related tests: tests/release/test_evidence_sufficiency.py

## `measurement_success_ratio_insufficient`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Metric rows must be measurements, not mostly errors.

- Prevents: Letting one success set the mean amid errors.

- Outcome in 1.0.0: blocked (category `measurement_sufficiency`)

- Outcome in 2.0.0: inconclusive (category `measurement_sufficiency`)

- Outcome in 3.0.0: inconclusive (category `measurement_sufficiency`, priority 130)

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 130)

- Known limitations: Ratio is configurable in PolicyRules.

- Related tests: tests/release/test_evidence_sufficiency.py

## `case_measurement_coverage_insufficient`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Every expected case needs a usable measurement at the required coverage.

- Prevents: Letting unmeasured cases vanish behind aggregates.

- Outcome in 1.0.0: blocked (category `measurement_sufficiency`)

- Outcome in 2.0.0: inconclusive (category `measurement_sufficiency`)

- Outcome in 3.0.0: inconclusive (category `measurement_sufficiency`, priority 140)

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 140)

- Known limitations: Only evaluated when coverage is reported.

- Related tests: tests/release/test_evidence_sufficiency.py

## `baseline_declared_metric_unmeasured`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Baseline release-critical metrics must be measured.

- Prevents: Comparing against an unmeasured baseline.

- Outcome in 1.0.0: blocked (category `measurement_sufficiency`)

- Outcome in 2.0.0: inconclusive (category `measurement_sufficiency`)

- Outcome in 3.0.0: inconclusive (category `measurement_sufficiency`, priority 150)

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 150)

- Known limitations: Only when a baseline is declared and reported.

- Related tests: tests/release/test_remaining_integrity.py

## `baseline_measurement_success_ratio_insufficient`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Baseline metric rows must not be error-dominated.

- Prevents: Resting a comparison on mostly-error baseline rows.

- Outcome in 1.0.0: blocked (category `measurement_sufficiency`)

- Outcome in 2.0.0: inconclusive (category `measurement_sufficiency`)

- Outcome in 3.0.0: inconclusive (category `measurement_sufficiency`, priority 160)

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 160)

- Known limitations: Only when a baseline is declared and reported.

- Related tests: tests/release/test_remaining_integrity.py

## `baseline_case_measurement_coverage_insufficient`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Baseline cases need usable measurements at the required coverage.

- Prevents: Incomplete baseline coverage.

- Outcome in 1.0.0: blocked (category `measurement_sufficiency`)

- Outcome in 2.0.0: inconclusive (category `measurement_sufficiency`)

- Outcome in 3.0.0: inconclusive (category `measurement_sufficiency`, priority 170)

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 170)

- Known limitations: Only when baseline coverage is reported.

- Related tests: tests/release/test_remaining_integrity.py

## `dataset_case_coverage_incomplete`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Legacy combined dataset population and measurement completeness check.

- Prevents: A short dataset masquerading as complete.

- Outcome in 1.0.0: blocked (category `dataset_integrity`)

- Outcome in 2.0.0: — (category `—`)

- Outcome in 3.0.0: —

- Outcome in 4.0.0: —

- Known limitations: Replaced in 2.0.0 by the two split rules below.

- Related tests: tests/release/test_remaining_integrity.py

## `dataset_case_population_invalid`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Declared dataset population must be known, selected as declared, without duplicate case ids.

- Prevents: Integrity violations in the declared population.

- Outcome in 1.0.0: — (category `—`)

- Outcome in 2.0.0: blocked (category `dataset_integrity`)

- Outcome in 3.0.0: blocked (category `dataset_integrity`, priority 180)

- Outcome in 4.0.0: blocked (category `dataset_integrity`, priority 180)

- Known limitations: Does not judge measured-case completeness; see dataset_case_measurement_incomplete.

- Related tests: tests/release/test_remaining_integrity.py; tests/policy/test_rule_catalog.py

## `dataset_case_measurement_incomplete`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Measured cases must cover the declared population.

- Prevents: Incomplete measurement of a valid declared population.

- Outcome in 1.0.0: — (category `—`)

- Outcome in 2.0.0: inconclusive (category `measurement_sufficiency`)

- Outcome in 3.0.0: inconclusive (category `measurement_sufficiency`, priority 185)

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 185)

- Known limitations: Requires the population itself to be otherwise consistent for the primary split classification.

- Related tests: tests/policy/test_rule_catalog.py

## `candidate_case_failures`

- Introduced in: unknown (pre-2.0.0)

- Purpose: Trustworthy candidate case failures require human review.

- Prevents: Auto-allowing a release with failed cases.

- Outcome in 1.0.0: review (category `human_review`)

- Outcome in 2.0.0: review (category `human_review`)

- Outcome in 3.0.0: review (category `human_review`, priority 190)

- Known limitations: Fires only when no higher-precedence outcome wins. In 3.0.0 the reason text no longer claims that the pass rate did not regress, because 3.0.0 does not test the pass rate.

- Outcome in 4.0.0: — (retired; replaced by per-case outcomes by risk level, decision B1: a HIGH-risk FAIL blocks through `case_outcome_failed`, LOW and MEDIUM FAILs are recorded and count as resolved). `review_on_candidate_case_failure` has no effect under 4.0.0, because the rule is not in the 4.0.0 catalog (test: `tests/release/test_decision_semantics_4_release.py`, the counters test, which uses the default `True`).

- Gated policies: `review_on_candidate_case_failure` defaults to `True` and the default is not changed. With it on, any failed candidate case gives REVIEW, so an unchanged agent that fails some cases (for example 80 of 100 passing on both baseline and candidate) can never be ALLOWED under 3.0.0. A gated policy should therefore set `review_on_candidate_case_failure=False` explicitly. That is safe only together with two other protections. First, every release-critical score metric must be either a gating metric or named in `statistical_gate.statistically_ungated_metrics`; otherwise `statistical_gate_configuration_invalid` blocks (owner decision D2), so no score metric can regress unnoticed once the review is off. Second, absolute floors come from `metric_thresholds` (`metric_below_threshold`), because non-inferiority only compares with the baseline and an unchanged but poor agent is non-inferior. With the review on, failed cases still reach a human; with it off, the gate and the thresholds are the only checks, so both must be configured. The environment can set this flag with `AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE` (see "Environment configuration" above; added after slice 7, `docs/reports/postgres_path_repair.md`).

- Related tests: tests/release/test_release_slice.py; tests/release/test_evidence_sufficiency.py; tests/release/test_statistical_gate_slice7.py

## `all_requirements_satisfied`

- Introduced in: unknown (pre-2.0.0)

- Purpose: No blocking, review, or inconclusive finding exists.

- Prevents: Allowing by default when evidence is insufficient.

- Outcome in 1.0.0: allowed (category `acceptance`)

- Outcome in 2.0.0: allowed (category `acceptance`)

- Outcome in 3.0.0: allowed (category `acceptance`, priority 200)

- Outcome in 4.0.0: allowed (category `acceptance`, priority 200)

- Known limitations: Requires every other catalog rule to be not_matched or not_evaluated without a matched finding. In 3.0.0 it matches only if every gating metric is NON_INFERIOR (no other rule matched); its metrics record the pass rates with `pass_rate_role: descriptive` and any `regression_within_margin` metrics.

- Conditions in 4.0.0: all 3.0.0 conditions (every gating metric NON_INFERIOR, every configured threshold met, the evidence and sufficiency rules not matched), and in addition: every candidate case classified (`dataset_not_fully_classified` not matched), no HIGH-risk case FAIL, REVIEW_REQUIRED, INCONCLUSIVE or missing, and resolved-case coverage at or above the configured minimum for every applicable risk level. LOW and MEDIUM FAIL outcomes do not prevent it; they count as resolved and are recorded. Its metrics also record `case_outcomes` (per-risk declared, resolved, failed and coverage) and `case_coverage_minimums`. With no reviewer and no VALIDATED judge record, it is reachable only through LOW or MEDIUM cases decided by deterministic verification (see "No reviewer until Phase 4").

- Related tests: tests/release/test_evidence_sufficiency.py

## `metric_meaningful_regression`

- Introduced in: 3.0.0

- Purpose: A gating metric whose paired candidate-minus-baseline difference is shown, at one-sided alpha after Holm adjustment over the planned gating family, to be worse than minus its non-inferiority margin blocks the release. Binary metrics use the inversion of the Newcombe hybrid score interval (method 10, phi-corrected); bounded continuous metrics use the inversion of a studentized sign-flip test. Unmeasurable metrics enter the Holm family with p = 1.0.

- Prevents: Releasing a candidate whose quality loss on a gated metric is larger than the tolerated margin, with controlled type-I error.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: blocked (category `regression_gate`, priority 60)

- Outcome in 4.0.0: blocked (category `regression_gate`, priority 60)

- Known limitations: Cases are assumed independent; clustering of cases is not modelled. Requires a baseline (`not_evaluated` with `precondition_unmet:no_baseline` otherwise). The engine trusts the persisted gate evidence after checking it against the pinned rules (method version, alpha, margins, metric set, scales, and status/p-value consistency); inconsistent evidence raises and produces no decision.

- Related tests: tests/policy/test_statistical_gate_engine.py

## `statistical_gate_configuration_invalid`

- Introduced in: 3.0.0

- Purpose: A gating metric that is not a release-critical metric of the evaluation plan, or that no evaluator in the plan produces, is a configuration gap that model validation cannot see. Also matches for every release-critical score metric (`is_score`) that is neither a gating metric nor listed in `statistical_gate.statistically_ungated_metrics` (owner decision D2), naming each one (`statistical_gate.metric_decided:<metric>`).

- Prevents: A gated policy that silently gates nothing, that waits forever for a metric the plan never measures, or that lets a release-critical score metric regress with no finding because `pass_rate_regression` and `statistical_metric_regression` are retired in 3.0.0.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: blocked (category `policy_configuration`, priority 85)

- Outcome in 4.0.0: blocked (category `policy_configuration`, priority 85)

- Known limitations: Metrics without an evaluator are reported by the release service in the gate evidence (`metrics_without_evaluator`). `statistically_ungated_metrics` may name only registered score metrics and must not overlap `gating_metrics`; the waived metrics are recorded in the finding metrics, in `all_requirements_satisfied`, in the decision details (`statistical_gate.statistically_ungated_metrics`) and in the hashed gate report configuration. A waiver for a metric the plan does not declare is accepted and recorded. Metrics without registered semantics are left to `metric_semantics_missing`. Non-score metrics such as `latency` need no decision.

- Related tests: tests/policy/test_statistical_gate_engine.py; tests/policy/test_statistical_gate_ungated_metrics.py; tests/release/test_statistical_gate_slice7.py

## `metric_comparison_unmeasurable`

- Introduced in: 3.0.0

- Purpose: A gating metric that cannot be compared with the baseline makes the decision inconclusive. Reason codes: `no_baseline` (owner decision 12), `no_gate_evidence`, `out_of_range_measurement`, and those recorded by the gate computation (`effective_pairs_below_minimum`, `scale_violation`, `no_estimate`, `judge_not_validated`, unpaired accounting and identity reasons).

- Prevents: Treating missing or untrustworthy paired evidence as acceptance.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: inconclusive (category `measurement_trust`, priority 97)

- Outcome in 4.0.0: inconclusive (category `measurement_trust`, priority 97)

- Known limitations: `measurement_out_of_range` (priority 95) is primary when both match. A first release has no baseline and is therefore inconclusive under a gated policy; it must be decided under an explicit ungated policy.

- Related tests: tests/policy/test_statistical_gate_engine.py

## `metric_noninferiority_not_shown`

- Introduced in: 3.0.0

- Purpose: A gating metric that is neither non-inferior nor a meaningful regression is UNDERPOWERED, and the decision is inconclusive. A binary metric is non-inferior only if the Newcombe lower bound is above minus the margin and Tango's score test rejects H0: difference <= minus the margin (decision D1); a continuous metric needs at least `min_pairs_continuous_noninferiority` pairs (amendment A4). Zero variance is UNDERPOWERED (amendment A5). Significant regressions at a zero margin are listed in `regression_detected_underpowered` and `regression_within_margin`.

- Prevents: Allowing a release because a test was too small to see a loss.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: inconclusive (category `statistical_evidence`, priority 135)

- Outcome in 4.0.0: inconclusive (category `statistical_evidence`, priority 135)

- Known limitations: At the recommended margin of 0.05 an unchanged binary metric needs roughly 200 to more than 400 paired cases to be shown non-inferior with probability 0.8 (see docs/reports/R10_phase2c_slice2b.md).

- Related tests: tests/policy/test_statistical_gate_engine.py; tests/statistics/test_paired_gate.py

## `dataset_not_fully_classified`

- Introduced in: 4.0.0

- Purpose: Under 4.0.0 every candidate case must be classified. The rule matches when any candidate dataset version has an unclassified case (`unclassified_cases_present`), when no case is classified, including an all-unclassified dataset (`no_classified_cases`), or when no classification evidence was supplied (`classification_evidence_missing`). It replaces the `mixed_classification_dataset` rule proposed in the plan (owner review R2).

- Prevents: A release decided on case outcomes while part of the dataset was never classified, so it could never have a risk or an outcome.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: —

- Outcome in 4.0.0: blocked (category `dataset_integrity`, priority 175)

- Known limitations: The counts come from the subject. The release service fills them from the classification of each selected dataset version at evidence-snapshot time (slice 2), and re-checks the persisted case outcome rows against them on decision entry.

- Related tests: tests/policy/test_decision_semantics_4_engine.py; tests/policy/test_decision_semantics_4_catalog.py

## `case_outcome_failed`

- Introduced in: 4.0.0

- Purpose: A HIGH-risk candidate case with the outcome FAIL blocks the release (`high_risk_case_failed`, decision B1). LOW and MEDIUM FAIL outcomes match no case rule. They are resolved, so they count towards coverage, and they are reported in `failed_cases_by_risk`.

- Prevents: Releasing over a trusted failure on a case that the dataset marks as high risk.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: —

- Outcome in 4.0.0: blocked (category `human_review`, priority 187)

- Known limitations: The rule trusts the derived outcome. Deriving it (`cases/outcomes.py`) is outside the engine.

- Related tests: tests/policy/test_decision_semantics_4_engine.py

## `case_review_required`

- Introduced in: 4.0.0

- Purpose: A HIGH-risk candidate case with the outcome REVIEW_REQUIRED sends the release to review (`case_review_required`, decision B2). A LOW or MEDIUM REVIEW_REQUIRED case is unresolved and counts only in coverage.

- Prevents: Allowing a release while a high-risk case awaits a human decision.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: —

- Outcome in 4.0.0: review (category `human_review`, priority 191)

- Known limitations: No reviewer workflow exists until Phase 4 (decision B5).

- Related tests: tests/policy/test_decision_semantics_4_engine.py

## `case_outcome_inconclusive`

- Introduced in: 4.0.0

- Purpose: A HIGH-risk candidate case that is INCONCLUSIVE (`unresolved_high_risk_case`), or a declared HIGH-risk case that has no outcome (`high_risk_case_outcome_missing`), makes the decision inconclusive (decision B2). LOW and MEDIUM unresolved cases count only in coverage.

- Prevents: Allowing a release while a high-risk case could not be decided, for example because a consulted judge is not validated (owner review R6).

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: —

- Outcome in 4.0.0: inconclusive (category `measurement_trust`, priority 192)

- Known limitations: While no judge record is VALIDATED, any HIGH-risk case that consults a judge is INCONCLUSIVE.

- Related tests: tests/policy/test_decision_semantics_4_engine.py

## `case_risk_coverage_insufficient`

- Introduced in: 4.0.0

- Purpose: For each risk level, coverage = resolved (PASS or FAIL) / declared classified cases of that level. The rule matches when an applicable level's coverage is below its configured minimum (`risk_coverage_below_minimum`). A level with 0 declared cases is recorded as `applicable: false` and is never below its minimum (owner review R3). The minima are `PolicyRules.case_outcomes.min_resolved_coverage_high`, `_medium` and `_low`. All three are required numbers in [0, 1], with no defaults.

- Prevents: Allowing a release when too few cases of a risk level were actually decided.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: —

- Outcome in 4.0.0: inconclusive (category `measurement_sufficiency`, priority 193)

- Known limitations: With `max_unpaired_fraction` 0.0, any missing measurement already makes a gated metric UNMEASURABLE, so minima below 1.0 only matter for ungated metrics (owner review R5). The numeric minima are decided at demo time.

- Related tests: tests/policy/test_decision_semantics_4_engine.py

## `run_evidence_incomplete`

- Introduced in: 5.0.0

- Purpose: A run of the candidate or the baseline is INCOMPLETE or CONTRADICTORY, or the subject holds no run evidence for a version.

- Prevents: Allowing a release on a run with a hole, where a forbidden step could be missing.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: —

- Outcome in 4.0.0: —

- Outcome in 5.0.0: inconclusive (category `evidence_integrity`, priority 55)

- Known limitations: A higher-precedence outcome can be the primary reason. The affected cases are in the decision details in any case.

- Related tests: tests/policy/test_decision_semantics_5.py

## `run_completeness_unknown`

- Introduced in: 5.0.0

- Purpose: Nothing proves that a run is complete: its mark is UNKNOWN, or it has none.

- Prevents: Allowing a release without a human when completeness cannot be shown.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: —

- Outcome in 4.0.0: —

- Outcome in 5.0.0: review (category `human_review`, priority 195)

- Known limitations: An agent that never reports its last number always ends here.

- Related tests: tests/policy/test_decision_semantics_5.py

## `profile_capability_unknown`

- Introduced in: 5.0.0

- Purpose: The stored profile of the candidate says UNKNOWN for `tools` or `retrieval`, or the candidate has no stored profile. Named tools count as `tools: YES`.

- Prevents: Allowing a release without a human when a check may be missing.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: —

- Outcome in 4.0.0: —

- Outcome in 5.0.0: review (category `human_review`, priority 196)

- Known limitations: UNKNOWN for `planning`, `memory`, `multi_turn` or `multi_agent` is only a limitation.

- Related tests: tests/policy/test_run_rules_combinations.py, tests/release/test_profile_comparison_release.py

## `profile_check_removed`

- Introduced in: 5.0.0

- Purpose: A check that the baseline profile selects is no longer selected by the candidate profile. The decision names the check.

- Prevents: A version that removes its own check through its profile and is allowed without a human.

- Outcome in 1.0.0: —

- Outcome in 2.0.0: —

- Outcome in 3.0.0: —

- Outcome in 4.0.0: —

- Outcome in 5.0.0: review (category `human_review`, priority 197)

- Known limitations: Without a stored profile for both versions the comparison is unknown and the rule does not match. A `tool_usage` check that is replaced by `expected_actions` counts as removed.

- Related tests: tests/policy/test_run_rules_combinations.py, tests/release/test_profile_comparison_release.py
