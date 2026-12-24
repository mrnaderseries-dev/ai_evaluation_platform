# R10 Phase 2c Slice 2b: Tango non-inferiority condition (decision D1)

Date: 2026-12-22. Plan: `docs/reports/R10_phase2c_plan.md` §0c and §0d. Interpreter: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe`. No Git, no installs.

**Result: TESTED AND PASSED.** Every exact acceptance cell is within its limit.

## Decision applied

D1: a binary metric is NON_INFERIOR only if the Newcombe lower bound is > −δ **and** Tango's score test rejects H0: Δ ≤ −δ at one-sided α. MEANINGFUL_REGRESSION still uses the Newcombe inversion only.

As the owner requires, this report states that **the rule was chosen after seeing operating characteristics (exact error rates), not after seeing any release data.** No release data exists for the gate yet.

## Tango formula: which value is right

Formula used (owner, §0d), with b = baseline only, c = candidate only and L = −δ:

A = 2n; B = −c − b + (2n − c + b)L; C = −bL(1 − L); q = (√(B² − 4AC) − B)/(2A); z = (c − b − nL)/√(n(2q + L(1 − L))).

The one-sided non-inferiority p-value is 1 − Φ(z).

| Check | Result | Label |
|---|---|---|
| Reviewer values | (b, c, n) = (10, 2, 100): Φ(z) = 0.0628 at L = −0.03 (z = −1.5319) and 0.0193 at L = −0.01. b = c = 0, L = −0.05: 1 − Φ(z) = 0.0524 at n = 50 and 0.0490 at n = 52. All four reproduced to 4 dp. | TESTED AND PASSED (`test_tango_reproduces_the_reviewer_lower_tail_values`, `test_tango_without_discordance_reproduces_the_reviewer_values`) |
| Derivation | Under H0, p_c = p_b + L. The log-likelihood b·log p_b + c·log(p_b + L) + (n − b − c)·log(1 − 2p_b − L) has the score equation 2n·p² + (−b − c + (2n − c + b)L)·p − bL(1 − L) = 0, which is exactly the owner's A, B, C. Its root q is the restricted MLE of the baseline-only probability, and n(2q + L(1 − L)) is n² times the null variance of (c − b)/n. | INSPECTED ONLY (derivation) |
| Closed form against numerical MLE | For 5 tables, including the worked example and b = c = 0, the closed-form q equals bounded numerical maximisation of the constrained likelihood to 1e−6. During diagnosis the agreement was 1e−8. | TESTED AND PASSED (`test_tango_restricted_estimate_is_the_constrained_maximum_likelihood`) |
| Against Tango (1998), Statistics in Medicine 17:891–908 | The paper is not available in the workspace and was not fetched. | NOT TESTED |

**Why the plan said 0.0903.** The plan's computation used B = −b − c + (2n − b + c)L and C = −cL(1 − L), i.e. b and c swapped inside B and C. That root is not the restricted MLE of p_b (its q was 0.085172 against the true MLE of 0.068716 for the worked example at L = −0.03), so the variance in the denominator was wrong and z came out as −1.3390 (p = 0.0903) instead of −1.5319 (p = 0.0628). The reviewer's value is right.

The plan has been corrected:
- §0.2: 0.0903 → 0.0628, and the δ = 0.02 value 0.0498 → 0.0351;
- §8: the two "[computed with Tango]" simulation notes are marked as produced with the swapped formula and superseded.

## Changes

`src/ai_eval_platform/statistics/paired_gate.py`:
- New functions:
  - `tango_noninferiority_p` and `tango_noninferiority_p_array` (vectorised);
  - `tango_restricted_baseline_only_probability`.
- `BinaryPairedEstimate` gains `p_noninferiority_tango` and `noninferiority_test_method = "tango_score"`.
- `classify_gate`:
  - binary NON_INFERIOR requires `lower > −δ` and `p_noninferiority_tango < α`;
  - it raises `ValueError` when an estimate's margin or alpha (from its `confidence_level`) differs from the `GateMetricInput` margin or the gate's alpha. Before this change it silently accepted the mismatch (step 5).
- `METHOD_VERSION = "paired-gate/2"`.

Tests:
- `tests/statistics/test_paired_gate.py`:
  - added: Tango reviewer values (4), restricted MLE (5), the stored Tango p (1), "both conditions" (n = 50 fails Tango, n = 52 passes; 1), and margin and alpha mismatch refusal (2);
  - **changed assertion:** `test_method_version_is_pinned` now expects `"paired-gate/2"`. The owner ordered this version change.
- `tests/statistics/test_paired_gate_simulation.py`:
  - **replaced** the Monte Carlo A3 test (`test_binary_error_rates_at_the_margin`, 12 cells, limit 0.0703) with exact enumeration `test_binary_exact_error_rates_at_the_margin` (same 12 cells, limits 0.055/0.055), as the owner authorised;
  - added `test_binary_exact_error_rates_at_other_margins` (δ = 0.03 at discordance 0.05/0.12/0.2, and δ = 0.10 at discordance 0.12/0.2, each at n = 15/30/100/400, limit 0.065);
  - added `test_the_inverted_margin_test_rejects_exactly_when_the_upper_bound_is_below_the_margin`.
  - The A2 coverage, Δ = 0, detection and A4 tests are unchanged.

**Choices made without the owner:**
1. **δ = 0.10 cells exclude discordance 0.05.** True Δ = −0.10 is impossible when discordance is only 0.05, because candidate-only would be (0.05 − 0.10)/2 < 0.
2. **Exact enumeration** truncates each binomial factor at a tail probability of 1e−13 and asserts that the enumerated mass exceeds 1 − 1e−9.
3. **Interval indicator for MEANINGFUL_REGRESSION in the exact tests.** The exact tests evaluate MEANINGFUL_REGRESSION as "90% Newcombe upper bound < −δ". Given the monotonicity of the upper bound in z, which is tested, this is equivalent to "Newcombe-inverted p < α". A new test asserts the equivalence over every table at n = 60 for δ = 0.03/0.05/0.10. This removed an 80-step bisection per table and brought the runtime from 466.88 s to 37.67 s. The production code still computes the p-value, because Holm needs it.

## Exact results (baseline 0.8, true Δ = −δ; false NON_INFERIOR / false MEANINGFUL_REGRESSION)

| δ | discordance | n=15 | n=30 | n=100 | n=400 | limit |
|---|---|---|---|---|---|---|
| 0.05 | 0.05 | 0.0000 / 0.0010 | 0.0000 / 0.0033 | 0.0371 / 0.0115 | **0.0355** / 0.0307 | 0.055 |
| 0.05 | 0.12 | 0.0117 / 0.0063 | 0.0270 / 0.0163 | 0.0478 / 0.0390 | 0.0497 / 0.0447 | 0.055 |
| 0.05 | 0.20 | 0.0272 / 0.0193 | 0.0379 / 0.0307 | 0.0492 / 0.0460 | 0.0503 / 0.0483 | 0.055 |
| 0.03 | 0.05 | 0.0003 / 0.0022 | 0.0044 / 0.0049 | 0.0392 / 0.0212 | 0.0467 / 0.0338 | 0.065 |
| 0.03 | 0.12 | 0.0106 / 0.0130 | 0.0260 / 0.0229 | 0.0451 / 0.0422 | 0.0489 / 0.0465 | 0.065 |
| 0.03 | 0.20 | 0.0295 / 0.0307 | 0.0376 / 0.0365 | 0.0475 / 0.0450 | 0.0499 / 0.0487 | 0.065 |
| 0.10 | 0.12 | 0.0182 / 0.0045 | 0.0351 / 0.0109 | 0.0466 / 0.0281 | 0.0472 / 0.0400 | 0.065 |
| 0.10 | 0.20 | 0.0395 / 0.0141 | 0.0400 / 0.0236 | 0.0492 / 0.0407 | 0.0499 / 0.0470 | 0.065 |

The cell that failed in slice 2 (δ = 0.05, discordance 0.05, n = 400) now has exact false NON_INFERIOR 0.0355, against 0.0614 for Newcombe alone. Maxima: false NON_INFERIOR 0.0503 and false MEANINGFUL_REGRESSION 0.0487. Source: `/tmp/claude-1000/s/210005207869/scratchpad/p2c_s2b_tables.log`.

## Exact power at true Δ = 0 (P(NON_INFERIOR), δ = 0.05, baseline 0.8)

| discordance | n=60 | n=100 | n=200 | n=300 | n=400 |
|---|---|---|---|---|---|
| 0.05 | 0.3869 | 0.5842 | 0.8853 | 0.9728 | 0.9944 |
| 0.12 | 0.2557 | 0.3966 | 0.6312 | 0.7882 | 0.8839 |
| 0.20 | 0.1998 | 0.2890 | 0.4684 | 0.6106 | 0.7192 |

At the recommended δ = 0.05, an unchanged candidate is ALLOWED with probability ≥ 0.8 only from about n = 200 (discordance 0.05) to more than 400 (discordance 0.2). Below that, most unchanged releases are INCONCLUSIVE. That is fail-closed, as designed.

## Verification

| Check | Label | Evidence |
|---|---|---|
| Failing first | TESTED AND FAILED (intended) | Both test files failed collection because the new Tango names could not be imported (`p2c_s2b_failing.log`). |
| Both statistics test files after the change | TESTED AND PASSED | `111 passed in 37.67s` (≤ 60 s). |
| ruff F401/F821 on the three files | TESTED AND PASSED | `All checks passed!` |
| Full suite | NOT TESTED in this slice | Per the owner, the full suite runs after slices 4 and 6 only. |

## Snapshot

`/mnt/c/Users/user/R10_2c_snapshots/slice2b/` holds the slice 2 versions of:
- `paired_gate.py`;
- both test files;
- the plan, the slice 2 report and the summary.

New file: this report.
