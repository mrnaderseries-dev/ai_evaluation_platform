# R10 Phase 2c — Step 0: statistical release gate plan

Date: 2026-12-21. Status: plan only. Label for this document: **INSPECTED ONLY**. No source, test, config, migration or other document was changed. No migration was run, nothing was installed, and no Git command was run.

The only commands run were read-only: `grep`/`sed` over the workspace, plus in-memory calculations with `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe -I` (scipy 1.18.0, numpy 2.5.1) that wrote no files. Numbers marked **[computed]** come from those calculations. They are not tests, and the implementation must reproduce them in tests.

Paths are relative to `src/ai_eval_platform/` unless they start with `docs/`, `tests/` or `migrations/` (the latter means `src/ai_eval_platform/migrations/`).

---

## 0. Findings that change the brief

These came out of verifying the brief and the design against the code. They need owner attention before slice 1.

1. **McNemar cannot decide MEANINGFUL_REGRESSION by itself.** The McNemar test (exact, mid-p or asymptotic) conditions on the discordant pairs and tests Δ = 0. MEANINGFUL_REGRESSION is the rejection of H0: Δ ≥ −δ_m, a shifted null that McNemar does not test. This plan uses McNemar mid-p for the "any regression" finding at δ = 0, which is recorded even within the margin. The margin decision uses a test that is consistent with the chosen paired interval (§2.2).
2. **The 80/100 vs 72/100 example is not a meaningful regression at δ = 0.03.** Paired table a=70, b=10, c=2, d=18, n=100 **[computed]**:
   - McNemar: two-sided exact p 0.0386; two-sided mid-p **0.0225**; one-sided mid-p 0.0112.
   - 90% intervals for Δ = −0.08 (two-sided 90% equals one-sided 95%):

     | Method | Lower | Upper |
     |---|---|---|
     | Newcombe hybrid score | −0.1393 | −0.0220 |
     | Bonett-Price | −0.1374 | −0.0195 |
     | Wald | −0.1354 | −0.0246 |

   - One-sided test of H0: Δ ≥ −0.03: Newcombe-inverted p = 0.0777; Tango score p = 0.0628 (z = −1.5319). **Corrected 2026-12-22 (slice 2b):** the value 0.0903 first written here came from a Tango formula with b and c swapped in its B and C terms. That makes q the root of the wrong likelihood equation, not the restricted MLE of the baseline-only probability. The corrected formula's q equals numerical maximisation of the constrained likelihood (see `docs/reports/R10_phase2c_slice2b.md`).

   At δ = 0.03 and one-sided α = 0.05 the metric is therefore **UNDERPOWERED** (L < −δ, and the margin test is not rejected). The outcome is INCONCLUSIVE, with the δ = 0 regression recorded. It becomes MEANINGFUL_REGRESSION only for δ ≤ 0.022 under Newcombe (corrected Tango p at δ = 0.02 is 0.0351; the 0.0498 first written here used the swapped formula). The requested test "reported as a regression when delta is 0.03" cannot pass under the decision framework the brief itself specifies. §8 replaces it with assertions that can (owner decision 10).
3. **Small margins need hundreds of cases.** Normal-approximation sample size for binary non-inferiority at true Δ = 0, one-sided α = 0.05 and power 0.80 is n ≈ π_d·(z_α+z_β)²/δ², where π_d is the discordance rate **[computed, approximate]**:

   | π_d | δ | n pairs |
   |---|---|---|
   | 0.12 | 0.03 | ≈ 820 |
   | 0.12 | 0.05 | ≈ 300 |
   | 0.20 | 0.10 | ≈ 125 |

   The seeded release fixtures have 10 cases (`tests/release/conftest.py:166-215`). With realistic margins most current datasets will produce INCONCLUSIVE. That is the intended fail-closed behaviour, but the owner should expect it.
4. **Adding any field to `PolicyRules` changes every existing policy hash.** `rules_content_hash` hashes the full `model_dump(mode="json")` (`policy/engine.py:682-683`). Pinned rows are re-validated and re-hashed on load (`release/service.py:1089`, `1097`, `1131`, `1139`), and two hashes are pinned in `tests/policy/test_rule_catalog.py:101-107`. New configuration must therefore be omitted from the dump when it is absent (§5.2).
5. **The engine evaluates only the current catalog.** `evaluate_release_policy` always uses `catalog_for_version(DECISION_SEMANTICS_VERSION)` (`policy/engine.py:694`) and stamps that version on every decision (`policy/engine.py:1251`). 1.0.0 is "replayable" only as catalog lookups (outcome/category/priority via `policy/rule_catalog.py:158-181`), not by re-evaluation. Shipping 3.0.0 requires the engine to pick the semantics version from the pinned rules, so that 2.0.0 policies keep producing 2.0.0 decisions (§4.3).
6. **Consumers hardcode the current version.**
   - `deployment/deployer.py:70-75` refuses any decision whose version is not `DECISION_SEMANTICS_VERSION`.
   - `api/release_routes.py:494-497` reports an `allowed` decision as `failed` unless its version equals the literal `"2.0.0"`.

   Both must change in the semantics slice (§4.4, owner decision 9).
7. **The existing paired comparison cannot be reused as is.**
   - `_pairing_map` drops non-success rows (`statistics/comparison.py:994-1000`). `_collect_paired_evidence` then raises `ValueError` on any key mismatch (`statistics/comparison.py:803-822`), so one failed measurement on either side makes the paired comparison raise instead of reducing n.
   - Medians decide direction and status: `_finalize` returns `no_clear_difference` when the median difference is exactly 0 (`statistics/comparison.py:1094-1136`), which is the binary-metric blind spot in the brief.
8. **`differential_analyses` has no execution link, version or content hash** (`storage/models.py:840-849`, `migrations/0000_baseline_schema.sql:409-422`). Membership in an execution is inferred from both run ids being in `execution.evaluation_run_ids` (`release/comparison_evidence.py:64-90`). Phase 1 run reuse makes that inference ambiguous for a gate. A new table is proposed (§6.3).
9. **The live false-block figures in the brief are correct for independent outcomes.** With p = 0.8 on both sides and tolerance 0, P(candidate pass rate < baseline pass rate) **[computed exactly]**:

   | n | P(false block) |
   |---|---|
   | 5 | 0.3401 |
   | 20 | 0.4211 |
   | 100 | 0.4647 |

   The design's table (docs/analysis_remediation_design.md §4.6 C) rounds the last value to 0.47.

---

## 1. Current state (verified)

| Claim | Evidence |
|---|---|
| The live gate blocks on a raw pass-rate point comparison with tolerance 0. | `policy/engine.py:124` (`regression_tolerance` default 0.0); `policy/engine.py:881-895` (`candidate_pass_rate < baseline_pass_rate - rules.regression_tolerance` → matched); catalog BLOCKED priority 60 (`policy/rule_catalog.py:98`). |
| The release floor is 5 cases. | `policy/engine.py:102` (`MIN_RELEASE_CASES = 5`); `policy/engine.py:123`; `_check_evaluation_sample_below_floor` at `policy/engine.py:823-833`. |
| Pass rates are case-level composites from run counters, not per-metric. | `release/service.py:2655-2678` sums `run.total_cases/passed_cases/failed_cases`; `release/service.py:2372-2376` passes `_pass_rate(...)` (`release/service.py:3065`). A case fails if any successful result has `passed is False` (`evaluation/service.py:55-86`). Evaluators that set `passed`: exact_match (`evaluation/evaluators/exact_match.py:84-93`), latency (`latency.py:102`) and tool_usage (`tool_usage.py:157-158`); citation, groundedness and retrieval set `passed=None`. |
| `statistical_metric_regression` reads persisted comparisons only. | `release/service.py:2337-2339` → `release/service.py:2682-2693` → `release/comparison_evidence.py:170-212`, which keeps only `status == "regressed"` and `statistically_significant is True` (`release/comparison_evidence.py:245-262`). |
| The comparison library is called only from orchestration stages, which are not on the runtime path. | Callers of `compare_runs`/`ComparisonConfig(`: only `orchestration/stages.py:366` and `:538-545`. The worker builds `ApiTriggerService` (`entrypoints/evaluation_worker.py:103-107`), which builds `ReleaseEvaluationService` (`orchestration/api_trigger.py:190-197`); neither imports `orchestration.stages`. CLAUDE.md also records that stages are not wired. |
| Comparison defaults: independent design, Mann-Whitney, median differences, percentile bootstrap, threshold 0. | `statistics/comparison.py:123-131` (`design="independent"`, `alpha=0.05`, `min_observations_per_group=5`, `practical_significance_threshold=0.0`, `bootstrap_resamples=5000`, `bootstrap_seed=0`); `method: Literal["mann_whitney_u", "wilcoxon_signed_rank"]` (`:219`); `confidence_interval_target: Literal["median_difference"]` (`:243`); `bootstrap_median_difference_interval` with `np.percentile` (`statistics/bootstrap.py:57-125`), floor `MIN_BOOTSTRAP_RESAMPLES = 200` (`statistics/bootstrap.py:9`). |
| Holm uses an available-case family. | `holm_adjust` keeps `None` p-values (`statistics/comparison.py:365-398`); limitation text at `:510-523`. |
| A Wilson interval exists but is unused by the comparison. | `statistics/confidence.py:43` (`wilson_interval`); no call in `statistics/comparison.py`. |
| exact_match is binary 0/1. | `evaluation/evaluators/exact_match.py:84-86`. tool_usage is 0/1 too (`tool_usage.py:157`). |
| Bounded scores and declared bounds come from the metric registry; there is no scale field. | `evaluation/metric_semantics.py:43-53` (fields `is_score`, `direction`, `lower_bound`, `upper_bound`); entries `:98-182`; `value_outside_declared_bounds` at `:240`. |
| Engine kinds. | groundedness: `llm_judge` (`evaluation/engines/groundedness_judge.py:177-190`); semantic_similarity: `embedding` (`evaluation/evaluators/semantic_similarity.py:31`); the others are `deterministic`. Groundedness clamps judge scores to [0, 1] (`evaluation/evaluators/groundedness.py:140`). |
| One evaluation run per (agent version, dataset version); results are unique per (run, case, metric). | `evaluation/plan_executor.py:583-597`; `storage/repositories.py:2001-2021` (upsert natural key `(evaluation_run_id, case_id, metric_name)`). |
| The evidence bundle hash covers `context`. | `release/service.py:1914-1940` builds `context` (with `reliability_evidence` and its hash at `:1927-1929`); `EvidenceSnapshot.create` → `compute_snapshot_hash` (`release/domain.py:102`); the `evidence_bundles` model documents the hash scope (`storage/models.py:1101-1109`). `decide()` re-verifies reliability evidence from the snapshot against the database (`release/service.py:2130-2137`). That is the pattern to reuse. |
| Precedence. | Collect-all evaluation; `all_requirements_satisfied` matches only when no other rule matched (`policy/engine.py:1226-1237`); the primary rule is min by (outcome precedence, priority) (`policy/engine.py:1241`). |
| Semantics versions. | `policy/rule_catalog.py:63-65` (`1.0.0`, `2.0.0`, supported set); `_CATALOGS` at `:152-155`; 2.0.0 already removed a rule from its catalog (`dataset_case_coverage_incomplete`, `policy/rule_catalog.py:115-134`). That is the precedent for removing rules in 3.0.0. |
| The latest migration is 0019. | `migrations/0019_decision_semantics_version.sql`. |

Existing statistics tests (not run for this plan): `tests/statistics/test_bootstrap.py`, `tests/statistics/test_holm_adjust.py`, `tests/storage/test_evaluation_run_comparison.py` (47 tests), `tests/orchestration/test_statistical_comparison.py`, `tests/release/test_statistical_regression_gate.py` (10 tests).

---

## 1b. Estimand and design

- **Estimand per gating metric m:** Δ_m = E[Y_cand,i − Y_base,i] over the cases i of the selected dataset versions, where Y is the comparable value declared by the registry (`comparable_field`, `evaluation/metric_semantics.py:43-60`). For binary metrics Δ_m is the paired pass-rate difference (c − b)/n. Direction: for a `lower_is_better` metric the sign is flipped before testing, so "regression" always means negative Δ. Only `higher_is_better` metrics are gating-eligible in 3.0.0 (all bounded scores are `higher_is_better`); latency is unbounded and not eligible.
- **Pairing key:** `(dataset_version_id, case_id)`. Baseline and candidate runs come from the same execution (`execution.evaluation_run_ids`) and are matched per dataset version (`evaluation/plan_executor.py:583-597`). Pooling across dataset versions is per case, so each case counts once.
- **Paired design is selected automatically** when, for the metric, both versions have runs for the same dataset version and results carry `case_id`. The record includes `design = "paired"` and `design_reason = "shared_case_keys"`.
- **Unmatched cases are counted, not dropped silently.** Per metric and side, the reasons are:
  - `missing_row` (no result row for the case);
  - `failure:<kind>`, from `failure_kind_counts` vocabulary: a `MeasurementFailureKind` value, `missing` or `unknown`;
  - `out_of_range` (slice 2 helper);
  - `non_finite_score`.

  A pair is usable only when both sides are usable under `_measurement_is_usable` (`release/service.py:3052+`). Effective pairs `n_eff` is the number of usable pairs. If `unpaired / (paired + unpaired) > max_unpaired_fraction` the metric is UNMEASURABLE with reason `unpaired_fraction_exceeded` (owner decision 8; recommended 0.0, which matches the fail-closed `min_measurement_success_ratio = 1.0` at `policy/engine.py:134`).
- **Evaluator identity must match across the pair.** Both sides' results for a metric must carry the same `evaluator_manifest_hash` (Phase 1). Otherwise the metric is UNMEASURABLE with `evaluator_identity_mismatch`, because comparing two different judges is not a paired comparison of agents.
- **Independent design is a reported fallback that never gates.** If pairing is impossible (no shared dataset version, or no case keys), the gate does not compute an independent test for gating. The metric is UNMEASURABLE with `design_unpairable`, and the release becomes INCONCLUSIVE (owner decision 11). The existing `EvaluationRunComparisonService` may still be called for reporting only, labelled `design="independent"` with its existing limitation text (`statistics/comparison.py:62-65`).

---

## 2. Methods by metric scale

### 2.1 Declaring the scale

Add `scale: Literal["binary", "bounded_continuous", "unbounded"]` to `MetricSemantics` (`evaluation/metric_semantics.py:43-53`). It is declared per metric and never inferred from data:

| Metric | Scale | Notes |
|---|---|---|
| exact_match | binary | |
| tool_usage | binary | Only meaningful when the case declares tools; rows without a verdict are not usable. |
| groundedness | bounded_continuous | |
| semantic_similarity | bounded_continuous | Bounds [−1, 1], slice 2. |
| retrieval | bounded_continuous | |
| citation | bounded_continuous | |
| latency | unbounded | Not gating-eligible. |

A binary metric whose usable value is not exactly 0.0 or 1.0 makes the metric UNMEASURABLE with `scale_violation`, so the declared scale is enforced rather than trusted. A registry test asserts that every metric declares a scale.

### 2.2 Binary metrics

- **Regression claim at δ = 0 (descriptive finding):** McNemar mid-p, one-sided (Δ < 0), from the discordant counts b (baseline pass, candidate fail) and c (baseline fail, candidate pass): p = P(X < c) + ½P(X = c) with X ~ Bin(b + c, ½). Report the two-sided mid-p as well (reference value 0.0225 for b=10, c=2). If b + c = 0, p = 1.
- **Non-inferiority interval:** Newcombe hybrid score interval for a paired difference (Newcombe 1998, method 10), with the φ correction. Built from Wilson intervals; `statistics/confidence.py:43` already has `wilson_interval`, and it is reused.

  Why Newcombe rather than Bonett-Price:
  - It is range-respecting by construction.
  - It reuses the validated Wilson code.
  - It stays non-degenerate when b + c = 0. **[computed]** 90% lower bounds with zero discordance:

    | n | Lower bound |
    |---|---|
    | 15 | −0.136 |
    | 30 | −0.072 |
    | 100 | −0.023 |
    | 500 | −0.005 |

    So identical behaviour on many cases can still demonstrate non-inferiority (design §4.1 E3).

  Bonett-Price (an adjusted Wald interval with +1 pseudo-counts) is a closed-form alternative with similar behaviour on the worked example (90%: [−0.1374, −0.0195]) but needs no new dependency either way. The choice is owner decision 4.
- **Margin test (MEANINGFUL_REGRESSION):** obtained by inverting the same Newcombe interval. The one-sided p-value for H0: Δ ≥ −δ is the α′ at which the one-sided (1 − α′) upper bound equals −δ, found by bisection on α′ ∈ (0, ½). Monotonicity of the upper bound in α′ is asserted by a test. This keeps the interval and the test consistent: a metric can never be both NON_INFERIOR and MEANINGFUL_REGRESSION, because NON_INFERIOR needs L > −δ, a rejection needs U < −δ, and L ≤ U.

  Tango's score test (a proper score test for a shifted null; its inversion is Tango's interval) is the documented alternative if the owner prefers a test-first construction.

### 2.3 Bounded continuous metrics

- **Statistic:** the studentized mean of shifted differences, t(δ0) = mean(D_i − δ0)/(sd(D)/√n), where D_i is the candidate minus baseline value per pair.
- **Test:** a sign-flip permutation test of H0: Δ = δ0 on D_i − δ0.
  - At δ0 = 0 it is exact under exchangeability of the pair labels.
  - At δ0 = −δ the shifted null is exact only if D_i − δ0 is symmetric about 0. Using the **studentized** statistic keeps the test asymptotically valid without symmetry (Janssen 1999), which is why the studentized statistic is used instead of the raw mean.
  - The symmetry and independence assumptions are written into every finding's limitations.
- **Interval:** test inversion. L and U are the δ0 at which the one-sided p equals α, found by bisection over δ0 ∈ [lower − upper, upper − lower]. The same sign matrix is reused across all bisection steps (common random numbers), which makes the p-value monotone in δ0 and the interval deterministic.
- **Exact or Monte Carlo:**
  - exact enumeration when n_eff ≤ `exact_enumeration_max_pairs` (recommended 16, i.e. 65,536 patterns);
  - above that, Monte Carlo with R = `permutation_resamples` (recommended 20,000) from a numpy `Generator(PCG64(seed))`, where the seed comes from the pinned rules.

  The Monte Carlo p-value is computed as (1 + #{t* ≤ t})/(1 + R), which is valid at finite R. Its standard error at p = 0.05 is about 0.0015.
- **Degenerate data:** if all D_i are equal (zero variance), there is no interval. The status is UNDERPOWERED with reason `no_variation_in_paired_differences`, never NON_INFERIOR (design §4.1 E3).

### 2.4 Not used for gating

The following stay in `statistics/comparison.py` and `statistics/bootstrap.py` for reporting and for `orchestration/stages.py` only:
- Mann-Whitney U;
- Wilcoxon signed-rank;
- the median and median difference;
- the percentile bootstrap (`bootstrap_median_difference_interval`);
- rank-biserial correlation.

No BCa is added. `holm_adjust` (`statistics/comparison.py:365`) is a pure function and is reused for the gate's planned family (§3).

### 2.5 Code placement

The gate's methods go in a new pure module, `statistics/paired_gate.py`: McNemar mid-p, the Newcombe interval and its inversion, the studentized sign-flip test and its inversion, and status classification. It has no database access, so the methods can be tested exhaustively and fast. Pairing and persistence live in the release package (§6).

---

## 3. Decision framework

Per gating metric m with margin δ_m > 0 and one-sided level α. Let [L_m, U_m] be the two-sided (1 − 2α) interval for Δ_m, i.e. 90% when α = 0.05.

| Status | Condition, evaluated in this order |
|---|---|
| UNMEASURABLE | Any of: candidate or baseline out-of-range evidence for m (slice 2 `MetricMeasurement.out_of_range`, `policy/engine.py`); evaluator identity mismatch; `llm_judge` engine while no validation registry exists (owner decision 6); unpaired fraction above the maximum; `n_eff < min_effective_pairs`; scale violation; design unpairable; no baseline (owner decision 12). |
| NON_INFERIOR | L_m > −δ_m (unadjusted; intersection-union across metrics, Berger 1982). |
| MEANINGFUL_REGRESSION | Holm-adjusted one-sided p for H0: Δ_m ≥ −δ_m is < α. The Holm family is the **planned** set of gating metrics; UNMEASURABLE metrics enter with p = 1.0, so m is never reduced by missing evidence (design §4.5 E). |
| UNDERPOWERED | Neither of the above, including zero-variance data. |

- **Recorded even when not decisive:** a significant δ = 0 regression (McNemar mid-p or sign-flip p at δ0 = 0, Holm-adjusted over the same family, < α) on a metric that is NON_INFERIOR or UNDERPOWERED is listed as `regression_within_margin` (NON_INFERIOR) or `regression_detected_underpowered` (UNDERPOWERED). These go in the finding's `metrics`, so they stay visible without changing the outcome.
- **Execution outcome:** produced by the existing precedence over all findings (`policy/engine.py:1226-1241`):
  - BLOCKED if any gating metric is MEANINGFUL_REGRESSION, or any existing BLOCKED rule matches;
  - REVIEW per existing rules;
  - INCONCLUSIVE if any gating metric is UNDERPOWERED or UNMEASURABLE;
  - ALLOWED only through `all_requirements_satisfied`, which matches only if nothing else matched, so every gating metric must be NON_INFERIOR.

  Uncertainty can therefore only produce INCONCLUSIVE. It never produces ALLOWED.
- **Independence assumption:** every statistical finding carries the limitation "Cases are assumed independent; clustering of cases (shared source documents, templates) is not modelled, so intervals may be too narrow." The cluster identifier is out of scope (§7).

---

## 4. Rules and versioning

### 4.1 New rule ids (3.0.0 only)

| Rule id | Category | Outcome | Priority | Matches when |
|---|---|---|---|---|
| `metric_meaningful_regression` | `regression_gate` | blocked | 60 | Any gating metric is MEANINGFUL_REGRESSION. Missing requirement `metric.noninferior:<m>`. |
| `statistical_gate_configuration_invalid` | `policy_configuration` | blocked | 85 | A runtime configuration gap that model validation cannot see: a gating metric not declared by the plan's release-critical metrics (`release/service.py` builds `release_critical_metrics` before `PolicySubject`), or no evaluator in the plan produces it. |
| `metric_comparison_unmeasurable` | `measurement_trust` | inconclusive | 97 | Any gating metric is UNMEASURABLE. Missing requirement `metric.comparable:<m>`; reason codes from §3. |
| `metric_noninferiority_not_shown` | `statistical_evidence` (new category) | inconclusive | 135 | Any gating metric is UNDERPOWERED. Missing requirement `metric.noninferior:<m>`. |

A new category, `statistical_evidence`, is added to `PolicyRuleCategory` (`policy/rule_catalog.py:17-27`). Its consumers must be inventoried in slice 4: the observability label set, API models and RCA.

Each finding carries per-metric numeric observed/expected values, which survive `trace_dict` (`policy/rule_catalog.py:184-197` `_numeric_leaves`, used by `trace_dict` at `:220`, keeps only numeric leaves): `estimate`, `lower`, `upper`, `margin`, `n_eff`, `b`, `c`, `p_margin_adjusted`, `p_zero_adjusted`. Strings such as method, design and reason codes go in `metrics`.

### 4.2 Retired from 3.0.0

`pass_rate_regression` and `statistical_metric_regression` are absent from the 3.0.0 catalog. This follows the precedent of `dataset_case_coverage_incomplete` in 2.0.0 (`policy/rule_catalog.py:115-134`). The candidate and baseline pass rates remain recorded, descriptively, in decision details under `statistical_gate.descriptive`. `regression_tolerance` and `block_on_statistical_regression` stay in `PolicyRules` because 2.0.0 policies need them, but 3.0.0 evaluation ignores them; the `rules.md` entries will say so.

### 4.3 Semantics selection

Add `CURRENT_STATISTICAL_DECISION_SEMANTICS_VERSION = "3.0.0"` and the 3.0.0 catalog: the 2.0.0 entries minus the two retired rules plus the four new ones. Add it to `SUPPORTED_DECISION_SEMANTICS_VERSIONS` (`policy/rule_catalog.py:65`).

`evaluate_release_policy` selects the catalog from the pinned rules:
- `rules.statistical_gate is None` → 2.0.0. The catalog, checks, findings and order are byte-identical to today, and a golden test proves it.
- otherwise → 3.0.0.

The engine's check that the checker set equals the catalog stays per version. The 1.0.0 catalog is untouched. Pinned policy hashes are unchanged (§5.2).

### 4.4 Consumers

- `deployment/deployer.py:70-75`: accept versions in an explicit deployable set, with the catalog consistency checks per version as today. Owner decision 9 covers whether 2.0.0 stays deployable.
- `api/release_routes.py:494-497`: replace the literal `"2.0.0"` with set membership.
- `ingestion/outbox.py:208-238` and `api/evaluations.py:270-281` already pass the version through; verify them with tests.

### 4.5 Docs to write later

- `docs/policy/rules.md`: four entries with "Introduced in: 3.0.0", and "Outcome in 3.0.0: —" for the two retired rules.
- `docs/policy/semantics_changelog.md`: a "2.0.0 -> 3.0.0" table (four added, two removed, and selection by pinned rules).
- `tests/policy/test_rule_catalog.py::test_docs_cover_every_rule_id` will enforce the `rules.md` entries.

---

## 5. Configuration

### 5.1 Fields

One optional nested model on `PolicyRules`: `statistical_gate: StatisticalGateRules | None = None`. `StatisticalGateRules` is frozen with `extra="forbid"`:

| Field | Type / default | Validation |
|---|---|---|
| `gating_metrics` | `frozenset[str]`, required | Non-empty; each registered, with `is_score`, scale `binary` or `bounded_continuous`, and `higher_is_better`. |
| `margins` | `dict[str, float]`, required | Keys exactly equal `gating_metrics`. Each 0 < δ < (upper − lower) of the declared bounds. **A gating metric without a margin is a validation error.** There is no default margin, which matches the stated preference and design §4.4 E. |
| `alpha` | `float`, required | 0 < α < 0.5, one-sided. |
| `min_effective_pairs` | `int = 15` | ≥ 10 (see below). |
| `max_unpaired_fraction` | `float = 0.0` | 0 ≤ x < 1. |
| `permutation_resamples` | `int = 20000` | ≥ 2000. |
| `exact_enumeration_max_pairs` | `int = 16` | 1–20. |
| `seed` | `int = 0` | ≥ 0. Recorded. |
| `method_version` | `Literal["paired-gate/1"]` | Fixed. A method change is a new literal, a new policy version and a new hash. |

Threshold rules (`metric_thresholds`, `ungated_metrics`) are unchanged and compose with the gate. A metric may be both thresholded and gated.

**Why `min_effective_pairs = 15`:**
1. **Achievable significance.** The smallest exact sign-flip one-sided p is 2^−n (n=5: 0.031; n=10: 0.00098; n=15: 3.1e−5) **[computed]**. With Holm over k metrics the strictest level is α/k. At n=5, k ≥ 2 can never block, while n=15 resolves any realistic family.
2. **Interval adequacy.** The binary interval at n=15 is wide (zero-discordance lower bound −0.136 at 90%), so 15 is a floor for meaningful computation, not a promise of decisions. The coverage simulation at n=15 (§8) is the acceptance criterion. If it fails, the floor rises, which would be a new owner decision.
3. **Uniformity.** Below 15 the binary and continuous methods both lose nominal behaviour, and one floor is simpler to audit.

### 5.2 Hash preservation

Add a `model_serializer(mode="wrap")` on `PolicyRules` that omits `statistical_gate` when it is `None`. Then:
- `PolicyRules()` and every persisted ruleset dump exactly as today, and `tests/policy/test_rule_catalog.py:101-107` stays green unmodified;
- a ruleset with a gate dumps the nested model and gets a new hash;
- `_sanity` (`policy/engine.py:189+`) requires a gated ruleset to carry a `policy_version` different from the ungated defaults (`1.7.0`, `THRESHOLDED_POLICY_VERSION` `1.7.1` at `policy/engine.py:257`).

`ensure_policy_version` (`policy/engine.py:1255+`) already refuses a known version persisted with a different hash.

### 5.3 Environment

`rules_from_environment` currently parses thresholds only (`policy/engine.py:330-358`). Add `AI_EVAL_POLICY_STATISTICAL_GATE`, a strict JSON object for `StatisticalGateRules`. It requires `AI_EVAL_POLICY_VERSION`, and errors name the variable, never its value. Rules load at import (`policy/engine.py:370`, POL-05), and that is not changed in this phase.

---

## 6. Wiring

### 6.1 Where

- **In `snapshot_evidence`** (`release/service.py:1816`), after reliability evidence is assembled (`:1892`) and before the snapshot is created (`:1942`):
  1. Load the pinned rules the same way `decide()` does (`release/service.py:2125-2129`).
  2. If a gate is configured, call `assemble_statistical_gate_evidence(session, execution_id, plan, gate)` in a new `release/statistical_gate.py`. It reads persisted results for the execution's runs, pairs them (§1b), runs `statistics/paired_gate.py` and builds a `StatisticalGateReport` (pydantic, frozen) with a `content_hash`.
  3. Persist the report (§6.3).
  4. Add `context["statistical_gate_evidence"]` and `context["statistical_gate_evidence_hash"]` next to the reliability keys (`release/service.py:1927-1929`).

  The bundle hash then covers, per metric: method, method_version, seed, resamples, n_eff, unpaired counts by reason, b/c, estimate, interval, margin, α, the Holm family, and the adjusted p-values.
- **In `decide()`** (`release/service.py:2100`):
  - read the report from the snapshot;
  - re-verify it against the persisted row by recomputing the hash, mirroring `verify_reliability_evidence` at `:2130-2137`;
  - pass per-metric statuses to the engine through a new `PolicySubject.statistical_gate` field (optional, `None` for 2.0.0);
  - add `statistical_gate` to decision details next to `metric_measurements` (`release/service.py:2475-2482`).

  The engine stays pure: it classifies findings from the report and never computes statistics.
- **Not before `decide()` in a separate stage, and not in the API process.** The computation is in-process in the worker's release path (CLAUDE.md: no background threads in the API).

### 6.2 Failing closed

- **Data conditions become statuses.** Too few pairs, unpairable data, mismatched identity, out-of-range values and zero variance make a metric UNMEASURABLE or UNDERPOWERED, so the decision is recorded as INCONCLUSIVE with reasons.
- **Computation or storage failures mean no decision.** Any exception (database read, numeric failure, hash mismatch on re-verification) raises `SnapshotValidationError` (`release/service.py:1901-1905`) or `CompletionBarrierError` with a `statistical_gate.*` requirement code, as reliability evidence does (`:2134-2137`). No bundle or no decision is produced, and the post-execution failure path records it (`release/service.py:1219`).
- **A gate configured but unable to compute never yields ALLOWED.**

### 6.3 Storage: migration 0020 is required

`differential_analyses` does not fit:
1. It has no `execution_id`, so membership is inferred from run ids (`release/comparison_evidence.py:64-90`), and run reuse can attach another execution's comparison.
2. It has no content hash or method version (`storage/models.py:840-849`).
3. Its payload is the median-based `MetricComparison` (`statistics/comparison.py:574-592`), and the 2.0.0 decoder `_regression_from_metric` reads it (`release/comparison_evidence.py:245-262`). Writing new payloads there risks the legacy rule misreading them.

Proposed `migrations/0020_statistical_gate_evidence.sql`, following the plain-DDL style of the shipped migrations (`migrations/0019_decision_semantics_version.sql`; tenant column per the 0014 convention):

```sql
CREATE TABLE IF NOT EXISTS statistical_gate_evidence (
    statistical_gate_evidence_id VARCHAR(64) NOT NULL,
    execution_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    policy_version VARCHAR(64) NOT NULL,
    policy_content_hash VARCHAR(64) NOT NULL,
    method_version VARCHAR(32) NOT NULL,
    candidate_version_id VARCHAR(64) NOT NULL,
    baseline_version_id VARCHAR(64) NOT NULL,
    evaluation_run_ids JSON NOT NULL,
    report JSON NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (statistical_gate_evidence_id),
    UNIQUE (execution_id),
    FOREIGN KEY (execution_id) REFERENCES plan_executions (execution_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_statistical_gate_evidence_content_hash
    ON statistical_gate_evidence (content_hash);
```

- **Insert-only.** The repository has `create`, `get_for_execution` and `get` only.
- **Idempotent.** On a retry, an existing row for the execution must have an identical `content_hash`, otherwise `SnapshotValidationError`.
- **ORM and checksum parity** are tested like 0018/0019 on SQLite. Applying the SQL on PostgreSQL is NOT TESTED without `DATABASE_URL`.

---

## 7. Out of scope

Stated explicitly:
- case clustering and `cluster_id` (STAT-03). Independence is assumed, and every statistical finding records it as a limitation (§3);
- repeated trials per case;
- the judge validation registry (Phase 3) and per-version judge calibration;
- drift detectors, RCA and relationship analysis (no wiring changes; `orchestration/stages.py` is untouched);
- bounded retries for transient failure kinds (POL-03);
- moving rules loading out of import time (POL-05);
- splitting `policy/engine.py` (POL-06).

**LLM-judge metrics before Phase 3** (owner decision 6). Recommendation: a gating metric whose results carry an `llm_judge` manifest is UNMEASURABLE with `judge_not_validated`, so it can only produce INCONCLUSIVE. Phase 3 replaces this with a registry check without changing the framework.

In practice groundedness should not be gated in the first 3.0.0 policy. It can still be thresholded as in 2.0.0, which is reported as-is with its manifest. Embedding metrics (`semantic_similarity`) are deterministic given the model id recorded in the manifest, so they are recommended as measurable.

---

## 8. Tests to add later (failing first)

Runtime budget: all new statistical tests together must take ≤ 60 s on this machine. This is measured with `--durations=20` in the slice that adds them, and the reps are reduced (never skipped) if exceeded. Simulations use fixed seeds and vectorized numpy. Nothing is skipped or marked optional.

**Reference values** (`tests/statistics/test_paired_gate.py`):
- McNemar for b=10, c=2: two-sided mid-p 0.0225, one-sided 0.0112, exact two-sided 0.0386 (4 dp).
- b + c = 0 gives p = 1.
- Newcombe 90% for a=70, b=10, c=2, d=18: [−0.1393, −0.0220] (4 dp, from this plan's computation).
- **BLOCKED:** a check against a **published** Newcombe (1998) worked example could not be written into this plan, because the paper's table is not available in the workspace and the values must not be quoted from memory. The implementing slice must transcribe the example (a, b, c, d) and bounds from the paper and cite page and table. Until then the slice records this test as BLOCKED.
- Monotonicity of the Newcombe upper bound in α′, and consistency: never NON_INFERIOR and MEANINGFUL_REGRESSION together, over a grid of tables.
- Exact sign-flip p-values on hand-enumerable vectors (n = 4, 5).
- Monte Carlo p-values within 3 standard errors of the exact value at n = 14.

**Worked example** (replaces the brief's expectation; owner decision 10). For the 80/100 vs 72/100 paired table:
- δ = 0.03 → UNDERPOWERED, outcome INCONCLUSIVE with `metric_noninferiority_not_shown` primary, and `regression_detected_underpowered` listing exact_match;
- δ = 0.01 → MEANINGFUL_REGRESSION, outcome BLOCKED with `metric_meaningful_regression`;
- the brief's "regression" at δ = 0.03 is asserted as the δ = 0 McNemar finding, not as BLOCKED.

**Seeded simulations** (2,000 reps each unless stated):
- Size at the boundary (the real type-I error of the margin test): true Δ = −δ, binary p_base = 0.8, discordance 0.2, δ = 0.05, n = 20 and 100. The false-BLOCK rate must be ≤ α + 0.015, where 0.015 is about 3 Monte Carlo SE at 2,000 reps. **[computed with the swapped Tango formula, 20,000 reps: 0.029 at n=20, 0.036 at n=100; superseded by the exact Newcombe tables in `docs/reports/R10_phase2c_slice2b.md`]**
- True Δ = 0, same settings: false-BLOCK rate ≤ α + 0.015, as requested. **[computed: 0.009 and 0.002]** This check is weak by construction, which is why the boundary test above is added.
- Detection: binary, δ = 0.05, true Δ = −0.10 (−2δ), discordance 0.2, n = 830. Detection must be ≥ 0.90. **[computed with the swapped Tango formula, 20,000 reps: 0.943; at n = 400: 0.708; superseded: the implemented Newcombe-inverted test measured 0.9523, slice 2 report]** The Newcombe-inverted test is re-measured in the slice, and the asserted threshold is fixed from that measurement before the test is committed.
- Continuous: a bounded score with true Δ = −2δ and δ = 0.05; n is fixed in the slice from a pilot simulation and recorded.
- Interval coverage of the 90% interval (Newcombe for binary; sign-flip inversion with R = 2,000 for continuous) at n = 15, 30, 100:

  | Data | Tolerance | Basis |
  |---|---|---|
  | binary | \|coverage − 0.90\| ≤ 0.03 | discrete-data oscillation |
  | continuous | \|coverage − 0.90\| ≤ 0.02 | design §4.3 E |

**Policy and engine** (`tests/policy/test_statistical_gate_rules.py`):
- each new rule matched, not matched and not_evaluated;
- precedence: an existing BLOCKED rule outranks; REVIEW (`candidate_case_failures`) outranks INCONCLUSIVE; `measurement_out_of_range` (95) is primary over `metric_comparison_unmeasurable` (97);
- an UNMEASURABLE metric never becomes ALLOWED;
- Holm over the planned family, including p = 1.0 for UNMEASURABLE metrics;
- a margin missing for a gating metric gives a `ValueError`;
- hash preservation: the existing pins at `tests/policy/test_rule_catalog.py:101-107` pass unchanged, and a gated ruleset hashes differently;
- 2.0.0 golden replay: for every subject fixture in `tests/policy/`, a policy without a gate yields the same `serialize_findings` output as before the change, captured before the edit in the same slice;
- 1.0.0 catalog lookups unchanged;
- deployer and route acceptance per version;
- shuffle determinism via `rule_evaluation_order`.

**Release production path** (`tests/release/test_statistical_gate_release.py`):
- a fixture dataset of 100 cases, because the seeded one has 10;
- the evaluation runs, the gate evidence is persisted once, and the bundle context contains its hash;
- tampering with the persisted report blocks `decide()`;
- re-running is idempotent and produces the same decision and bundle hash;
- a computation failure produces no decision;
- unpaired accounting by reason;
- evaluator identity mismatch gives UNMEASURABLE;
- below `min_effective_pairs` gives UNMEASURABLE.

**Migration 0020** (`tests/storage/`): checksum, ORM parity and insert-only repository on SQLite. PostgreSQL application is NOT TESTED without `DATABASE_URL`.

---

## 9. Implementation order

Each slice ends with:

```bash
/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe -m pytest -q --tb=short -rs <focused paths>
/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe -m pytest -q --tb=short -rs
/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe -m tools.packaging.import_check
/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe -m ruff check --isolated --select F401,F821 --no-cache <changed files>
```

It also ends with a report `docs/reports/R10_phase2c_sliceN.md` using the verification labels. The baseline before slice 1 is expected to be 2533 passed, 99 skipped.

| Slice | Content | Focused verification |
|---|---|---|
| 1 | `scale` on `MetricSemantics`, plus a registry test that every metric declares one. No behaviour change. | `tests/policy/test_metric_semantics.py tests/test_semantics_enforcement.py` |
| 2 | `statistics/paired_gate.py` (pure): McNemar mid-p, Newcombe and its inversion, studentized sign-flip test and inversion, Holm-planned classification. Reference and simulation tests; runtime measured. | `tests/statistics -q --durations=20` |
| 3 | `StatisticalGateRules`, `PolicyRules.statistical_gate`, the serializer, validation, and the environment variable. Hash pins unchanged. No engine change. | `tests/policy` |
| 4 | 3.0.0 catalog, the new category, engine version selection, the four checks, `PolicySubject.statistical_gate`, and consumers (`deployer.py`, `release_routes.py`). `rules.md` and changelog entries. The 2.0.0 golden replay is captured first. | `tests/policy tests/deployment tests/api tests/ingestion` |
| 5 | Migration 0020, the ORM model and the repository. | `tests/storage tests/migrations` (whichever contain the parity tests), plus `ai-eval-platform-migrate --check`, which is BLOCKED without `DATABASE_URL` |
| 6 | `release/statistical_gate.py`: pairing and accounting, snapshot context, persistence, `decide()` verification, fail-closed paths, and the production-path tests. | `tests/release tests/api/test_release_routes.py` |
| 7 | Phase report, STATUS_REPORT/CLAUDE.md ledger updates if the owner wants them, and the final full suite. | full suite |

Slices 1–3 change no decision. Slice 4 changes decisions only for rulesets that configure a gate, and none do by default. Slice 6 makes the gate live for such rulesets.

---

## 10. Owner decisions

Each with a recommendation.

1. **Margins δ_m.** Fixed before seeing data, each one a new policy version. Recommended:

   | Metric | δ | Notes |
   |---|---|---|
   | exact_match | 0.05 | ≈ 300 pairs for 80% power at π_d 0.12. 0.03 needs ≈ 820. |
   | tool_usage | 0.05 | |
   | semantic_similarity | 0.05 | On the [−1, 1] scale, 2.5% of its range. |
   | retrieval | 0.05 | |
   | citation | 0.05 | |
   | groundedness | not gated until Phase 3 (decision 6) | If gated: 0.05. |
   | latency | not eligible | |

2. **α:** 0.05 one-sided, which gives 90% two-sided intervals. Holm for blocking claims; intersection-union with no correction for ALLOWED.
3. **Minimum effective pairs:** 15 (§5.1), with the n=15 coverage simulation as acceptance.
4. **Paired binary interval:** Newcombe hybrid score (method 10), with the margin test obtained by inverting it. McNemar mid-p for the δ = 0 finding only. Alternative: Bonett-Price, or Tango's score test and interval.
5. **Gating metric without a margin:** a `PolicyRules` validation error. There is never a default margin. This agrees with the stated preference.
6. **LLM-judge metrics before Phase 3:** UNMEASURABLE (`judge_not_validated`) when gated, which means INCONCLUSIVE. Do not gate groundedness in the first 3.0.0 policy; keep its 2.0.0-style threshold.
7. **Shipping:** 3.0.0 ships alone. Later phases (clustering, judge registry) get their own semantics version, so each change of meaning is attributable in decisions and in the changelog. This avoids the "cannot be distinguished" situation recorded for 2.0.0 slices 1–2.
8. **Unpaired cases:** `max_unpaired_fraction = 0.0`. Any unpaired gating case makes the metric UNMEASURABLE, consistent with `min_measurement_success_ratio = 1.0`.
9. **Deployability of 2.0.0 decisions after 3.0.0 ships:** keep 2.0.0 deployable for policies without a gate. The deployer accepts {2.0.0, 3.0.0} and validates against each version's catalog. Alternatively, accept only 3.0.0 once a gated policy is the deployment default.
10. **Correct the 80/100 vs 72/100 test expectation:** at δ = 0.03 the framework yields UNDERPOWERED → INCONCLUSIVE, with the δ = 0 McNemar regression recorded. BLOCKED needs δ ≤ 0.022; the test uses 0.01 (§0.2, §8).
11. **Independent fallback:** never gates. Unpairable gives UNMEASURABLE. Independent comparisons are reporting-only.
12. **No baseline (first release of an agent) under a gated policy:** UNMEASURABLE (`no_baseline`), which gives INCONCLUSIVE. Alternatively, an explicit first-release policy without a gate.
13. **Case-level pass rate as a metric:** the 2.0.0 pass rate is a composite of exact_match, latency and tool_usage verdicts (`evaluation/service.py:55-86`). Recommendation: do not gate the composite in 3.0.0; gate the underlying metrics individually and record the composite descriptively.

---

## Verification of this plan

| Item | Label |
|---|---|
| Current-state claims in §0–§1 with file:line references | INSPECTED ONLY |
| Numerical values marked [computed] | Computed with read-only in-memory commands; not tests. NOT TESTED as product behaviour. |
| Published Newcombe reference example | BLOCKED: the source table is not available in the workspace and must not be quoted from memory. |
| Test suite | NOT TESTED (not required for this step and not run) |
| This document as a whole | INSPECTED ONLY |

---

## 0c. Owner decisions and amendments (2026-12-22)

OWNER DECISIONS
1. Margins recommended for the first gated policy: exact_match, tool_usage, semantic_similarity, retrieval, citation = 0.05. Documentation only, never code defaults. groundedness and latency are not gated.
2. alpha 0.05 one-sided. Holm over the planned family for blocking; intersection-union for ALLOWED.
3. min_effective_pairs 15.
4. Newcombe method 10 with phi correction; margin test by inverting it. McNemar mid-p only for the delta=0 finding.
5. A gating metric without a margin is a validation error.
6. A gated LLM-judge metric is UNMEASURABLE (judge_not_validated).
7. 3.0.0 ships alone.
8. max_unpaired_fraction 0.0.
9. The deployer and the release route accept {2.0.0, 3.0.0}, each validated against its own catalog.
10. The 80/100 vs 72/100 example is UNDERPOWERED -> INCONCLUSIVE at delta 0.03, with the delta=0 regression recorded, and BLOCKED at delta 0.01.
11. The independent design never gates.
12. No baseline under a gated policy is UNMEASURABLE (no_baseline). A first release uses an explicit ungated policy; document it.
13. The composite case pass rate is descriptive only in 3.0.0.

AMENDMENTS
A1. Published Newcombe reference (resolves the BLOCKED item): Statistics in Medicine 1998;17:2635-2650, Table III, method 10, 95% limits. Cells (e, f, g, h) = both positive, first only, second only, neither; difference = (f - g)/n.
  (36,12,2,0): 0.0569 to 0.3404
  (20,12,2,16): 0.0562 to 0.3292
  (54,0,0,0): -0.0664 to 0.0664
  (0,30,0,0): 0.8395 to 1.0
  Cross-check from the ratesci R vignette: (1,1,7,12): -0.507 to -0.0256.
  The phi correction: when eh - fg > 0, the numerator is max(eh - fg - n/2, 0); otherwise eh - fg; phi = 0 when a marginal is zero. These values were reproduced independently with that rule. Assert to the printed precision.
A2. Binary simulation acceptance, 90% interval: coverage >= 0.87 at n = 15, 30, 100, 400. No upper limit: coverage near 0.99 at small n with few discordant pairs is expected.
A3. At true Delta = -delta, delta = 0.05, discordance in {0.05, 0.12, 0.2}, baseline 0.8: test BOTH error rates, false MEANINGFUL_REGRESSION and false NON_INFERIOR. Each <= 0.05 + 3 Monte Carlo SE, plus an allowance of 0.01 for discreteness. False NON_INFERIOR matters most, because it leads to a false ALLOWED.
A4. Continuous metrics: a check of the studentized sign-flip test at the margin showed false NON_INFERIOR of about 0.21 at n=15, 0.17 at n=30 and 0.09 at n=100 when 10% of cases lose 0.5 and the rest are nearly unchanged. Therefore add StatisticalGateRules.min_pairs_continuous_noninferiority: int = 100, validated >= 100. Below it a bounded_continuous metric can never be NON_INFERIOR; it is UNDERPOWERED with reason continuous_sample_too_small_for_noninferiority. MEANINGFUL_REGRESSION remains possible from min_effective_pairs. Simulate symmetric, skewed (as above) and coarse-grid differences. Acceptance: at n >= 100 false NON_INFERIOR is <= 0.07 for symmetric and <= 0.12 for skewed; false MEANINGFUL_REGRESSION <= 0.07 for both. Report the measured skewed value as a known limitation. Do not claim nominal error control for skewed data.
A5. Document as a limitation: identical continuous scores on every pair have zero variance and give UNDERPOWERED, never NON_INFERIOR.
A6. In A2 to A4, if an acceptance limit fails, first check for a bug. If the code is correct, report TESTED AND FAILED with the number and stop before slice 3.

---

## 0d. Slice 2 decision (2026-12-22)

DECISION D1 (binary non-inferiority)
- A binary metric is NON_INFERIOR only if BOTH hold: the Newcombe lower bound > -delta, AND Tango's score test rejects H0: Delta <= -delta at one-sided alpha.
- MEANINGFUL_REGRESSION stays on the Newcombe inversion only. Do not use Tango for blocking.
- Reason: exact enumeration by the reviewer over 136 cells (delta 0.03/0.05/0.10, baseline 0.8/0.95, n 15 to 800, discordance 0.03 to 0.2) gave these worst-case rates. False NON_INFERIOR: Newcombe 0.0739, Tango 0.0601, Bonett-Price 0.0862. False MEANINGFUL_REGRESSION: Newcombe 0.0505, Tango 0.0876, Bonett-Price 0.0469. Requiring both cannot exceed the smaller rate in any cell, and keeps NON_INFERIOR and MEANINGFUL_REGRESSION mutually exclusive.
- This rule was chosen after seeing operating characteristics, not after seeing any release data. Say so in the report.

SLICE 2b
1. Snapshot the slice 2 files first.
2. Tango statistic with b = baseline only, c = candidate only, L = -delta:
   A = 2n; B = -c - b + (2n - c + b)L; C = -b L (1 - L); q = (sqrt(B^2 - 4AC) - B) / (2A)
   z = (c - b - nL) / sqrt(n (2q + L(1 - L)))
   Reject for NON_INFERIOR when z > z_(1-alpha). Verify the formula against Tango (1998), Statistics in Medicine 17:891-908 if you can access it; otherwise label that check NOT TESTED.
   Reviewer values to reproduce: for (b, c, n) = (10, 2, 100), Phi(z) = 0.0628 at L = -0.03 and 0.0193 at L = -0.01. With b = c = 0 and L = -0.05, 1 - Phi(z) = 0.0524 at n = 50 and 0.0490 at n = 52.
   The plan section 0 quotes Tango p = 0.0903 for the first case, while its removed draft had z = -1.5319 (p = 0.0628). Find out which is right, explain the difference, and correct the plan. If you cannot reproduce the reviewer values, stop and report both.
3. Store the Tango p-value in the binary estimate and use both conditions in classify_gate. Set METHOD_VERSION to "paired-gate/2".
4. Replace the Monte Carlo A3 cells with exact enumeration of the same 12 cells. This is an authorised change, because exact values are stricter evidence than a seed. Limits: false NON_INFERIOR <= 0.055 and false MEANINGFUL_REGRESSION <= 0.055. Add exact cells for delta 0.03 and 0.10 with a limit of 0.065. Keep the old 0.07075 result in the slice 2 report as history. Do not move these limits; if one fails, stop and report.
5. Check that classify_gate cannot combine an estimate computed with one alpha or margin with a GateMetricInput using another. If it can, make it refuse with ValueError, with a test.
6. Report exact power at true Delta = 0 for n = 60, 100, 200, 300, 400. Update the reports and the summary.

## 0e. Slice 7 decisions (2026-12-22)

D2. No silently ungated metric.
- Problem: under 3.0.0, a release-critical score metric that is not in gating_metrics can regress against the baseline with no finding, because pass_rate_regression and statistical_metric_regression are retired.
- Add StatisticalGateRules.statistically_ungated_metrics (frozenset, default empty, sorted when serialized). It must not overlap gating_metrics, and its names must be registered metrics.
- Every release-critical metric with is_score that is neither gated nor listed there makes statistical_gate_configuration_invalid match (BLOCKED), naming the metric. The waived metrics are recorded in the decision details.
- 3.0.0 has never been used for a real decision, so amend it in place and say so in the changelog. 2.0.0 behaviour, hashes and golden output must not change.
- Failing-first tests: undecided metric blocks; waived metric does not; overlap is rejected; the waiver is visible in the decision.

D3. Failed cases under a gated policy.
- Problem: review_on_candidate_case_failure defaults to True, so any failed candidate case gives REVIEW and an unchanged agent with an 80% pass rate can never be ALLOWED.
- Do not change the default. Document in rules.md that a gated policy should set it to False explicitly, and why this is safe only together with D2 and the absolute thresholds.
- Check whether the environment configuration can set it. If not, report that as a gap; do not add a variable.
- Add an end-to-end test: 100 cases, baseline and candidate both at 80% on the same cases, review disabled, thresholds met, gives ALLOWED under 3.0.0. The same data with review enabled gives REVIEW.

D4. Route catalog check for 2.0.0: leave as is. Document that the deployer performs the check.

D5. Tenant guard: inspect how other tenant-owned tables are protected (migration 0014 and later). If comparable tables have a guard trigger, add the same to 0020, which has not been applied anywhere yet; verify that first by inspection and state the evidence. If they do not, leave it and say so.

D6. PostgreSQL verification.
- Use only a new disposable PostgreSQL 17 container with its own name, port and random password, never an existing container, volume or database. The aidledger-c1 project belongs to another application: do not touch it.
- Apply all migrations from empty, run migrate --check, then the PostgreSQL-marked tests including the 0020 parity tests. Then remove only the container you created. Do not print the password or the full DATABASE_URL.
- If Docker is unavailable, report BLOCKED with the exact reason. Do not install anything.
- If a test fails on PostgreSQL, say whether it also concerns code from before Phase 2c. Fix it only if Phase 2c caused it.

FINISH
- Focused tests, ruff, one full suite, import_check.
- Update CLAUDE.md only where it is now factually wrong (migration count and the statistical gate in the "Implemented and not wired" section). Show the diff in the report.
- Write docs/reports/R10_phase2c_slice7.md and update the summary. Then stop. Do not enable the gate and do not start Phase 2b or Phase 3.
