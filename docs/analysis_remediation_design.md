# Analysis Layer — Statistical & Algorithmic Remediation Design

Status date: 2026-12-21. Type: design document (no implementation). Companion to `docs/analysis_audit.md` (v1, historical; not modified).

**Method.** Read-only inspection of the local repository: source, tests (names and selected bodies), configuration and documentation. No tests, migrations or workflows were run. Every code claim below is **INSPECTED ONLY**.

**Snapshot note.** R10 Phase 2a slice 2 was being implemented while this document was written (`metric_semantics.py`, `policy/engine.py`, `policy/rule_catalog.py`, `release/service.py` changed during the inspection; `docs/reports/R10_phase2a_slice2.md` appeared). Findings about those files describe the state at inspection time; re-check line numbers after slice 2 is accepted.

**Tags used throughout**

| Tag | Meaning |
|---|---|
| **[Verified]** | Observed in the current source, with file and symbol |
| **[Recommendation]** | Scientific recommendation (method choice) |
| **[Proposed change]** | Architectural or code change proposed here; not implemented |
| **[Assumption]** | Accepted without verification; stated so it can be challenged |
| **[Research]** | Open question or future research direction |

---

## 1. Executive summary

1. **The live release gate makes noise-driven decisions.** On the running path (API → worker → evaluators → policy), regression is detected by a point comparison of pass rates with tolerance 0.0 on as few as 5 cases [Verified: `policy/engine.py` `PolicyRules.regression_tolerance` default 0.0, `min_total_cases` default 5, rule at the `pass_rate_regression` check]. If the candidate is truly identical to the baseline, this rule blocks roughly 34–47% of releases by chance (section 4.6, example). This is the most important scientific defect in the platform.
2. **A competent statistics library exists but is unreachable from the live path.** `statistics/comparison.py` implements Mann-Whitney U, Wilcoxon signed-rank, Holm correction and bootstrap intervals with careful insufficient-evidence handling. Its only production caller is `orchestration/stages.py`, which belongs to a pipeline (`ChangeTrigger` → `SignalDrivenOrchestrator`) that nothing starts [Verified: no caller of `start_change_trigger_from_environment` or `register_change_trigger_factory` outside their module].
3. **The library cannot compare binary metrics and defaults to the wrong design.** Exact match produces 0/1 scores; the comparison estimates a median difference, which is 0 for most binary comparisons, so a real pass-rate regression can never be reported as "regressed" unless the median flips. The default design is independent although baseline and candidate share the same cases.
4. **Detection and analysis layers are heuristics without null models.** Drift is an absolute frequency delta; relationships are temporal co-occurrence within 300 s, "two runs share a signature" and "three increasing values". None is compared to what chance would produce.
5. **RCA is epistemically careful but counts sources instead of weighing evidence.** It correctly refuses causal claims without experiments, but "strong" means "two distinct sources", which can be the same data seen twice.
6. **Observability covers operations well and evaluation reliability poorly.** Failure kinds, rule-level decisions and judge stability are not observable.

**Recommended direction.** Make statistics a direct dependency of the live policy: a paired, case-level, non-inferiority design with explicit margins, uncertainty mapped to INCONCLUSIVE (never to ALLOWED), and family-wise control on blocking. Then fix drift and signal identity. Only after upstream evidence is trustworthy, strengthen RCA and relationship analysis.

Two findings of the v1 audit are corrected here (section 2.8): within-run pseudoreplication does not occur with current storage, and live-path base signals already have content-derived ids.

---

## 2. Verified audit findings

Each finding has a stable id. "Status vs v1" states whether the v1 audit claim is confirmed, partially confirmed or incorrect.

### 2.1 Statistical analysis

| ID | Finding | Evidence | Caller / path | Status vs v1 | Class |
|---|---|---|---|---|---|
| STAT-01 | Binary metrics have no valid comparison: exact_match scores are 0.0/1.0; the comparison estimates `median_difference` and requires a CI on it that excludes 0; Wilson interval is not used | `evaluation/evaluators/exact_match.py` (`score = 1.0 if passed else 0.0`); `statistics/comparison.py` `_collect_independent_evidence`, `_finalize` (`difference == 0.0` → no_clear_difference); `statistics/confidence.py` `wilson_interval` (no caller in comparison) | `stages.py` → `EvaluationRunComparisonService.compare_runs` | Confirmed | Statistical |
| STAT-02 | Independent design is the default although runs share cases | `ComparisonConfig.design = "independent"`; `stages.py:366` constructs `ComparisonConfig()` with defaults; the code itself appends `_INDEPENDENT_CASE_DEPENDENCE_LIMITATION` ("a paired design with matching case keys is preferred") | same | Confirmed | Statistical |
| STAT-03 | Clustering / pseudoreplication | Results are unique per `(evaluation_run_id, case_id, metric_name)` (upsert natural key in `EvaluationResultRepository`), so a run cannot hold two results for one case and metric. Clustering exists at other levels: several cases derived from one source document, claims nested in answers (R10), repeated judgments (R10 Experiment B, not stored as rows) | `storage/repositories.py` `upsert_many` conflict key | **Partially confirmed** (v1 claim "a case with more than one result" is incorrect for current storage; the risk is real at the case-group level) | Statistical / data model |
| STAT-04 | Percentile bootstrap of a median difference at n ≥ 5 | `statistics/bootstrap.py` `bootstrap_median_difference_interval` (percentile method, `MIN_BOOTSTRAP_RESAMPLES` floor); `min_observations_per_group = 5` | same | Confirmed | Statistical |
| STAT-05 | Practical significance threshold defaults to 0.0 | `ComparisonConfig.practical_significance_threshold = 0.0` | same | Confirmed | Statistical / configuration |
| STAT-06 | No equivalence or non-inferiority testing; non-significance is disclosed but not resolved | `_NON_SIGNIFICANCE_LIMITATION` text; no TOST code | same | Confirmed | Statistical |
| STAT-07 | Holm family uses an available-case policy (metrics without p-values do not count toward m) | `MultipleTestingFamily` docstring; limitation appended when it matters | same | New (disclosed in code; low severity) | Statistical |
| STAT-08 | Statistics not reachable from the live path | only `orchestration/stages.py` calls `compare_runs`; the change trigger is never started | — | Confirmed | Architectural |

Tests: `tests/statistics/` (bootstrap 11, Holm 9, matched-pairs rank-biserial 11, descriptive 4 tests); `tests/storage/test_evaluation_run_comparison.py` (47 tests, including paired design against an exact signed-rank reference and insufficient-evidence cases); `tests/orchestration/test_statistical_comparison.py` (5). They establish that the implemented tests are computed correctly and fail closed on degenerate input. They do not establish validity for binary metrics, coverage of the bootstrap at small n, or any live-path behavior. [Verified from test names; bodies of the 47 comparison tests were not all read.]

### 2.2 Policy engine

| ID | Finding | Evidence | Status vs v1 | Class |
|---|---|---|---|---|
| POL-01 | Pass-rate regression is a point comparison with tolerance 0.0 | `PolicyRules.regression_tolerance = 0.0`; check `candidate_pass_rate < baseline_pass_rate - rules.regression_tolerance` | Confirmed | Statistical |
| POL-02 | Release floor of 5 cases | `PolicyRules.min_total_cases = MIN_RELEASE_CASES` (5) | Confirmed | Statistical / configuration |
| POL-03 | `min_measurement_success_ratio = 1.0`: any single measurement failure prevents ALLOWED (now INCONCLUSIVE after Phase 2a) | `PolicyRules` field default | Confirmed; this is correct fail-closed behavior, the issue is operational brittleness, not safety | Operational |
| POL-04 | `statistical_metric_regression` cannot fire on the live path | rule reads persisted comparison evidence; no DifferentialAnalysis is produced on the live path | Confirmed | Architectural |
| POL-05 | Rules are read from the process environment at import | `DEFAULT_RULES = rules_from_environment()` in `policy/engine.py` | Confirmed (mitigated by R6 pinning, which detects but does not prevent mismatch) | Operational |
| POL-06 | Large single module | `policy/engine.py` ~1340 lines | Confirmed | Maintainability |

Strengths verified after Phase 2a: collect-all evaluation, explicit precedence, typed catalog with semantics versions, persisted findings, fail-closed consumers. Tests: `tests/policy/` and `tests/release/` suites, including precedence and shuffle-determinism tests.

### 2.3 RCA

| ID | Finding | Evidence | Status vs v1 | Class |
|---|---|---|---|---|
| RCA-01 | Hypothesis strength counts distinct sources (≥ 2 → strong) and ignores provenance overlap and effect size | `root_cause/analyzer.py` `_recompute_strength` | Confirmed | Algorithmic |
| RCA-02 | `validated_causal` requires a confirmed controlled experiment or rollback test; no producer of such validation exists in `src/` | `_conclusion`; grep for producers | Confirmed | Architectural |
| RCA-03 | Not wired; API is read-only (2 GET routes) | `api/rca.py`; callers only in `orchestration/stages.py` | Confirmed | Architectural |
| RCA-04 | Very large module | `analyzer.py` 1951 lines | Confirmed | Maintainability |

Verified strengths: three conclusion levels; context-only artifact types never count as causal support; the differential hypothesis trusts the persisted (Holm-adjusted) decision instead of re-testing; small samples cannot become "supported" from a p-value alone (`tests/contract/test_rca_engine.py::test_small_sample_does_not_become_supported_from_p_value_alone`).

### 2.4 Relationship analyzer

| ID | Finding | Evidence | Status vs v1 | Class |
|---|---|---|---|---|
| REL-01 | Temporal relationship = any two records within 300 s in the same scope; pairwise enumeration | `analysis/relationship_analyzer.py` `_find_temporal` (sorted, breaks when gap exceeds window) | Confirmed. Note: the early `break` bounds work to pairs inside the window, but within a dense window the count is still quadratic | Algorithmic |
| REL-02 | Repeated pattern = same `pattern_signature` in at least 2 distinct runs, no base rate | `_find_repeated_patterns` (`len(distinct_runs) < 2` → skip) | Confirmed | Statistical |
| REL-03 | Cumulative = at least 3 strictly increasing values | `_find_cumulative` | Confirmed | Statistical |
| REL-04 | No process assigns `validated`; `dependency` reserved | grep: `"validated"` only in the Literal | Confirmed | Architectural |
| REL-05 | No caller outside `analysis/` | grep | Confirmed | Architectural |

Tests: `tests/analysis/test_relationship_analyzer.py` (36), `..._phase1.py`, `tests/storage/test_relationship_analysis_service.py`. They pin the heuristics' boundaries (gap inclusion, scope isolation, cycles); they do not test spuriousness.

### 2.5 Signals and detectors

| ID | Finding | Evidence | Status vs v1 | Class |
|---|---|---|---|---|
| SIG-01 | Detector-produced signals use `uuid4()` ids and `datetime.now()` | 6 sites: `detectors/domain/{confidence,route,tool_usage}.py`, `detectors/strategies/{anomaly,drift,pattern}.py` | **Partially confirmed**: base signals projected on the live ingestion path are content-derived (`monitoring/observations/projector.py` uses SHA-256; `monitoring_integration.py` derives ids from `source:source_ref`) | Reproducibility |
| SIG-02 | Drift = per-feature absolute frequency delta against a threshold; no statistical test or uncertainty | `detectors/strategies/drift.py` `drifted_features`, `assess_drift` (only `absolute_delta` supported) | **Partially confirmed**: a sampling floor exists (`minimum_samples`, default 1 in `DetectorPolicy`), and when counts are absent it falls back to the number of feature keys as a proxy | Statistical |
| SIG-03 | Baseline store not implemented | `monitoring/baselines/__init__.py` raises `NotImplementedError` | Confirmed | Architectural |
| SIG-04 | Pattern detector only flags sequences made of a single repeated tool | `detectors/strategies/pattern.py` `is_repeated_sequence` (`len(set(sequence)) == 1`) | Confirmed | Algorithmic |
| SIG-05 | Anomaly detection offers robust z-score (median/MAD) | `detectors/strategies/anomaly.py` (`MAD_TO_SIGMA = 0.6745`) | Strength confirmed | — |

Tests: `tests/monitoring/test_detector_assessments.py` (11) pins insufficient data, baseline unavailable, sampling floor, robust z-score using MAD. Detectors are not invoked by any runtime.

### 2.6 Observability

| ID | Finding | Evidence | Status vs v1 | Class |
|---|---|---|---|---|
| OBS-01 | Evaluator errors labelled by evaluator name only, not by failure kind | `observability/metrics.py` `EVALUATOR_ERRORS` labels `("evaluator",)` | Confirmed | Operational |
| OBS-02 | Policy decisions labelled by outcome only | `POLICY_DECISIONS` labels `("decision",)`, bounded to 4 values + unknown | Confirmed | Operational |
| OBS-03 | `judge_calls_total` counts every evaluator invocation with only an `outcome` label, so LLM-judge calls cannot be separated from deterministic evaluators | `JUDGE_CALLS`, `record_judge_call` called from `evaluation/runner.py` for every evaluator | **New** | Operational |
| OBS-04 | No evaluator-stability or canary metric | absence | Confirmed | Reliability |

Verified strengths: job, lease, outbox, HTTP and event metrics; bounded label helper `_label`; secret and prompt redaction filter in `observability/logging.py`; correlation ids; optional OpenTelemetry with W3C propagation.

### 2.7 Not re-verified

- Bodies of most RCA contract tests (8 files) and observability tests (18 files): existence and names only.
- Runtime behavior of anything: no command was executed.

### 2.8 Corrections to the v1 audit

1. **STAT-03.** v1 said "if a case has more than one result, they are treated as independent". Storage enforces one result per run, case and metric, so this does not happen today. The clustering risk is real for case groups (shared source documents), claim-level labels and repeated judgments.
2. **SIG-01.** v1 said "signals use uuid4". True for detector signals; live ingestion base signals already use content-derived ids.
3. **SIG-02.** v1 said "no sample-size adjustment". A minimum-count floor exists (default 1), so the accurate statement is: the floor is a gate, not an uncertainty model.

---

## 3. Scientific foundations (the five ideas everything below rests on)

### 3.1 Estimand before estimator
An **estimand** is the quantity a decision is about, defined before any data are seen. For a release gate the natural estimand is

$$\Delta = \mathbb{E}[Y^{cand}_i - Y^{base}_i]$$

the expected per-case change in a metric $Y$ over the population of cases the dataset represents. For a binary metric this is the change in pass probability. An **estimator** (sample mean of differences, median difference, rank statistic) is chosen afterwards, because it must estimate *that* quantity. The current library estimates a **median** difference; for binary or coarse scores the median is a poor proxy for $\Delta$ (section 4.1).

### 3.2 The unit of analysis is the independent unit of replication
Statistical tests assume that observations are independent draws. In an evaluation, the independent unit is the **case** (or a group of cases that share a source). Repeated judgments of the same answer, claims inside one answer, or questions generated from one document are *not* independent. Treating them as independent inflates the effective sample size (pseudoreplication; Hurlbert 1984) and makes confidence intervals too narrow.

### 3.3 Two error types have different costs in a release gate
- **False ALLOW**: a real regression ships. Costly and sometimes irreversible.
- **False BLOCK**: a good release is stopped. Costly in time, recoverable.

A gate must control the first strictly and the second reasonably. The design in section 6 controls false ALLOW through a non-inferiority requirement that every critical metric must meet (intersection-union logic) and controls false BLOCK through family-wise error control on blocking claims.

### 3.4 Sampling variability is not optional
With $n$ binary cases and true pass rate $p$, the standard error of an observed pass rate is $\sqrt{p(1-p)/n}$. With $n = 20$, $p = 0.8$: SE ≈ 0.089. An observed drop of 5 points is less than one standard error. A decision rule that ignores this treats noise as signal.

### 3.5 Absence of evidence is not evidence of absence
A non-significant difference means the data cannot distinguish the versions at the chosen error rate; it does not show they are equivalent. Equivalence or non-inferiority must be **demonstrated** with an interval inside a pre-declared margin (Schuirmann 1987; Lakens 2017). This is the statistical form of the platform's existing rule that INCONCLUSIVE is never ALLOWED.

---

## 4. Deep technical remediation

Findings are grouped into remediation units; each unit follows the structure A (problem) → B (mathematics) → C (numerical example) → D (existing vs recommended) → E (solution).

### 4.1 Unit S1 — Paired design and binary metrics (STAT-01, STAT-02)

**A. Problem definition**
- Baseline and candidate are evaluated on the **same** dataset version (the comparison even refuses mismatched dataset versions by default). Each case therefore yields a *pair* $(Y^{base}_i, Y^{cand}_i)$. Case difficulty is shared by both members of a pair; an independent-samples test leaves that shared variance in the error term and loses power.
- Exact match (and any pass/fail metric) is binary. The library summarizes with medians; the median of a 0/1 sample is 1 when the pass rate exceeds 0.5 and 0 when below. Both versions typically have median 1, so `median_difference = 0` and `_finalize` returns `no_clear_difference` regardless of the p-value.
- Assumption violated: Mann-Whitney U assumes independent samples; the median-difference CI assumes a continuous distribution where the median moves with the distribution.
- Consequence: a real pass-rate regression on a binary metric is **unreportable** as `regressed` (false-negative by construction), and paired power is wasted on continuous metrics.

**B. Mathematical foundations**

*Paired binary data (McNemar 1947).* Cross-classify the $n$ cases:

| | candidate pass | candidate fail |
|---|---|---|
| **baseline pass** | $a$ | $b$ |
| **baseline fail** | $c$ | $d$ |

The pass-rate difference is $\hat\Delta = (a+c)/n - (a+b)/n = (c-b)/n$. Concordant cases ($a$, $d$) carry no information about the difference. Under $H_0: \Delta = 0$, each discordant case is equally likely to be $b$ or $c$, so conditional on $N = b + c$:

$$b \sim \text{Binomial}(N, 1/2)$$

- **Exact conditional test:** $p = 2\,P(X \le \min(b,c))$, $X\sim\text{Bin}(N,0.5)$ (capped at 1). Conservative.
- **Mid-p test:** subtract the point probability of the observed value: $p_{mid} = p_{exact} - \binom{N}{\min(b,c)}0.5^N$. Fagerland, Lydersen & Laake (2013) found mid-p and the asymptotic test outperform the exact conditional test in type-I error/power trade-off, and the mid-p never exceeded the nominal level in their 9,595 scenarios.
- **Asymptotic:** $\chi^2 = (b-c)^2/(b+c)$ with 1 df.

*Confidence interval for a paired difference.* The Wald form is

$$\hat\Delta \pm z\,\frac{\sqrt{(b+c) - (b-c)^2/n}}{n}$$

It behaves poorly when $b+c$ is small; Newcombe's (1998) hybrid score interval, built from Wilson intervals, is preferred in practice. Wilson's (1927) interval for one proportion inverts the score test and stays inside [0, 1].

*Why comparing two independent CIs misleads.* Two 95% intervals can overlap while the paired difference is clearly non-zero, because overlap ignores the covariance between paired measurements:

$$\operatorname{Var}(\hat p_c - \hat p_b) = \operatorname{Var}(\hat p_c) + \operatorname{Var}(\hat p_b) - 2\operatorname{Cov}(\hat p_c, \hat p_b)$$

Positive covariance (shared case difficulty) shrinks the variance of the difference.

*Continuous paired scores.* The paired estimand is $\mathbb{E}[D_i]$ with $D_i = Y^{cand}_i - Y^{base}_i$. Options:
- **Paired t / CLT interval on $\bar D$**: valid for moderate $n$ (roughly ≥ 30 non-degenerate differences), estimates the mean.
- **Wilcoxon signed-rank (1945)**: tests whether differences are symmetric about 0; under the symmetry assumption it targets the pseudo-median (Hodges-Lehmann). With many ties and zeros (coarse judge scores) the zero-handling convention (Wilcox vs Pratt) changes the answer.
- **Sign-flip permutation test**: under $H_0$ (exchangeability of the pair labels), each $D_i$ is equally likely to have either sign. Enumerate or sample the $2^n$ sign patterns of $\sum D_i$. Exact for any $n$, no distributional assumption beyond exchangeability, and it targets the mean.

**C. Numerical example (exact match, 100 cases)** [computed for this document]

Baseline passes 80/100, candidate passes 72/100. Paired table: $a=70$, $b=10$, $c=2$, $d=18$.

| Method | Result |
|---|---|
| Wilson 95% CI, baseline | [0.711, 0.867] |
| Wilson 95% CI, candidate | [0.625, 0.799] — **overlaps** baseline |
| Independent two-proportion z-test | z = 1.32, p = 0.185 |
| Mann-Whitney U on 0/1 (current independent design) | p = 0.187 |
| Medians | 1.0 and 1.0 → median difference 0 → current status `no_clear_difference` |
| McNemar asymptotic | χ² = 5.33, p = 0.021 |
| McNemar exact conditional | p = 0.039 |
| McNemar mid-p | p = 0.022 |
| Paired difference, Wald 95% CI | −0.080, [−0.146, −0.014] — **excludes 0** |

Interpretation: 10 cases broke and 2 were fixed. The paired analysis detects the regression; the independent analysis does not; the median-based decision cannot detect it at any sample size because the medians never move.

**D. Existing vs recommended**

| Dimension | Existing | Recommended |
|---|---|---|
| Statistical validity | Independent test on paired data; median estimand undefined in practice for binary data | Paired design; estimand = mean difference (pass-rate difference for binary) |
| Assumptions | Independence (violated), continuity for medians (violated for 0/1) | Exchangeability of pair labels (permutation) or binomial conditional model (McNemar) |
| Sample-size sensitivity | Loses shared-variance power; binary regressions undetectable | Power concentrates in discordant cases; reports $N=b+c$ so low information is visible |
| Reproducibility | Seeded bootstrap (good) | Exact or seeded Monte Carlo permutation; same seed rules |
| Computational cost | 5,000 bootstrap draws per metric in Python | McNemar O(n); permutation O(n·R) with R ≈ 10⁴, vectorized |
| Production suitability | Unsuitable for pass/fail gating | Suitable; matches how cases are actually generated |

**E. Recommended solution** [Proposed change]
1. **Design selection is automatic and explicit.** If both runs share a dataset version and every scored result has a `case_id`, use `paired` and record `design_reason = "shared_case_keys"`. Use `independent` only when pairing is impossible, and record why. Missing pairs (a case scored on one side only) are not silently dropped: count them, and if they exceed a pre-declared fraction, the comparison is `insufficient_evidence` (missingness can be informative).
2. **Estimator by metric type** (read from `metric_semantics`, extended with a `scale` field: `binary`, `bounded_continuous`, `unbounded`):
   - binary → McNemar mid-p for the test; Newcombe hybrid score interval for $\Delta$;
   - bounded continuous → sign-flip permutation test on $\bar D$ and a paired bootstrap (BCa or studentized, section 4.3) interval for $\mathbb{E}[D]$; Wilcoxon kept as a secondary robustness check with its symmetry assumption stated;
   - always report $\hat\Delta$, its interval, $n$ pairs, and for binary metrics $b$, $c$.
3. **Edge cases.** $b + c = 0$: the McNemar test has no discordant cases (report p = 1), but the Newcombe interval for $\Delta$ is still defined and narrows as $n$ grows, so non-inferiority can still be demonstrated; identical behavior on many cases is evidence, not absence of evidence. All paired differences exactly zero (continuous scores): there is no variation to estimate an interval from; report `insufficient_evidence` ("no variation in paired differences") unless the owner pre-registers that identical scores on at least N cases count as non-inferior.
4. **Failure handling.** Results with non-success measurement status are not scores: count them per side (`failure_kind_counts` from Phase 2a slice 2). If the failed cases differ between sides, the pairing set shrinks; report the effective $n$.
5. **Complexity.** McNemar O(n); permutation O(R·n); Newcombe O(1) after counts.
6. **Integration.** Keep `EvaluationRunComparisonService` as the single statistics entry point; add methods rather than new services. The output schema (`MetricComparison`) gains `estimand`, `design_reason`, `discordant_counts`, and `interval_target = "mean_difference"`; `method` gains `mcnemar_mid_p` and `sign_flip_permutation`. Persisted comparisons keep a version field so old rows remain interpretable.

**Why preferable.** It answers the question the gate asks (did the pass rate drop, by how much, with what uncertainty) using the information the experiment actually contains (pairs), with assumptions that hold by construction.

---

### 4.2 Unit S2 — Clustering and pseudoreplication (STAT-03)

**A. Problem definition**
Current storage prevents two results per run/case/metric, so the immediate risk is not duplicate rows. Clustering enters in three ways:
1. Cases generated from the same source (one document → several questions; one conversation → several turns). Their outcomes share causes.
2. R10 claim-level labels: claims are nested in answers.
3. R10 repeated judgments (K calls per item) if ever stored as separate observations.

Treating clustered observations as independent overstates information: intervals too narrow, p-values too small, false BLOCKs (or false ALLOWs under non-inferiority).

**B. Mathematical foundations**
For clusters of size $m$ with intra-class correlation $\rho$, the variance of a mean is inflated by the **design effect**

$$\text{DE} = 1 + (m-1)\rho, \qquad n_{eff} = n/\text{DE}$$

(Kish 1965). The fix is to resample or model at the level of the independent unit:
- **Cluster bootstrap**: resample whole clusters with replacement, recompute the statistic (Field & Welsh 2007; Cameron, Gelbach & Miller 2008 for the small-cluster behavior of cluster-robust inference).
- **Cluster-robust (sandwich) standard errors**: $\widehat{\operatorname{Var}}(\bar D) = \frac{1}{n^2}\sum_g \big(\sum_{i\in g}(D_i-\bar D)\big)^2$, unreliable with few clusters (< ~30–50).
- **Aggregate-then-test**: average within cluster, then test cluster means. Simple, valid, loses some efficiency with unequal cluster sizes.
- **Mixed models / GEE**: model random cluster effects; more assumptions, more power.

Miller (2024) applies exactly this reasoning to language-model evals: compute clustered standard errors when questions come in groups, and analyse question-level paired differences between models rather than comparing two summary scores.

**C. Numerical example**
40 cases × 5 repeated judgments = 200 binary observations, pass rate 0.7, $\rho = 0.6$.
- Naive SE = $\sqrt{0.7\cdot0.3/200}$ = 0.032.
- DE = 1 + 4·0.6 = 3.4; correct SE ≈ 0.032·√3.4 = 0.060; $n_{eff}$ ≈ 59, not 200.
A 7-point drop looks like > 2 SE naively (significant) and ≈ 1.2 SE correctly (not significant).

**D. Existing vs recommended**

| Dimension | Existing | Recommended |
|---|---|---|
| Statistical validity | Assumes case independence; no cluster concept | Declared cluster key; cluster-level resampling |
| Assumptions | i.i.d. cases | Clusters independent; within-cluster dependence arbitrary |
| Sample-size sensitivity | Silent overstatement when clusters exist | Reports number of clusters $G$; warns when $G$ < 30 |
| Reproducibility | n/a | Seeded cluster bootstrap |
| Cost | — | O(R·n) |
| Production suitability | Correct only if no clustering | Correct with or without clustering (G = n reduces to case level) |

**E. Recommended solution** [Proposed change]
1. Add an optional `cluster_id` to `EvaluationCase` metadata (dataset-authored, hashed with the dataset like other case metadata). Default: `cluster_id = case_id`.
2. Paired comparison computes per-cluster mean differences, then runs the sign-flip permutation and cluster bootstrap at cluster level. With all clusters of size 1, this reduces exactly to S1.
3. Report $G$, mean and max cluster size, and an estimated ICC; if $G$ < pre-registered minimum, status `insufficient_evidence`.
4. Repeated judgments (R10 Experiment B) are never stored as independent observations of the same case for gating; they are averaged or used only for stability metrics.
5. Edge cases: one giant cluster dominates (report the largest cluster's weight); clusters present on one side only (drop and report).

---

### 4.3 Unit S3 — Estimand choice and bootstrap reliability (STAT-04)

**A. Problem definition**
The library bootstraps a **median** difference with the **percentile** method from as few as 5 observations per group. For small $n$ the bootstrap distribution of a median is concentrated on a handful of sample values, so percentile intervals are coarse, can have coverage well below nominal, and are unstable under small data changes.

**B. Mathematical foundations**
- **Bootstrap principle (Efron 1979):** approximate the sampling distribution of $\hat\theta$ by the distribution of $\hat\theta^*$ under resampling from the empirical distribution $\hat F$. Validity is asymptotic and requires the statistic to be smooth in $F$.
- **Percentile interval:** $[\hat\theta^*_{(\alpha/2)}, \hat\theta^*_{(1-\alpha/2)}]$. First-order accurate; biased when the bootstrap distribution is skewed or biased.
- **BCa (Efron 1987):** adjusts percentiles with a bias correction $\hat z_0 = \Phi^{-1}(\#\{\hat\theta^*<\hat\theta\}/R)$ and an acceleration $\hat a$ (from jackknife), giving second-order accuracy for smooth statistics. Still unreliable for very small $n$.
- **Studentized (bootstrap-t):** bootstrap the pivot $(\hat\theta^*-\hat\theta)/\widehat{se}^*$; second-order accurate, needs a variance estimate per resample.
- **Medians are not smooth statistics**; their bootstrap is consistent but converges slowly and is lumpy for small or discrete samples (Davison & Hinkley 1997 discuss non-smooth statistics).
- **Discrete scores** (judge outputs with a few distinct values) make every statistic lumpy; intervals jump between sample values.

**C. Numerical example** [computed]
Five scores {0.2, 0.4, 0.6, 0.8, 1.0}. Over 20,000 bootstrap resamples the median takes only five values with probabilities ≈ 0.06, 0.26, 0.37, 0.26, 0.06. The 95% percentile interval is essentially [0.2, 1.0], i.e. the whole sample range; with a slightly different sample, the interval endpoints jump by 0.2. Nothing about this interval is "decision-grade".

**D. Existing vs recommended**

| Dimension | Existing | Recommended |
|---|---|---|
| Validity | Percentile CI for a non-smooth statistic at n ≥ 5 | Mean-difference estimand; exact permutation test for small n; BCa or studentized bootstrap for moderate n |
| Assumptions | Asymptotics hold at n = 5 (they do not) | Stated minimum n per method; exactness where possible |
| Sample-size sensitivity | Hidden | Minimum effective n (pairs or clusters) pre-registered, e.g. 30 for bootstrap intervals; below it, exact methods or `insufficient_evidence` |
| Reproducibility | Seeded (good) | Seeded; record method, R, seed |
| Cost | R = 5000 | Permutation exact for n ≤ 20 (2²⁰ ≈ 10⁶ patterns), Monte Carlo above |

**E. Recommended solution** [Recommendation]
- Primary estimand: **mean paired difference** (pass-rate difference for binary metrics). Report the median difference as a secondary robustness statistic.
- Inference by sample size (effective pairs or clusters $G$):
  - $G$ < minimum (pre-registered; [Assumption] 10 as an absolute floor): `insufficient_evidence`.
  - minimum ≤ $G$ ≤ 20: exact sign-flip permutation test and a test-inversion interval.
  - $G$ > 20: Monte Carlo permutation (R ≥ 10,000) for the test; BCa interval on the mean difference; studentized bootstrap where a per-resample SE is cheap.
- Always state the interval method in the result; never present a percentile interval from n < 20 as decision-grade.
- Validation strategy: simulation study in CI (section 7, STAT-04 tests) measuring empirical coverage at n ∈ {10, 20, 50, 100} for binary and coarse-score data; acceptance when coverage is within ±2 points of nominal.

---

### 4.4 Unit S4 — Practical significance, equivalence and non-inferiority (STAT-05, STAT-06)

**A. Problem definition**
With `practical_significance_threshold = 0.0`, any statistically detectable change, however small, counts as a regression or improvement. Conversely, a non-significant change is reported as `no_clear_difference`, which says nothing about whether the candidate is *good enough*. A release gate needs the second question answered: "is the candidate **not worse by more than an acceptable margin**?"

**B. Mathematical foundations**
- **Minimum practically important difference** $\delta > 0$: the smallest change that matters for the product, set per metric by the owner before data are seen.
- **Non-inferiority (one-sided):** $H_0: \Delta \le -\delta$ vs $H_1: \Delta > -\delta$. Reject $H_0$ (declare non-inferior) if the lower bound of a one-sided $(1-\alpha)$ interval exceeds $-\delta$.
- **Equivalence (TOST, Schuirmann 1987):** two one-sided tests, $H_{01}: \Delta \le -\delta$ and $H_{02}: \Delta \ge \delta$; equivalence when both are rejected, equivalently when the $(1-2\alpha)$ two-sided interval lies inside $(-\delta, \delta)$.
- For a release gate, non-inferiority is the right framing: improvements are welcome, so only the lower side matters.
- **Effect size**: report $\hat\Delta$ in metric units (pass-rate points) first; standardized effects (rank-biserial, Cohen's h) are secondary.

**C. Numerical example** [computed]
Margin $\delta$ = 0.03 (3 pass-rate points), α = 0.05 one-sided.
- 200 paired cases, $b = 9$, $c = 7$: $\hat\Delta$ = −0.010, 90% CI [−0.043, +0.023]. Lower bound < −0.03 → non-inferiority **not** shown; upper bound > −0.03 → meaningful regression **not** shown. Correct outcome: **INCONCLUSIVE** (underpowered), not ALLOWED and not BLOCKED.
- 1,000 paired cases with the same discordance rate ($b = 45$, $c = 35$): $\hat\Delta$ = −0.010, 90% CI ≈ [−0.025, +0.005]. Lower bound > −0.03 → **non-inferior → ALLOWED**, even though the point estimate is slightly negative.

The same observed difference leads to different, correct decisions because the uncertainty differs.

**D. Existing vs recommended**

| Dimension | Existing | Recommended |
|---|---|---|
| Validity | Significance only; threshold 0 | Margin-based non-inferiority; significance for blocking claims |
| Assumptions | — | δ is pre-registered and justified |
| Sample size | Large n flags trivial changes; small n hides real ones as "no clear difference" | Small n → INCONCLUSIVE; large n → trivial changes inside margin pass |
| Production suitability | Encourages noise-driven blocks and silent passes | Burden of proof on the candidate, consistent with fail-closed |

**E. Recommended solution** [Proposed change]
- Per-metric `non_inferiority_margin` in the policy (part of `PolicyRules`, therefore part of the pinned policy hash; a margin change is a new policy version, never an edit).
- Decision mapping in section 6. No default margin is invented: if a gating metric has no margin, the existing `metric_threshold_missing`-style configuration rule blocks, as it does today for missing thresholds.
- Data requirement: a power/sample-size calculation is reported with every decision: the minimum detectable effect at the achieved $n$ (Miller 2024 recommends power analysis before running evals).

---

### 4.5 Unit S5 — Multiple comparisons (STAT-07)

**A. Problem definition**
A release compares several metrics. Testing each at α inflates the chance that at least one shows a spurious regression (family-wise error). The library applies Holm, which is correct for controlling false BLOCKs; it counts only metrics with p-values toward the family (available-case), which is less conservative than counting planned hypotheses.

**B. Mathematical foundations**
- **FWER**: $P(\text{at least one false rejection})$. Bonferroni: test each at α/m. **Holm (1979)**: order p-values $p_{(1)}\le\dots\le p_{(m)}$, reject $H_{(k)}$ while $p_{(k)} \le \alpha/(m-k+1)$; uniformly more powerful than Bonferroni, no dependence assumptions.
- **FDR** (Benjamini & Hochberg 1995): controls the expected proportion of false rejections among rejections; appropriate for exploratory screening of many hypotheses, not for a small set of consequential decisions.
- **Intersection-union test (IUT)**: to conclude "all metrics are non-inferior", test each at level α with no correction; the overall test is level α (Berger 1982). This matters: requiring every metric to pass non-inferiority needs **no** multiplicity penalty, while claiming "some metric regressed" does.

**C. Numerical example** [computed]
Six metrics with raw p = (0.004, 0.011, 0.019, 0.030, 0.20, 0.60), α = 0.05.
- Holm adjusted: (0.024, 0.055, 0.076, 0.090, 0.40, 0.60) → 1 rejection.
- BH adjusted: (0.024, 0.033, 0.038, 0.045, 0.24, 0.60) → 4 rejections.
For blocking a release, Holm's single rejection is the defensible claim; BH's four would be appropriate for flagging metrics to investigate.

**E. Recommended solution** [Recommendation]
- Blocking claims ("metric X meaningfully regressed"): Holm across the gating metrics, counting **planned** hypotheses (metrics with insufficient evidence cannot pass anyway, because they produce INCONCLUSIVE under section 6; counting them keeps the error rate honest).
- Allowing ("all gating metrics non-inferior"): IUT, each metric at α, no correction.
- Exploratory analysis (drift features, relationship candidates, RCA screening): BH at a stated q.
- Optional gatekeeping: primary (safety-critical) metrics tested first; secondary metrics only if primaries pass (fixed-sequence procedure).

---

### 4.6 Unit P1 — The live gate (POL-01, POL-02, POL-04, STAT-08)

**A. Problem definition**
The live gate blocks when `candidate_pass_rate < baseline_pass_rate − 0.0` on a minimum of 5 cases. Assumption violated: observed pass rates equal true pass rates. Consequence: identical versions are blocked about as often as a coin flip comes up heads; the meaningful statistical rule (`statistical_metric_regression`) is unreachable.

**B. Mathematical foundations**
If both versions have the same true pass rate $p$ and outcomes are independent across versions, $P(\hat p_c < \hat p_b) = \frac{1}{2}(1 - P(\hat p_c = \hat p_b))$, which approaches 1/2 as $n$ grows. With paired, positively correlated outcomes the probability of ties increases, but any nonzero flip rate (e.g. judge nondeterminism, flaky tools) keeps the false-block probability large.

**C. Numerical example** [computed, independent outcomes, p = 0.8 for both]

| n cases | P(false BLOCK) with tolerance 0 |
|---|---|
| 5 | 0.34 |
| 20 | 0.42 |
| 100 | 0.47 |

Adding cases does not help: the rule has no notion of uncertainty, so more data only reduces ties.

**D. Existing vs recommended**

| Dimension | Existing | Recommended |
|---|---|---|
| Validity | Point comparison | Paired inference + non-inferiority margin |
| Sample size | Floor of 5, no power concept | Floor from power analysis per metric; INCONCLUSIVE when underpowered |
| Fail-closed | Yes (blocks) | Yes (INCONCLUSIVE or BLOCKED; never ALLOWED without demonstrated non-inferiority) |
| Explainability | One rule id | Findings carry estimand, interval, margin, n, discordant counts |

**E. Recommended solution** [Proposed change] — full framework in section 6:
1. The release service calls the comparison **in-process** on the live path after the completion barrier and before `decide()`, inside the same idempotent execution flow; the result is persisted as `DifferentialAnalysis` and referenced from the evidence bundle (it becomes part of the evidence hash).
2. `pass_rate_regression` is retired from gating in a new semantics version and kept as a descriptive finding; its gating role moves to the non-inferiority rules.
3. The floor `min_total_cases` stays as an integrity floor; statistical sufficiency is judged by the interval, not by a count.

### 4.7 Unit P2 — Operational policy issues (POL-03, POL-05, POL-06)

- **POL-03** [Recommendation]: keep `min_measurement_success_ratio = 1.0` semantics fail-closed, but add **bounded retries** for transient failure kinds (provider_error, timeout) before a measurement is final, recorded in the result. Do not lower the ratio to reduce INCONCLUSIVE; that would convert unmeasured cases into silent passes.
- **POL-05** [Proposed change]: load rules explicitly at composition time (entrypoint builds `PolicyRules` and passes it), not at import; the worker resolves rules from the pinned policy version of the execution, never from its own environment. R6 already detects mismatch; this removes the cause.
- **POL-06** [Recommendation]: split `engine.py` by responsibility (catalog/rules, finding evaluation, selection) only when touching it for P1; no standalone refactor.

---

### 4.8 Unit D1 — Drift detection (SIG-02, SIG-04)

**A. Problem definition**
`assess_drift` flags a feature when $|f_{cur} - f_{ref}| > \tau$, comparing observed frequencies. Observed frequencies are estimates; their noise depends on window size. A minimum-count gate exists but defaults to 1, and without counts it uses the number of feature keys as a proxy for sample size, which has no statistical meaning. Two opposite failures follow:
- **Small windows**: noise exceeds τ → false alarms.
- **Large windows**: a fixed τ ignores that tiny, real shifts are detectable but irrelevant, while the test cannot tell signal from noise at all.
The pattern detector only recognizes sequences that are entirely one tool, missing alternating loops (A, B, A, B) and long-range repetition.

**B. Mathematical foundations — which divergence for which data**

| Method | Data | Definition | Properties |
|---|---|---|---|
| Absolute delta | categorical frequencies | $|f_c - f_r|$ per category | No uncertainty; scale depends on category; multiple-testing across features ignored |
| Chi-square test of homogeneity (Pearson 1900) | categorical counts | $\chi^2 = \sum \frac{(O-E)^2}{E}$ on a 2 × k table | A test, not an effect size: with large n every tiny shift is significant; needs expected counts ≳ 5 (else Fisher exact / Monte Carlo) |
| PSI (population stability index) | binned categorical/continuous | $\sum_i (a_i - e_i)\ln(a_i/e_i)$ | Symmetric KL (Jeffreys) divergence on bins; zero bins need smoothing; 0.1 / 0.25 cut-offs are industry heuristics from credit scoring (Siddiqi 2006), not statistical thresholds |
| Jensen-Shannon divergence (Lin 1991) | distributions | $JS(P,Q)=\tfrac12 KL(P\|M)+\tfrac12 KL(Q\|M)$, $M=\tfrac{P+Q}{2}$ | Bounded [0, ln 2]; $\sqrt{JS}$ is a metric; defined with zeros |
| Kolmogorov-Smirnov (Kolmogorov 1933; Smirnov 1948) | continuous 1-D | $D = \sup_x |F_c(x) - F_r(x)|$ | Distribution-free for continuous data; most sensitive near the center, weak in the tails; invalid exact p-values with ties (discrete scores) |
| Wasserstein-1 | continuous 1-D | $\int |F_c(x) - F_r(x)|\,dx$ | Effect in original units (e.g. ms of latency); interpretable; needs a permutation test for p-values (Ramdas, García Trillos & Cuturi 2017) |

General principle: **separate detection (is there a difference beyond noise?) from magnitude (is it large enough to care?)**. Use a test or permutation p-value for the first and a bounded effect size (JS distance, Wasserstein in units, PSI) with a pre-declared practical threshold for the second; flag drift only when both hold. With many features, control FDR (BH). Rabanser, Günnemann & Lipton (2019) compare such two-sample tests for dataset shift and find simple univariate tests with multiple-testing correction a strong baseline.

**C. Numerical example** [computed]
1. *Small window false alarm.* Reference: tool "search" in 50% of 10,000 steps. Current window: 5 of 8 steps. Delta = 0.125 > τ = 0.10 → current code flags drift. Wilson 95% CI for 5/8 is [0.31, 0.86], containing 0.5; Fisher exact p = 0.73. No evidence of drift.
2. *Large window, trivial shift.* Category shares (0.40, 0.30, 0.20, 0.10) → (0.39, 0.30, 0.21, 0.10) with 1,000,000 observations per window: chi-square p ≈ 5 × 10⁻⁸⁰ (overwhelmingly "significant"), PSI ≈ 0.0007 (negligible). A test alone would page someone for nothing.
3. *Moderate real shift.* (0.40, 0.30, 0.20, 0.10) → (0.25, 0.30, 0.25, 0.20): PSI ≈ 0.151, JS ≈ 0.0186 nats (JS distance ≈ 0.136). Both a detectable and a meaningful change.

**D. Existing vs recommended**

| Dimension | Existing | Recommended |
|---|---|---|
| Validity | Threshold on a noisy estimate | Test (or permutation) + effect size, both required |
| Assumptions | None stated | Stated per method (continuity for KS, expected counts for χ²) |
| Sample size | Gate default 1; feature-count proxy | Minimum observations per window from a power target; no proxies |
| Multiple features | Each flagged independently | BH across features in one assessment |
| Reproducibility | Baseline not persisted | Versioned immutable baselines (below) |
| Cost | O(k) | O(k) for χ²/PSI/JS; O(n log n) KS; permutation O(R·n) |

**E. Recommended solution** [Proposed change]
- Categorical features (tool usage, routes, failure kinds): χ² homogeneity test (Fisher or Monte Carlo when expected counts are small) for detection; JS distance (or PSI with additive smoothing ε) for magnitude; flag when BH-adjusted p < q **and** magnitude > pre-declared threshold.
- Continuous features (latency, confidence, scores): KS for detection when values are continuous; permutation test on Wasserstein distance when ties are common; magnitude in units (Wasserstein, median shift).
- **Data-quality drift is monitored separately** from distribution drift: missing-field rate, schema-version mix, measurement failure kinds, out-of-range rows. A spike in `timeout` is an operations problem, not a behavior change, and must not be reported as behavior drift.
- Pattern detection: generalize to cycle detection on tool sequences (repeated n-grams, e.g. period-2 and period-3 loops) with a minimum repetition count, and compare loop rates between windows with the same detection + magnitude rule.

**Baseline storage architecture** [Proposed change]

| Element | Design |
|---|---|
| Identity | `baseline_id = sha256(canonical_json(definition))`, where `definition` = agent id, scope (system, version), feature spec and version, window [start, end), source query version, data fingerprint |
| Data fingerprint | sha256 over the sorted ids of contributing events (or over a canonical summary if raw ids are too many) |
| Content | Immutable summary: per-feature counts (categorical) or fixed-edge histograms / quantile sketches (continuous), with bin edges stored, plus n |
| Status | `active`, `superseded`, `expired`; transitions append-only, with reason and approver |
| Replacement policy | Never automatic after a drift alarm (that would absorb the drift — "baseline poisoning"). New baselines are created only from windows whose release decision was ALLOWED, and activated by explicit approval |
| Expiration | `valid_until` per baseline; an expired baseline yields `baseline_unavailable`, never a silent comparison |
| Reproducibility | Every drift assessment stores `baseline_id`, current-window fingerprint, method, thresholds, and detector version |
| Storage | One table for baseline definitions/status and one for summaries, following the existing append-only and content-hash patterns (R5/R6) |

---

### 4.9 Unit D2 — Deterministic signal identity (SIG-01)

**A. Problem definition**
Detector signals get `uuid4()` ids and `detected_at = now()`. Re-running a detector on the same input creates a new signal; consumers cannot deduplicate, reruns double-count, and RCA cannot cite a stable signal.

**B. Foundations**
- **Content addressing:** identity = hash of a canonical serialization of *what was detected from what input*: `sha256(canonical_json({detector, detector_version, policy_hash, signal_type, scope, input_fingerprint}))`. Same input + same detector + same policy → same id; any change → new id.
- **Identity vs occurrence:** `detected_at` (when we computed it) is metadata, not identity. The *observed window* or the *source events* define the occurrence.
- **Idempotency:** persist with insert-on-conflict-do-nothing (the pattern used by event ingestion) and verify payload equality on conflict (fail closed if the same id carries different content, as `evaluator_manifests` does).
- **Collisions:** SHA-256 accidental collisions are negligible; the real risk is *semantic* collision: two genuinely different occurrences hashing the same because the fingerprint omitted a distinguishing field.

**C. Example**
A latency anomaly is detected for agent A in window [10:00, 10:05). The detector runs twice (retry) → today: two signals, RCA sees "two sources". With content ids: one signal. The same anomaly pattern in window [10:05, 10:10) has a different window in its fingerprint → a different id, correctly a second occurrence. If the fingerprint omitted the window, the second occurrence would be wrongly merged into the first.

**E. Recommended solution** [Proposed change]
- Fingerprint must include: scope (agent, system, version, run or evaluation run), window bounds or the sorted contributing event ids, detector name and version, policy content hash, signal type.
- Canonical JSON: sorted keys, sorted sets, fixed float formatting, UTC timestamps, as already used for manifests and policies.
- Tests: rerun equality; distinct-window inequality; policy-change inequality; conflicting-payload refusal.
- Base signals on the ingestion path already follow this pattern; align detector signals with it.

---

### 4.10 Unit R1 — RCA evidence strength (RCA-01, RCA-02)

**A. Problem definition**
"Strong" = supporting evidence from ≥ 2 distinct source keys. Two detectors reading the same latency series, or a drift signal and a statistical comparison computed from the same evaluation results, are counted as independent confirmation. Effect size and evidence quality do not affect strength.

**B. Foundations**
- **Independence of evidence:** two pieces of evidence are confirmatory only to the extent their errors are independent. If both derive from the same raw data, the second adds little: think of the effective number of independent sources, analogous to $n_{eff}$ in section 4.2.
- **Evidence hierarchy:** descriptive (something was observed) < associational (co-variation, ideally with temporal precedence: cause before effect) < interventional (a controlled change produces the effect). Only intervention identifies causation without strong untestable assumptions (Pearl 2009; Hernán & Robins 2020). Hill's (1965) considerations (strength, consistency, temporality, dose-response) are guidance for associational evidence, not proof.
- **Confounding in releases:** one agent version often changes several things at once (model, prompt, tool config). An association between "version changed" and "metric dropped" cannot single out which change caused it. Identification requires varying one factor at a time.
- **Rollback as an experiment:** reverting one suspected change while holding everything else fixed (same dataset version, same evaluator manifest set) and observing recovery with a paired comparison is an intervention, $do(X = x_{old})$.

**C. Example**
Hypothesis "new prompt caused groundedness drop". Evidence: (1) statistical comparison says groundedness regressed; (2) a confidence-drop signal from the same run's judge scores. Today: two distinct sources → `strong`. Both derive from the same judge outputs, so they are one source. Meanwhile, the version also changed the retrieval top-k: a confounder. A rollback of only the prompt, re-run on the frozen dataset with the same evaluator manifests, recovering groundedness by Δ = +0.06 [0.03, 0.09], would be real causal evidence for the prompt; no recovery would be counter-evidence.

**E. Recommended solution** [Proposed change]
1. **Provenance graph:** each evidence reference records its root data lineage (evaluation result ids, event ids, comparison id). Evidence items sharing lineage are merged into one *independent source*; strength counts connected components, not source keys.
2. **Evidence strength model** (ordinal, explainable — no opaque score):

| Level | Requirement |
|---|---|
| descriptive | observation only |
| associational-weak | one independent source, or effect inside the practical margin |
| associational-moderate | ≥ 1 independent source with effect beyond the margin and CI excluding 0, temporal precedence established |
| associational-strong | ≥ 2 independent sources (provenance-disjoint) consistent in direction, no unrefuted counter-evidence |
| causal (validated) | intervention (rollback or controlled A/B on frozen inputs) with paired CI excluding 0 in the predicted direction |

3. **Confounder disclosure:** RCA reads the change analysis for the version; if multiple factors changed, conclusions above associational must name them and state non-identifiability.
4. **Rollback/experiment workflow:** a request to re-run an evaluation with one factor reverted is an ordinary plan execution with a reverted artifact; its comparison becomes validation evidence attached to the hypothesis. Human approval decides whether to run it (cost, risk).
5. Precondition: do not implement 1–4 before the statistics (S1–S5) and signal identity (D2) are fixed; RCA quality is bounded by its inputs.

---

### 4.11 Unit R2 — Relationship analysis (REL-01 … REL-05)

**A. Problem definition**
Every co-occurrence within 300 s becomes a relationship candidate, every signature seen in two runs becomes a pattern, and three increasing values become a trend. None is compared with what chance produces, and none can become validated.

**B. Foundations**
- **Base rates and null models:** in a busy run, many events co-occur within any window. The relevant question is whether B follows A **more often than expected** if timing were unrelated. A null model generates that expectation, e.g. by permuting event times within the run (or circularly shifting one event type's time series) and recounting.
- **Enrichment tests:** for patterns, compare how often a signature occurs in failing vs passing runs (2 × 2 table → Fisher exact; odds ratio with CI).
- **Trend tests:** Mann-Kendall (1945/1975) tests monotonic trend using the signs of all pairwise differences, with Sen's slope as the magnitude; for $k$ independent series of 3 i.i.d. continuous points, the probability of strict increase is $1/3! = 1/6$.
- **FDR:** with hundreds of candidate pairs per run, control BH q.
- **Complexity:** count *type-level* pairs (event type A → type B within w) using a sliding window over the time-sorted stream: O(n log n) for sorting plus O(n + output) scanning, with per-type aggregation instead of materializing instance pairs.

**C. Examples** [computed]
- 200 records in one dense window → 19,900 instance pairs, all `temporal` candidates.
- 30 metric series with 3 points each: expected spurious "cumulative" trends = 5, probability of at least one ≈ 0.996.

**E. Recommended solution — relationship validation workflow** [Proposed change]

| Stage | Rule |
|---|---|
| candidate | generated at type level (A → B within w), counts per run |
| statistically supported | observed count exceeds the permutation null (p computed with R ≥ 1,000 permutations), BH-adjusted across candidates at q = 0.1; minimum support (e.g. ≥ 5 occurrences) |
| replicated | supported again in a held-out time window or different runs (no reuse of the discovery data) |
| validated | replicated + reviewed by a human, or confirmed by an intervention |
| rejected | failed replication or review; kept with reason |

- Patterns: enrichment test in failing vs passing runs instead of "≥ 2 runs".
- Trends: Mann-Kendall with n ≥ 8 (pre-registered) and Sen's slope; strict monotonicity rule removed.
- `dependency` stays reserved until evidence records carry explicit dependency references (traces with parent spans already give `execution_parent`, which is direct and should stay).
- Relationships never feed deployment; they feed RCA as context or hypotheses only.

---

### 4.12 Unit O1 — Observability for evaluation reliability (OBS-01 … OBS-04)

**A. Problem definition**
Operators can see that evaluators error, not why; that decisions are INCONCLUSIVE, not which rule causes it; that "judge calls" happen, not whether the LLM judge is stable or drifting.

**E. Recommended solution** [Proposed change], respecting bounded labels and privacy:

| Metric | Labels (all bounded) | Purpose |
|---|---|---|
| `evaluator_errors_total` | `metric` (≤ 7), `failure_kind` (5 + missing + unknown) | Separate provider outages from invalid outputs |
| `evaluator_invocations_total` / duration | `metric`, `engine_kind` (deterministic / llm_judge / embedding), `outcome` | Replace the ambiguous `judge_calls_total` |
| `policy_decisions_total` | `decision` (4 + unknown), `primary_rule` (catalog size, ~25), `category` | Why decisions happen |
| `measurement_out_of_range_rows_total` | `metric` | Instrument misbehavior (Phase 2a slice 2) |
| `canary_agreement` (gauge) | `metric`, `manifest_short` limited to the currently active manifests | Judge stability |
| `canary_flip_rate` (gauge) | `metric` | Same input, same manifest, different output → provider drift |

- Never use case ids, agent ids, tenant ids or free text as labels; put them in logs (already redacted) or traces.
- Canary job: a frozen labelled set re-judged on a schedule with the active manifests; agreement and flip rate monitored with CUSUM (Page 1954) or Shewhart limits; alarms open an investigation, never change policy automatically. This is R10 Pillar G.

---

## 5. Architectural integration

Principle: no new services. The live path stays API → worker → release service; statistics becomes an in-process library dependency of the release service. Monitoring, RCA and relationship analysis stay offline consumers of persisted evidence until their inputs are trustworthy.

### 5.1 Component architecture

```mermaid
flowchart TD
    subgraph Live["Live release path (deterministic, fail-closed)"]
        API[API trigger] --> W[Evaluation worker]
        W --> RS[Release service]
        RS --> EX[Plan executor + evaluators]
        EX --> RES[(evaluation_results)]
        RS --> CMP[Statistics: paired comparison]
        CMP --> DA[(differential_analyses)]
        RS --> EB[Evidence bundle + hash]
        EB --> PE[Policy engine]
        DA --> PE
        REG[(R10 validation registry)] --> PE
        PE --> DEC[(policy_decisions + outbox)]
        DEC --> DEP[Deployer]
    end
    subgraph Offline["Offline analysis (advisory only)"]
        ING[Kafka ingestion] --> SIG[(signals, content ids)]
        BL[(Versioned baselines)] --> DRF[Drift / anomaly detectors]
        SIG --> DRF
        DRF --> SIG
        SIG --> REL[Relationship analysis]
        DA --> RCA[RCA]
        SIG --> RCA
        REL --> RCA
        RCA --> HR[Human review]
    end
    CAN[Canary re-judging job] --> OBS[Observability metrics]
    PE --> OBS
    EX --> OBS
```

Rules:
- **Calls allowed:** release service → statistics; policy → persisted comparisons and registry (never evaluator internals); RCA → persisted comparisons, signals, relationships.
- **Must stay independent:** case classification never reads evaluator output; evaluators never read policy or risk labels; offline analysis never writes policy decisions.
- **Deterministic (mandatory):** comparison (seeded), evidence bundle hash, policy decision, signal ids, baseline ids.
- **Requires validation before use in decisions:** evaluator outputs (R10 registry), drift alarms (before they trigger re-evaluation), relationships, RCA conclusions above associational.
- **Human review:** INCONCLUSIVE escalations the owner wants to override (via R8, recorded), baseline activation, causal RCA conclusions, relationship validation.

### 5.2 Data flow

```mermaid
flowchart LR
    A[Agent version registered] --> P[Plan: datasets, metrics, margins pinned]
    P --> R[Runs: baseline and candidate on the same dataset version]
    R --> M[Measurements with manifest hash and failure kind]
    M --> C[Paired comparison per metric: estimand, interval, n, discordance]
    C --> B[Evidence bundle]
    B --> D{Policy decision}
    D -->|ALLOWED| X[Deploy]
    D -->|BLOCKED / INCONCLUSIVE / REVIEW| H[Stop or human review]
    C --> RC[RCA input]
```

### 5.3 Evaluation lifecycle

```mermaid
stateDiagram-v2
    [*] --> Planned
    Planned --> Running: worker claims job (lease + fencing)
    Running --> Measured: all cases attempted (bounded retries for transient failures)
    Measured --> Compared: paired statistics computed and persisted
    Compared --> Decided: policy evaluated on pinned rules
    Decided --> [*]
    Running --> Failed: execution error
    Failed --> Running: resume with same evaluator-set hash only
```

### 5.4 Statistical decision lifecycle

```mermaid
flowchart TD
    S[Per gating metric] --> T{Measurement trusted? R10 registry, out-of-range, failure ratio}
    T -->|no| INC1[metric: UNMEASURABLE]
    T -->|yes| N{Effective pairs or clusters >= minimum?}
    N -->|no| INC1
    N -->|yes| CI[Paired interval for Delta]
    CI --> NI{Lower bound > -delta?}
    NI -->|yes| OK[metric: NON_INFERIOR]
    NI -->|no| RG{Regression beyond margin, Holm-adjusted?}
    RG -->|yes| BAD[metric: MEANINGFUL_REGRESSION]
    RG -->|no| INC2[metric: UNDERPOWERED]
    OK --> AGG[Aggregate across metrics]
    BAD --> AGG
    INC1 --> AGG
    INC2 --> AGG
    AGG --> OUT{BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED}
```

### 5.5 Evidence lifecycle

```mermaid
stateDiagram-v2
    [*] --> Observed: measurement, signal or comparison persisted (content id)
    Observed --> Descriptive
    Descriptive --> Associational: effect beyond margin, CI excludes 0, temporal precedence
    Associational --> Associational: provenance-disjoint confirmation raises strength
    Associational --> Causal: intervention (rollback / controlled A-B) confirms
    Associational --> Refuted: counter-evidence or failed replication
    Causal --> [*]
    Refuted --> [*]
```

### 5.6 Baseline lifecycle

```mermaid
stateDiagram-v2
    [*] --> Proposed: window from an ALLOWED release
    Proposed --> Active: explicit approval (recorded)
    Active --> Superseded: new baseline activated
    Active --> Expired: valid_until passed
    Superseded --> [*]
    Expired --> [*]
    note right of Active: never replaced automatically after a drift alarm
```

### 5.7 Relationship validation lifecycle

```mermaid
stateDiagram-v2
    [*] --> Candidate: type-level co-occurrence counted
    Candidate --> Supported: beats permutation null, BH q, min support
    Candidate --> Rejected: below null
    Supported --> Replicated: holds in held-out window
    Supported --> Rejected: fails replication
    Replicated --> Validated: human review or intervention
    Validated --> [*]
    Rejected --> [*]
```

---

## 6. Statistical decision framework

### 6.1 Per-metric status
For each gating metric $m$ with pre-registered margin $\delta_m > 0$ and one-sided level α, compute the paired interval for $\Delta_m$ (lower bound $L_m$ and upper bound $U_m$ of the two-sided $1-2\alpha$ interval):

| Status | Condition | Meaning |
|---|---|---|
| UNMEASURABLE | measurement not trusted (R10 registry, out-of-range, failure ratio) or effective n below minimum | We could not measure |
| NON_INFERIOR | $L_m > -\delta_m$ | Candidate is not worse by more than the margin (demonstrated) |
| MEANINGFUL_REGRESSION | one-sided test of $H_0: \Delta_m \ge -\delta_m$ rejected after Holm across gating metrics | Candidate is worse by more than the margin (demonstrated) |
| UNDERPOWERED | neither of the above | Data cannot decide |

A significant regression smaller than the margin is NON_INFERIOR by definition and is recorded as a finding ("regression within margin"), so it stays visible.

### 6.2 Execution outcome (extends the Phase 2a precedence)

| Outcome | Condition |
|---|---|
| **BLOCKED** | any integrity/configuration violation (existing rules), any trusted absolute-threshold failure (existing), or any gating metric MEANINGFUL_REGRESSION |
| **REVIEW** | existing review conditions |
| **INCONCLUSIVE** | any gating metric UNMEASURABLE or UNDERPOWERED |
| **ALLOWED** (PASSED) | every gating metric NON_INFERIOR (intersection-union test) and none of the above |

Uncertainty never moves a decision toward ALLOWED: it moves it to INCONCLUSIVE. Evidence of a meaningful regression moves it to BLOCKED. This keeps every existing safety guarantee and removes noise-driven blocks.

### 6.3 Pseudocode (design, not implementation)

```text
for metric in gating_metrics:
    pairs = paired_results(baseline_run, candidate_run, metric, cluster_key)
    if not trusted(metric) or effective_n(pairs) < min_n[metric]:
        status[metric] = UNMEASURABLE; continue
    est = estimate(pairs, scale_of(metric))          # McNemar/Newcombe or permutation/BCa
    p_reg[metric] = one_sided_p(est, H0: delta >= -margin[metric])
    status[metric] = NON_INFERIOR if est.lower > -margin[metric] else PENDING
holm = holm_adjust(p_reg over gating metrics, planned family)
for metric with status PENDING:
    status[metric] = MEANINGFUL_REGRESSION if holm[metric] < alpha else UNDERPOWERED
findings = one finding per metric with estimand, interval, n, discordance, margin, method
outcome = precedence(existing_findings + findings)
```

### 6.4 Configuration and versioning
- New `PolicyRules` fields (margins, α, minimum effective n, cluster key policy) create **new** policy versions with new content hashes; pinned old versions are untouched (R6).
- New rule ids (e.g. `metric_meaningful_regression`, `metric_noninferiority_not_shown`, `metric_unmeasurable`) and the retirement of `pass_rate_regression` from gating require a **new decision semantics version** (e.g. 3.0.0), with both mappings kept in the catalog and a changelog entry.
- The comparison result (estimand, method, interval, seed, n) is part of the evidence bundle and therefore of the bundle hash: the decision stays reproducible.

### 6.5 Explainability
Every decision persists, per gating metric: margin, estimate, interval, method, n pairs/clusters, discordant counts (binary), Holm-adjusted p for the blocking claim, and the status in 6.1. A reviewer can reconstruct "why INCONCLUSIVE" as "groundedness: Δ = −0.010, 90% CI [−0.043, 0.023], margin 0.03, n = 200 pairs: underpowered; minimum detectable effect at this n ≈ 0.05".

---

## 7. Remediation roadmap

### 7.1 Findings table

| ID | Severity | Scientific impact | Recommended fix | Depends on | Required tests | Acceptance criteria | Risks | Complexity |
|---|---|---|---|---|---|---|---|---|
| POL-01 | Critical | Releases blocked by noise (≈ 34–47% when nothing changed) | Non-inferiority gate (section 6) | STAT-01/02/04/06, STAT-08 | Simulation: false-block rate at Δ = 0 ≤ α; detection rate at Δ = −2δ ≥ 80% at planned n | Simulated error rates within tolerance; decisions carry intervals | More INCONCLUSIVE until datasets grow | High |
| STAT-08 / POL-04 | Critical | Statistics cannot influence any decision | Call comparison in-process on the live path; persist; include in bundle hash | — | Integration: live execution persists a comparison referenced by the decision | Every new decision references a comparison id | Execution time increases | Medium |
| STAT-01 | High | Binary regressions undetectable | McNemar mid-p + Newcombe interval; metric `scale` in semantics | STAT-02 | Reference values (e.g. b = 10, c = 2 → mid-p 0.0225); Newcombe against published examples | Exact match regression in section 4.1 example reported as regression | None significant | Medium |
| STAT-02 | High | Lost power; mis-specified test | Automatic paired design when case keys match | — | Design-selection tests; missing-pair accounting | Paired used whenever possible, reason recorded | Missing pairs reduce n | Low |
| STAT-06 / STAT-05 | High | "No difference" misread as "fine"; trivial changes block | Per-metric margins; TOST/non-inferiority | STAT-01/02 | Interval-inside-margin cases; margin-missing blocks | No default margin; decisions cite margin | Owner must choose margins | Medium |
| STAT-04 | Medium | Unreliable intervals at small n | Mean estimand; exact permutation for small n; BCa above | STAT-02 | Coverage simulation at n = 10/20/50/100 | Empirical coverage within ±2 points | Slower computation | Medium |
| STAT-03 | Medium | Overconfident intervals for clustered cases | `cluster_id` metadata; cluster bootstrap / cluster-level permutation | STAT-02 | DE simulation; G-floor tests | SE matches simulation with ρ > 0 | Datasets need authoring | Medium |
| STAT-07 | Low | Slightly liberal FWER | Holm over planned gating hypotheses; IUT for allowing | P1 | Family tests | Documented families | None | Low |
| POL-05 | Medium | API/worker mismatch fails jobs | Rules from pinned policy at composition, not import | — | Composition tests with divergent env | Worker never reads policy env for pinned executions | Startup wiring | Low |
| POL-03 | Low | INCONCLUSIVE from transient errors | Bounded retries for transient kinds | — | Retry tests per failure kind | Retries recorded; never converted to pass | Cost, latency | Low |
| SIG-01 | Medium | Duplicate signals; unstable RCA input | Content-addressed detector signal ids | — | Rerun equality, window inequality, payload conflict | Same input → same id | Semantic collisions if fingerprint incomplete | Low |
| SIG-03 | High (for drift) | Drift cannot run reproducibly | Versioned immutable baselines | SIG-01 | Baseline hash, status transitions, expiry | Every assessment cites baseline id | Storage growth | Medium |
| SIG-02 | Medium | False drift alarms / missed drift | Test + magnitude, BH across features, data-quality drift separate | SIG-03 | Small-window and large-n examples from 4.8 | Examples produce documented outcomes | Thresholds need tuning | Medium |
| SIG-04 | Low | Loops missed | n-gram cycle detection | SIG-01 | Period-2/3 loop fixtures | Loops flagged with counts | — | Low |
| OBS-01/02/03 | Medium | Cannot diagnose reliability | Bounded labels: failure_kind, primary_rule, engine_kind | — | Label-cardinality tests | Dashboards can separate causes | Cardinality if misused | Low |
| OBS-04 | Medium | Judge drift invisible | Canary job + SPC | R10 Phase 5 canary set | SPC unit tests; canary fixture | Alarm on injected drift in simulation | Provider cost | Medium |
| RCA-01 | Medium | Overstated confidence | Provenance graph; ordinal evidence model | STAT-*, SIG-01 | Shared-lineage merge tests | Two derived sources count as one | Model complexity | Medium |
| RCA-02 | Medium | Causal level unreachable | Rollback / controlled re-run workflow | P1, R8 review | Intervention fixture | Validated only with paired CI from intervention | Cost of reruns | High |
| RCA-03 | Low (until upstream fixed) | Not used | Wire after above | RCA-01/02 | — | — | — | Medium |
| REL-01…05 | Low (until upstream fixed) | Spurious associations | Type-level counting, permutation null, BH, replication, review | SIG-01, SIG-03 | Null-model and replication tests | Spurious rate on shuffled data ≈ q | Compute cost | High |

### 7.2 Priority by dependency

1. **Immediate corrections** (independent, low risk): OBS-01/02/03, POL-05, SIG-01, documentation of metric scales.
2. **Foundational changes**: STAT-08/POL-04 (statistics on the live path), STAT-02 → STAT-01 → STAT-04 → STAT-03, then STAT-06/05 with margins and POL-01 as a new semantics version; SIG-03 baseline store.
3. **Statistical improvements**: SIG-02 drift, SIG-04 patterns, OBS-04 canary (with R10 Pillar G), STAT-07 refinements.
4. **Future research**: RCA-01/02/03, REL-*, mixed models, sequential testing.

RCA and relationship work stays in tier 4 on purpose: their outputs can only be as trustworthy as the comparisons and signals they consume.

Relation to R10: a gating metric whose evaluator manifest is not validated for the case stratum is UNMEASURABLE (R10 core rule), so the decision framework in section 6 composes with R10 Phase 3 rather than replacing it.

---

## 8. Educational reference

### 8.1 Method cards
Each card answers: (1) problem solved, (2) why invented, (3) assumptions, (4) intuition, (5) formula meaning, (6) use when, (7) avoid when, (8) common mistakes.

**Wilson score interval (Wilson 1927)**
1. CI for one proportion. 2. The Wald interval $\hat p \pm z\sqrt{\hat p(1-\hat p)/n}$ collapses at 0 or 1 and undercovers. 3. Independent Bernoulli trials. 4. Find all $p$ for which the observed $\hat p$ would not be surprising. 5. Inverts the score test; centre shrinks toward 1/2 by $z^2/2n$. 6. Pass rate of one version. 7. Comparing two paired versions (use a paired interval). 8. Judging a difference by whether two Wilson intervals overlap.

**McNemar test (McNemar 1947; mid-p: Fagerland et al. 2013)**
1. Compare two proportions measured on the same units. 2. Paired yes/no data broke independent two-proportion tests. 3. Independent pairs; binary outcome. 4. Only cases that changed carry information; without an effect, changes go each way with probability 1/2. 5. $b \sim \text{Bin}(b+c, 1/2)$ under $H_0$. 6. Exact-match or pass/fail regressions on the same dataset. 7. Independent samples; clustered cases (use cluster-level methods). 8. Using the exact conditional test reflexively (conservative); ignoring that it says nothing about magnitude.

**Paired mean difference and the CLT**
1. Estimate the expected per-case change. 2. Classical inference on means. 3. Independent pairs; finite variance; moderate n. 4. Differences remove shared case difficulty. 5. $\bar D \pm t\,s_D/\sqrt{n}$. 6. Continuous or bounded scores with n ≳ 30 pairs. 7. Very small n with skewed differences. 8. Using an independent-samples test on paired data.

**Wilcoxon signed-rank (Wilcoxon 1945)**
1. Paired location test without normality. 2. Robustness to outliers. 3. Independent pairs; differences symmetric about their centre. 4. Large positive differences should outrank large negative ones if the candidate is better. 5. Sum of ranks of positive differences. 6. Continuous paired scores, robustness check. 7. Many ties/zeros (coarse judge scores); asymmetric differences when the mean is the target. 8. Reading it as a test of medians or means; forgetting zero-handling conventions change results.

**Mann-Whitney U (Mann & Whitney 1947)**
1. Compare two independent samples without normality. 2. Rank-based alternative to the t-test. 3. Independent observations within and between groups. 4. Is a random candidate score likely to exceed a random baseline score? 5. $U$ counts pairwise wins; tests $P(X>Y)+\tfrac12P(X=Y)=\tfrac12$. 6. Truly independent groups (different datasets). 7. Paired data; binary data where a proportion test is clearer. 8. Calling it a "test of medians".

**Sign-flip permutation test (Fisher 1935; Pitman 1937)**
1. Exact paired test with minimal assumptions. 2. Inference without distributional models. 3. Exchangeability of the pair labels under $H_0$. 4. If versions are equivalent, each difference's sign is arbitrary. 5. Reference distribution of $\sum D_i$ over all $2^n$ sign patterns. 6. Small or awkward paired samples; mean-difference tests. 7. Dependent pairs (permute clusters instead). 8. Too few permutations for the reported precision of p.

**Bootstrap: percentile, BCa, studentized, cluster (Efron 1979, 1987; Efron & Tibshirani 1993; Davison & Hinkley 1997; Field & Welsh 2007)**
1. Intervals for statistics without closed-form variance. 2. Replace analytic derivations with resampling. 3. Data represent the population; resampling unit = independent unit; statistic reasonably smooth. 4. Simulate "new datasets" from the one you have. 5. Percentile: quantiles of $\hat\theta^*$; BCa: corrected for bias and skew; studentized: bootstrap a pivot. 6. Moderate n, smooth statistics; cluster bootstrap for grouped data. 7. Tiny n, medians of discrete data, resampling the wrong unit. 8. Resampling observations instead of clusters; reporting percentile intervals from n = 5.

**Holm correction (Holm 1979)**
1. Control family-wise error across several tests. 2. Bonferroni is needlessly conservative. 3. None about dependence. 4. Test the strongest result at the strictest level, relax step by step. 5. Reject while $p_{(k)} \le \alpha/(m-k+1)$. 6. Few consequential decisions (blocking a release). 7. Large exploratory screens. 8. Forgetting that the family must be defined before seeing results.

**Benjamini-Hochberg FDR (1995)**
1. Control the proportion of false discoveries. 2. FWER is too strict for screening many hypotheses. 3. Independence or positive dependence (BY variant otherwise). 4. Accept a small rate of false leads to find more true ones. 5. Largest $k$ with $p_{(k)} \le kq/m$. 6. Drift features, relationship candidates. 7. Release blocking. 8. Interpreting q as a per-test error rate.

**Intersection-union test (Berger 1982)**
1. Conclude that *all* of several conditions hold. 2. Acceptance sampling needed "every spec passes". 3. Each component test level α. 4. To claim all pass, each must pass; no extra penalty because one failure stops the claim. 5. Reject the union null only if every component null is rejected. 6. "All gating metrics non-inferior". 7. Claims about "at least one". 8. Applying Bonferroni here and losing power for nothing.

**TOST / non-inferiority (Schuirmann 1987; Lakens 2017)**
1. Demonstrate equivalence or "not worse by more than δ". 2. Non-significance does not show equivalence. 3. Pre-registered δ; valid interval. 4. Put the burden of proof on the claim you want to make. 5. Interval at level $1-2\alpha$ inside $(-\delta, \delta)$ (equivalence) or lower bound above $-\delta$ (non-inferiority). 6. Release gates. 7. When no margin can be justified. 8. Choosing δ after seeing the data.

**Chi-square test of homogeneity (Pearson 1900)**
1. Are category frequencies the same in two windows? 2. Classical goodness-of-fit. 3. Independent observations; expected counts ≳ 5. 4. Compare observed counts with counts expected under no difference. 5. $\sum (O-E)^2/E$. 6. Categorical drift detection. 7. Huge n without an effect size; small expected counts. 8. Treating significance as importance.

**PSI (population stability index)**
1. Size of a distribution shift. 2. Credit-scoring model monitoring. 3. Fixed bins; nonzero bin shares. 4. Weighted log-ratio of bin shares. 5. $\sum (a-e)\ln(a/e)$ (symmetric KL on bins). 6. Magnitude of categorical/binned drift. 7. Without smoothing for empty bins; as a significance test. 8. Treating 0.1/0.25 as statistical thresholds.

**Jensen-Shannon divergence (Lin 1991)**
1. Bounded distance between distributions. 2. KL is asymmetric and infinite with zeros. 3. Same support definition. 4. How distinguishable are P and Q from their average? 5. $\tfrac12KL(P\|M)+\tfrac12KL(Q\|M)$. 6. Categorical drift magnitude. 7. As a test without a null distribution. 8. Mixing log bases (nats vs bits) across reports.

**Kolmogorov-Smirnov (1933/1948)**
1. Two-sample test for continuous distributions. 2. Distribution-free comparison. 3. Continuous data, independent samples. 4. Largest vertical gap between the two CDFs. 5. $\sup_x|F_1-F_2|$. 6. Latency, confidence drift. 7. Discrete or heavily tied data; tail-focused questions. 8. Using exact KS p-values on discrete scores.

**Wasserstein-1 distance**
1. Shift size in original units. 2. Optimal transport: minimal "work" to turn one distribution into the other. 3. Ordered, metric outcome space. 4. Average distance mass must move. 5. $\int|F_1-F_2|dx$. 6. Latency drift in milliseconds. 7. Unordered categories. 8. Reporting it without a permutation-based uncertainty.

**CUSUM (Page 1954)**
1. Detect small persistent shifts in a monitored series quickly. 2. Shewhart charts miss small shifts. 3. Known in-control mean and variance (or estimated from a reference period); independent observations. 4. Accumulate evidence of drift, reset when it disappears. 5. $S_t = \max(0, S_{t-1} + x_t - \mu_0 - k)$, alarm when $S_t > h$. 6. Canary agreement over time. 7. Strongly autocorrelated series without adjustment. 8. Re-estimating the reference from data that already drifted.

**Mann-Kendall trend test (Mann 1945; Kendall 1975; Sen 1968)**
1. Test for a monotonic trend. 2. Non-parametric alternative to regression slopes. 3. Independent observations (no autocorrelation). 4. Count increases vs decreases over all pairs. 5. $S=\sum_{i<j}\operatorname{sign}(x_j-x_i)$; Sen's slope = median pairwise slope. 6. Cumulative-metric relationships. 7. n < ~8; autocorrelated series. 8. Calling three increasing points a trend.

### 8.2 Comparison table

| Method | Data | Design | Answers | Main assumption | Small-n behavior |
|---|---|---|---|---|---|
| Wilson | binary | one sample | CI for p | independent trials | good |
| McNemar (mid-p) | binary | paired | is Δ ≠ 0 | independent pairs | good |
| Newcombe paired interval | binary | paired | CI for Δ | independent pairs | good |
| Paired t / CLT | continuous | paired | CI for E[D] | finite variance, n moderate | weak |
| Sign-flip permutation | any numeric | paired | E[D] = 0? | exchangeability | exact |
| Wilcoxon signed-rank | continuous | paired | location (symmetric) | symmetry, few ties | good |
| Mann-Whitney U | ordinal/continuous | independent | P(X > Y) | independence | good |
| Bootstrap BCa / studentized | any | either (resample unit) | CI for smooth statistic | right resampling unit | weak below ~20 |
| Cluster bootstrap | any | clustered | CI with dependence | independent clusters | weak below ~30 clusters |
| Holm | p-values | family | FWER | none | — |
| BH | p-values | family | FDR | independence/positive dependence | — |
| TOST / non-inferiority | any with CI | either | equivalence / not worse | valid CI, fixed δ | depends on CI |
| χ² homogeneity | categorical | two windows | difference exists | expected counts | use Fisher |
| PSI / JS | categorical/binned | two windows | magnitude | binning | unstable with sparse bins |
| KS | continuous | two windows | difference exists | continuity | good if continuous |
| Wasserstein | ordered numeric | two windows | magnitude in units | metric space | needs permutation |
| CUSUM | time series | monitoring | persistent shift | in-control model | needs reference period |
| Mann-Kendall | time series | trend | monotonic trend | independence | weak below ~8 |

### 8.3 Learning sequence
1. Probability basics: random variables, expectation, variance, Bernoulli/binomial, the CLT.
2. Estimation: estimand vs estimator, standard error, confidence intervals (Wald vs Wilson).
3. Hypothesis testing: null and alternative, p-values, type I/II error, power, minimum detectable effect.
4. Design: paired vs independent, unit of analysis, pseudoreplication, clustering, design effect.
5. Non-parametric and resampling methods: permutation tests, rank tests, bootstrap variants.
6. Multiplicity: FWER (Holm), FDR (BH), IUT, gatekeeping.
7. Decision framing: practical significance, margins, TOST and non-inferiority.
8. Monitoring: two-sample tests for shift, divergences, SPC (Shewhart, CUSUM), baseline management.
9. Causality: confounding, temporal precedence, interventions, Hill's considerations, potential outcomes, do-calculus at an introductory level.
10. Applied to LLM evaluation: Miller (2024) for error bars and power in evals; Dror et al. (2018) for significance testing in NLP; Card et al. (2020) on statistical power in NLP experiments.

Suggested texts: Wasserman, *All of Statistics* (2004) for 1–3 and 5; Agresti, *Categorical Data Analysis* (3rd ed., 2013) for binary methods; Efron & Tibshirani (1993) for the bootstrap; Montgomery, *Introduction to Statistical Quality Control* for SPC; Hernán & Robins (2020) for causal inference.

---

## 9. Risks and open research questions

**Risks**
- More INCONCLUSIVE decisions while datasets are small. This is the honest cost of removing noise-driven decisions; mitigate with larger or better-targeted datasets, not by loosening rules.
- Margins chosen badly. Too wide hides real regressions; too narrow makes everything INCONCLUSIVE. Margins must be justified per metric and versioned.
- Assuming case independence where hidden clustering exists (until `cluster_id` is authored).
- Evaluator validity: inference on a metric is only as good as the evaluator (R10).
- Computational cost of permutation and bootstrap on large datasets (vectorization, bounded R).

**Open questions** [Research]
- Margins for LLM-judged metrics whose scale has no operational meaning yet (R10 measurement-scale decision).
- Sequential or always-valid inference (e.g. anytime-valid confidence sequences) to allow early stopping without inflating error rates.
- Hierarchical models pooling information across datasets and strata.
- Whether a canary + SPC baseline is enough to detect provider drift at this scale (R10 Idea A).
- Joint modeling of measurement failures as informative missingness.

---

## 10. Explicit non-goals
- No new microservices, queues or databases.
- No machine-learning predictor for drift or RCA.
- No automatic baseline replacement, automatic causal conclusions or automatic policy changes.
- No change to fail-closed semantics; no rule that turns uncertainty into ALLOWED.
- No rewriting of historical decisions, comparisons or baselines.
- No strengthening of RCA or relationship analysis before upstream statistics and signal identity are fixed.

---

## References

Statistical methods
- Benjamini, Y., & Hochberg, Y. (1995). Controlling the false discovery rate. *JRSS B*, 57(1), 289–300.
- Berger, R. L. (1982). Multiparameter hypothesis testing and acceptance sampling. *Technometrics*, 24(4), 295–300.
- Cameron, A. C., Gelbach, J. B., & Miller, D. L. (2008). Bootstrap-based improvements for inference with clustered errors. *Review of Economics and Statistics*, 90(3), 414–427.
- Davison, A. C., & Hinkley, D. V. (1997). *Bootstrap Methods and their Application*. Cambridge University Press.
- Efron, B. (1979). Bootstrap methods: another look at the jackknife. *Annals of Statistics*, 7(1), 1–26.
- Efron, B. (1987). Better bootstrap confidence intervals. *JASA*, 82(397), 171–185.
- Efron, B., & Tibshirani, R. J. (1993). *An Introduction to the Bootstrap*. Chapman & Hall.
- Fagerland, M. W., Lydersen, S., & Laake, P. (2013). The McNemar test for binary matched-pairs data: mid-p and asymptotic are better than exact conditional. *BMC Medical Research Methodology*, 13, 91. doi:10.1186/1471-2288-13-91.
- Field, C. A., & Welsh, A. H. (2007). Bootstrapping clustered data. *JRSS B*, 69(3), 369–390.
- Fisher, R. A. (1935). *The Design of Experiments*. Oliver & Boyd.
- Holm, S. (1979). A simple sequentially rejective multiple test procedure. *Scandinavian Journal of Statistics*, 6(2), 65–70.
- Hurlbert, S. H. (1984). Pseudoreplication and the design of ecological field experiments. *Ecological Monographs*, 54(2), 187–211.
- Kendall, M. G. (1975). *Rank Correlation Methods* (4th ed.). Griffin.
- Kerby, D. S. (2014). The simple difference formula: an approach to teaching nonparametric correlation. *Comprehensive Psychology*, 3.
- Kish, L. (1965). *Survey Sampling*. Wiley.
- Kolmogorov, A. N. (1933). Sulla determinazione empirica di una legge di distribuzione. *Giornale dell'Istituto Italiano degli Attuari*, 4, 83–91.
- Lakens, D. (2017). Equivalence tests: a practical primer for t tests, correlations, and meta-analyses. *Social Psychological and Personality Science*, 8(4), 355–362.
- Lin, J. (1991). Divergence measures based on the Shannon entropy. *IEEE Transactions on Information Theory*, 37(1), 145–151.
- Mann, H. B. (1945). Nonparametric tests against trend. *Econometrica*, 13(3), 245–259.
- Mann, H. B., & Whitney, D. R. (1947). On a test of whether one of two random variables is stochastically larger than the other. *Annals of Mathematical Statistics*, 18(1), 50–60.
- McNemar, Q. (1947). Note on the sampling error of the difference between correlated proportions or percentages. *Psychometrika*, 12(2), 153–157.
- Newcombe, R. G. (1998). Improved confidence intervals for the difference between binomial proportions based on paired data. *Statistics in Medicine*, 17(22), 2635–2650.
- Page, E. S. (1954). Continuous inspection schemes. *Biometrika*, 41(1/2), 100–115.
- Pearson, K. (1900). On the criterion that a given system of deviations... *Philosophical Magazine*, 50(302), 157–175.
- Pitman, E. J. G. (1937). Significance tests which may be applied to samples from any populations. *Supplement to JRSS*, 4(1), 119–130.
- Schuirmann, D. J. (1987). A comparison of the two one-sided tests procedure and the power approach for assessing the equivalence of average bioavailability. *Journal of Pharmacokinetics and Biopharmaceutics*, 15(6), 657–680.
- Sen, P. K. (1968). Estimates of the regression coefficient based on Kendall's tau. *JASA*, 63(324), 1379–1389.
- Siddiqi, N. (2006). *Credit Risk Scorecards*. Wiley. (source of common PSI rules of thumb)
- Smirnov, N. (1948). Table for estimating the goodness of fit of empirical distributions. *Annals of Mathematical Statistics*, 19(2), 279–281.
- Wilcoxon, F. (1945). Individual comparisons by ranking methods. *Biometrics Bulletin*, 1(6), 80–83.
- Wilson, E. B. (1927). Probable inference, the law of succession, and statistical inference. *JASA*, 22(158), 209–212.

Shift detection, causality and ML evaluation
- Card, D., et al. (2020). With little power comes great responsibility. *EMNLP 2020*.
- Dror, R., Baumer, G., Shlomov, S., & Reichart, R. (2018). The hitchhiker's guide to testing statistical significance in natural language processing. *ACL 2018*.
- Hernán, M. A., & Robins, J. M. (2020). *Causal Inference: What If*. Chapman & Hall/CRC.
- Hill, A. B. (1965). The environment and disease: association or causation? *Proceedings of the Royal Society of Medicine*, 58(5), 295–300.
- Miller, E. (2024). Adding error bars to evals: a statistical approach to language model evaluations. arXiv:2411.00640.
- Pearl, J. (2009). *Causality* (2nd ed.). Cambridge University Press.
- Rabanser, S., Günnemann, S., & Lipton, Z. C. (2019). Failing loudly: an empirical study of methods for detecting dataset shift. *NeurIPS 2019*.
- Ramdas, A., García Trillos, N., & Cuturi, M. (2017). On Wasserstein two-sample testing and related families of nonparametric tests. *Entropy*, 19(2), 47.

Library documentation consulted for behavior of implemented tests: SciPy `scipy.stats.mannwhitneyu`, `scipy.stats.wilcoxon` (zero_method), `scipy.stats.bootstrap` (BCa).

Reference verification: Miller (2024) and Fagerland et al. (2013) were checked against their published pages during this work; the remaining references are standard citations from the author's knowledge and should be spot-checked before external publication.

---

## Appendix — Completion report

- **Files inspected:** `statistics/{comparison,bootstrap,confidence,effect_size,hypothesis}.py`; `policy/engine.py`; `orchestration/stages.py`; `evaluation/metric_semantics.py`, `evaluation/evaluators/exact_match.py`, `evaluation/runner.py`; `root_cause/analyzer.py`; `analysis/{relationship_analyzer,statistical_analyzer,engine,analyzer}.py`; `monitoring/detectors/strategies/{drift,anomaly,pattern}.py`, `monitoring/detectors/base.py`, `monitoring/baselines/__init__.py`, `monitoring/observations/projector.py`, `monitoring_integration.py`; `observability/{metrics,logging,tracing}.py`, `api/observability.py`, `api/rca.py`; `storage/repositories.py` (results upsert); test names in `tests/statistics`, `tests/storage/test_evaluation_run_comparison.py`, `tests/orchestration/test_statistical_comparison.py`, `tests/analysis/test_relationship_analyzer.py`, `tests/monitoring/test_detector_assessments.py`, `tests/contract/test_rca_engine.py`.
- **Findings verified:** 31 findings in total: 26 confirmed as stated in v1, 3 partially confirmed with corrections (STAT-03, SIG-01, SIG-02), 2 new (STAT-07, OBS-03). SIG-05 is recorded as a verified strength, not a defect.
- **Sections covered:** 1–10 as requested.
- **Documentation created:** `docs/analysis_remediation_design.md` (this file). `docs/analysis_audit.md` is supplied as the v1 record and is not modified by this design.
- **Unresolved questions:** per-metric margins δ; minimum effective n per metric; whether to adopt a new decision semantics version for the gate now or after R10 Phase 3; who authors `cluster_id`; canary set composition and budget.
- **Confirmation:** no source code, tests, configuration or existing documentation was modified; no tests, migrations or workflows were run; no Git operations.
