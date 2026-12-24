# Analysis layer audit (v1)

Date: 2026-12-21. Author: Claude (review in chat), recorded by the owner.
Method: read-only inspection of the local repository (no tests run). Label: INSPECTED ONLY.

This file is the historical record of the first audit, kept as written. Corrections and verification live in `docs/analysis_remediation_design.md`; this file is not edited.

## Summary

The analysis code is epistemically honest (limitations, insufficient_evidence statuses, no causal claims) but analytically shallow in the detection and analysis layers, and most of it is not reachable from any running process.

## 1. Statistical analysis (statistics/) — 7/10

Strengths
- Correct test choice: Mann-Whitney U for independent samples, Wilcoxon signed-rank for paired samples.
- Holm step-down implemented correctly (running maximum, adjusted >= raw).
- Strict decision: "regressed" requires significance after Holm, a CI excluding zero and a difference above the practical threshold.
- Explicit insufficient_evidence for constant scores, fewer than 5 observations, too few non-zero pairs.
- Directional rank-biserial effect size; seeded, order-canonical bootstrap.
- Every result carries source result ids and limitations.

Weaknesses
1. Binary metrics (exact_match 0/1) cannot be compared: the median of 0/1 data is usually 0 or 1, so the median-difference CI degenerates. The code states "pass-rate comparison is not supported". `wilson_interval` exists in `confidence.py` but is unused by the comparison.
2. Default design is `independent` although baseline and candidate run on the same cases.
3. Clustering not handled: if a case has more than one result, they are treated as independent.
4. Percentile bootstrap of the median with n = 5 has poor coverage.
5. `practical_significance_threshold = 0.0`.
6. No equivalence testing; "no_clear_difference" can be misread as "equal".
7. Not wired: only called from `orchestration/stages.py`.

## 2. Policy engine — engineering 9/10, statistics 4/10

Strengths: fail-closed, pinned policy hash, collect-all with precedence, versioned catalog, traceable findings, deployer semantics check.

Weaknesses
1. Live regression rule: `candidate_pass_rate < baseline_pass_rate - 0.0` blocks on one flipped case (noise-sensitive).
2. `min_total_cases = 5`.
3. `min_measurement_success_ratio = 1.0`: one provider error gives INCONCLUSIVE (fail-closed but brittle).
4. `statistical_metric_regression` never fires on the live path (no DifferentialAnalysis is created there).
5. Rules read from environment at import (`DEFAULT_RULES = rules_from_environment()`); API/worker env mismatch fails every job.
6. `engine.py` is about 1340 lines.

## 3. RCA (root_cause/) — honesty 8/10, power 4/10

Strengths: three conclusion levels (descriptive, associational, validated_causal; the last only with a controlled experiment or rollback test); context evidence never counted as causal; trusts upstream Holm; counter-evidence; fingerprints; sanitization.

Weaknesses
1. "strong" = at least two distinct sources; two sources fed by the same signal are not independent.
2. Effect size does not affect strength.
3. validated_causal cannot happen in practice: no workflow produces controlled experiments or rollback tests.
4. `analyzer.py` is about 1951 lines.
5. Not wired; the API is GET-only.

## 4. Relationship analyzer (analysis/) — 3/10

Strengths: everything is a `candidate`; must not control deployment; scoped; deterministic ids; honest limitations.

Weaknesses
1. Temporal: any two records within 300 s in the same run form a relationship (co-occurrence, not relation); pair count grows quadratically.
2. Repeated pattern: same signature in two runs; no base rate or null model.
3. Cumulative: three strictly increasing values = trend; happens by chance 1 in 6.
4. `dependency` is reserved, not implemented.
5. Nothing ever moves `candidate` to `validated`.
6. No caller outside `analysis/`.

## 5. Signals and detectors (monitoring/) — 4/10

- Anomaly: robust z-score with MAD (best of the set), 6/10.
- Drift: `abs(current - reference) > threshold` per feature; no test (chi-square, PSI, JS); no sample-size adjustment, 3/10.
- Pattern: only sequences consisting of one repeated tool, 3/10.
- Baseline store raises `NotImplementedError`.
- Signals use `uuid4()` and `datetime.now()`: same input gives a different id (no idempotency, no reproducibility).

## 6. Observability — 7/10

Strengths: job, lease, outbox and HTTP metrics; bounded labels; secret redaction in logs; correlation ids; optional OpenTelemetry with propagation; wired into the API.

Weaknesses
1. `EVALUATOR_ERRORS` labelled by evaluator only, not by `failure_kind`.
2. `POLICY_DECISIONS` labelled by outcome only, not by rule.
3. No judge-stability (canary) metric.

## Proposed order of fixes (v1)

1. Live gate (R7): paired design, binary metrics (Wilson / McNemar on pairs, cluster bootstrap), a real practical threshold, wire statistics into the live path.
2. Drift: a real test (PSI or chi-square) with sample size, and a baseline store.
3. Deterministic signal ids (hash of input instead of uuid4).
4. Metrics by failure_kind and rule_id.

RCA and relationship analysis should not be strengthened before their upstream inputs are trustworthy.
