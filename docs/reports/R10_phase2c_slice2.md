# R10 Phase 2c Slice 2: paired gate statistics (pure functions)

Date: 2026-12-22. Plan: `docs/reports/R10_phase2c_plan.md` §2, §3, §8 and §0c (decisions 2, 3, 4, 10; amendments A1–A6). Interpreter: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe`. No Git, no installs.

**Result: TESTED AND FAILED on one acceptance cell of A3.** The code was checked for a bug and none was found (see "A3 failure analysis"). As A6 requires, this report records the number and work stops before slice 3. Slices 3–6 were not started.

**History note (added 2026-12-22, slice 2b):** this report is kept as the record of the first attempt, including the Monte Carlo A3 result of 0.07075. The owner then took decision D1 (plan §0d): binary NON_INFERIOR requires both Newcombe L > −δ and Tango's score test. The Monte Carlo A3 cells were replaced by exact enumeration, and `METHOD_VERSION` became `paired-gate/2`. See `docs/reports/R10_phase2c_slice2b.md` for the current state. The A3 tables below describe the slice 2 code (Newcombe only) and no longer describe the module.

## What was built

New module `src/ai_eval_platform/statistics/paired_gate.py`. It contains pure functions and frozen pydantic models, with no database access.

| Function / model | Purpose |
|---|---|
| `mcnemar_mid_p(regressions, improvements)` | Two-sided mid-p, one-sided (regression direction) mid-p and two-sided exact p. b + c = 0 gives p = 1. |
| `newcombe_paired_interval`, `newcombe_bounds_array` | Newcombe (1998) method 10 hybrid score interval for a paired difference, with the φ correction from A1. Cells are (both, first only, second only, neither), and the difference is (first only − second only)/n. The gate uses first = candidate and second = baseline. Wilson bounds are vectorised and equal `statistics.confidence.wilson_interval` (tested). |
| `newcombe_margin_p_values`, `newcombe_margin_p_values_array` | Margin test by inverting the same interval: one-sided p for H0: Δ ≥ −δ, plus its complement, found by bisection over z. Δ̂ = −δ gives 0.5. |
| `binary_paired_estimate` | Builds the table from paired 0.0/1.0 vectors. Any other value raises `scale_violation`. Returns `BinaryPairedEstimate`. |
| `sign_matrix`, `signflip_p_values`, `continuous_paired_estimate` | Studentized sign-flip test. Exact enumeration when n ≤ `exact_max_pairs`, otherwise Monte Carlo from `Generator(PCG64(seed))` with p = (1 + count)/(1 + R). The interval is obtained by inversion using the same sign matrix (common random numbers). Zero variance gives no interval and no p-values (A5). Returns `ContinuousPairedEstimate`. |
| `classify_gate` | Per-metric status in the plan's order: UNMEASURABLE (given reasons, `no_estimate`, `scale_violation`, `effective_pairs_below_minimum`), then UNDERPOWERED for zero variance, then NON_INFERIOR, then MEANINGFUL_REGRESSION, else UNDERPOWERED. Details below. |

How `classify_gate` decides:
- **NON_INFERIOR.** Binary: Newcombe L > −δ, unadjusted (intersection-union). Continuous: the one-sided p for Δ > −δ is < α **and** n ≥ `min_pairs_continuous_noninferiority` (A4).
- **MEANINGFUL_REGRESSION.** The Holm-adjusted margin p is < α. The Holm family is the planned family: UNMEASURABLE and zero-variance metrics enter with p = 1.0.
- **UNDERPOWERED reason codes:** `noninferiority_not_shown`, `continuous_sample_too_small_for_noninferiority` or `no_variation_in_paired_differences`.
- **δ = 0 finding.** `regression_detected` is the Holm-adjusted δ = 0 p (McNemar mid-p for binary, sign-flip for continuous) being < α. It is recorded without changing the status.
- **Limitations.** Every result carries the independence limitation; continuous results also carry the symmetry limitation.

`METHOD_VERSION = "paired-gate/1"`. `holm_adjust` is reused from `statistics/comparison.py`. No existing file was modified in this slice.

## Tests

- `tests/statistics/test_paired_gate.py`, 35 tests:
  - McNemar reference values (b=10, c=2: mid-p two-sided 0.0225, one-sided 0.0112, exact 0.0386), the degenerate cases, and the one-sided direction;
  - the **published Newcombe 1998 Table III method 10 values (A1)**, asserted to the printed precision, plus the ratesci cross-check (1,1,7,12) → −0.507 to −0.0256;
  - Wilson equivalence;
  - monotonicity of the upper bound in z;
  - the worked example: 90% [−0.1393, −0.0220], margin p 0.0777 at δ = 0.03 → UNDERPOWERED with `regression_detected`, margin p 0.0241 at δ = 0.01 → MEANINGFUL_REGRESSION (decision 10);
  - zero-discordance NON_INFERIOR at n = 500;
  - NI and MR mutual exclusion over a grid;
  - `scale_violation`;
  - exact sign-flip against brute-force enumeration;
  - Monte Carlo against exact within 3 SE;
  - seed determinism;
  - continuous interval/test consistency;
  - zero variance → UNDERPOWERED (A5);
  - the n < 100 continuous NI floor, with MR still possible;
  - large-n continuous NI;
  - `effective_pairs_below_minimum`;
  - unmeasurable reasons override the estimate;
  - scale mismatch;
  - the planned Holm family (a metric that is MR alone becomes UNDERPOWERED when an UNMEASURABLE metric joins the family, adjusted p = 2p);
  - sorting and limitations;
  - duplicate refusal;
  - JSON round-trip.
- `tests/statistics/test_paired_gate_simulation.py`, 42 tests: A2 coverage (24), A3 error rates (12), Δ = 0 false block (2), detection (1) and A4 continuous (3).

Runtime of both files: 45.22 s (≤ 60 s). One test was rewritten for speed only: the mutual-exclusion grid is vectorised and checks the same 36 tables and 3 margins. That cut the runtime from 62.46 s to 45 s.

## Simulation tables

All values were produced by the tests' own helpers and seeds (`/tmp/claude-1000/s/210005207869/scratchpad/p2c_s2_tables.log`). Binary runs use 4,000 reps with baseline rate 0.8. The A3 limit is 0.05 + 3·√(0.05·0.95/4000) + 0.01 = **0.0703**.

**A2: 90% Newcombe coverage** (limit ≥ 0.87)

| discordance | true Δ | n=15 | n=30 | n=100 | n=400 |
|---|---|---|---|---|---|
| 0.05 | 0.00 | 0.9992 | 0.9920 | 0.9465 | 0.9143 |
| 0.05 | −0.05 | 0.9995 | 0.9972 | 0.9545 | 0.9055 |
| 0.12 | 0.00 | 0.9840 | 0.9577 | 0.9155 | 0.9065 |
| 0.12 | −0.05 | 0.9845 | 0.9480 | 0.9205 | 0.9147 |
| 0.20 | 0.00 | 0.9505 | 0.9287 | 0.9008 | 0.9115 |
| 0.20 | −0.05 | 0.9525 | 0.9307 | 0.9103 | 0.9127 |

All 24 cells pass. TESTED AND PASSED.

**A3: error rates at true Δ = −δ = −0.05** (false NON_INFERIOR / false MEANINGFUL_REGRESSION; limit 0.0703 each)

| discordance | n=15 | n=30 | n=100 | n=400 |
|---|---|---|---|---|
| 0.05 | 0.0000 / 0.0018 | 0.0000 / 0.0040 | 0.0355 / 0.0123 | **0.0707 (0.07075)** / 0.0293 |
| 0.12 | 0.0150 / 0.0073 | 0.0382 / 0.0187 | 0.0500 / 0.0403 | 0.0568 / 0.0428 |
| 0.20 | 0.0318 / 0.0135 | 0.0385 / 0.0283 | 0.0488 / 0.0473 | 0.0445 / 0.0485 |

11 of 12 cells pass. The cell at discordance 0.05, n = 400 fails on false NON_INFERIOR: 0.07075 > 0.0703. **TESTED AND FAILED.**

**Other binary checks**
- True Δ = 0, discordance 0.2: false BLOCK is 0.0065 at n = 20 and 0.0015 at n = 100. TESTED AND PASSED.
- Detection at Δ = −2δ = −0.10, discordance 0.2, n = 830: 0.9523 (asserted ≥ 0.80). TESTED AND PASSED.

**A4: continuous studentized sign-flip at the margin** (2,000 reps, R = 1,000; raw test before the n ≥ 100 NI floor)

| data | n=15 | n=30 | n=100 |
|---|---|---|---|
| symmetric | 0.0495 / 0.0540 | 0.0590 / 0.0465 | 0.0540 / 0.0425 |
| skewed (10% lose 0.5) | 0.1995 / 0.0160 | 0.1860 / 0.0110 | 0.0810 / 0.0285 |
| coarse grid {−0.25, 0, 0.25} | 0.0360 / 0.0555 | 0.0435 / 0.0480 | 0.0455 / 0.0460 |

At n = 100 all three acceptance limits pass (NI ≤ 0.07 symmetric and coarse, ≤ 0.12 skewed; MR ≤ 0.07). TESTED AND PASSED. Below 100 pairs a continuous metric cannot be NON_INFERIOR, by construction and as tested. **Known limitation:** skewed false NON_INFERIOR is **0.081 at n = 100**. That is above the nominal 0.05; nominal error control is not claimed for skewed data.

## A3 failure analysis (A6: bug check first)

1. **Implementation check.** The interval reproduces all four published Newcombe (1998) Table III method 10 values and the ratesci cross-check to the printed precision. The Wilson component equals the existing `wilson_interval` to 1e−12. The upper bound is monotone in z over a grid of 1,295 tables. The φ rule is the one given in A1.
2. **Exact computation.** The multinomial over all tables was enumerated, so this number has no Monte Carlo noise. Read-only command; not a test:

   | discordance | n | exact false NON_INFERIOR | exact false MEANINGFUL_REGRESSION |
   |---|---|---|---|
   | 0.05 | 100 | 0.0385 | 0.0115 |
   | 0.05 | 400 | **0.0614** | 0.0307 |
   | 0.12 | 100 | 0.0485 | 0.0390 |
   | 0.12 | 400 | 0.0519 | 0.0447 |
   | 0.20 | 100 | 0.0492 | 0.0460 |
   | 0.20 | 400 | 0.0504 | 0.0483 |

3. **Conclusion.** The code is correct. The failure is a property of Newcombe method 10 at low discordance: at discordance 0.05 the candidate never fixes a case, so c = 0 structurally, and the exact false NON_INFERIOR rate at n = 400 is 0.0614. That exceeds the nominal 0.05 plus the 0.01 discreteness allowance. The seeded Monte Carlo estimate (0.07075, about 2.5 SE above the exact value) crosses the 0.0703 limit.

   False NON_INFERIOR is the error that leads to a false ALLOWED, so this is the error the owner flagged as most important. Changing the seed would make the test pass, but it would not change the true rate, so the seed was not changed. The limit and the reference values were not changed either.

## Options for the owner (not acted on)

- **Accept** the 0.0614 exact rate in this regime, and replace the Monte Carlo cell with an exact-enumeration assertion at a stated limit.
- **Switch** the binary non-inferiority interval to one with better one-sided behaviour at low discordance, for example Tango's score interval or Bonett-Price, and re-run A2/A3.
- **Use a stricter level** for the NON_INFERIOR side only, for example 1 − 2α′ with α′ < α, at a cost in power.

## Verification

| Check | Label | Evidence |
|---|---|---|
| Failing first | TESTED AND FAILED (intended) | Both new test files failed collection with an ImportError before the module existed (`p2c_s2_failing.log`). |
| `tests/statistics/test_paired_gate.py` | TESTED AND PASSED | 35 of 35 pass. |
| `tests/statistics/test_paired_gate_simulation.py` | TESTED AND FAILED | 41 of 42 pass; `test_binary_error_rates_at_the_margin[0.05-400]` fails (0.07075 > 0.0703). Both files: `1 failed, 76 passed in 45.22s` (`p2c_s2_focused_final.log`). |
| ruff F401/F821 on the new files | TESTED AND PASSED | `All checks passed!` after removing an unused `sqrt` import that ruff reported. |
| Full suite after slice 2 | TESTED AND FAILED | `2 failed, 2620 passed, 99 skipped in 1171.19s`. Failures: the A3 cell above, and the pre-existing environmental benchmark `test_http_middleware_overhead_is_reported_and_bounded` (1070429 ns against < 1000000; see the slice 1 report). 2620 = 2532 baseline passes + 12 slice 1 + 76 slice 2. No other regression (`p2c_s2_full.log`). |
| 99 skips | NOT TESTED | All are `DATABASE_URL` / `KAFKA_*` skips. |

## Files

New:
- `src/ai_eval_platform/statistics/paired_gate.py`
- `tests/statistics/test_paired_gate.py`
- `tests/statistics/test_paired_gate_simulation.py`
- this report

No existing file was modified in this slice. Snapshot directory: `/mnt/c/Users/user/R10_2c_snapshots/slice2/` (new-file list only).

**Choice made without the owner:** the new files were kept, including the failing test, so the evidence stays reproducible. A6 asks for a report and a stop, not a removal. Nothing imports `paired_gate` yet, so no runtime path is affected. If the owner prefers a green tree before deciding, deleting the three new files and this report restores the pre-slice-2 state exactly.
