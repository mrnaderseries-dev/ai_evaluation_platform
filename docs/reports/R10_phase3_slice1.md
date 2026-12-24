# R10 Phase 3 slice 1: pure rate and answer-outcome rules

Date: 2026-12-23. Plan: `docs/reports/R10_phase3_plan.md`, sections 5 and 9, plus section 14. Rules: `docs/reports/R10_phase2c_plan.md` section 0c.
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/3_slice1/` holds the plan's original and `NEW_FILES.txt`.
- **Not changed:** `cases/`, `policy/`, `release/`, migrations and `statistics/`. Slices 2 to 4 were not started.

## Result

| Item | Label |
|---|---|
| Step 0: section 14 (F1–F4) appended, affected passages corrected in place | INSPECTED ONLY (documentation; 33 "Corrected (14.Fn)" markers; 964 lines) |
| `validation/rates.py`: PASS when `upper <= limit`, BREACH when `lower > limit`, otherwise UNDECIDED; zero denominator UNDECIDED; confidence keyword-only with no default | TESTED AND PASSED (failing first) |
| Both false-accept calculations (E3), false reject over every good answer not accepted (E2), ERROR refused as incomplete (E4), EXCLUDED_UNCLEAR in no denominator (E5) | TESTED AND PASSED (failing first) |
| Minimum sizes 73 / 35 / 22 / 22 calculated by formula, asserted in tests, absent from the code | TESTED AND PASSED |
| Worked examples of 5.7, both boundaries, zero errors on 10 bad answers giving UNDECIDED | TESTED AND PASSED |
| Pilot scorer and module agree on FAILS versus BREACH (limits 0.05/0.10/0.15, n 1–60, every k) | TESTED AND PASSED |
| No caller; pure imports | TESTED AND PASSED |
| Focused suites (`tests/validation`, `tests/evaluation/test_claim_support_judge.py`, case isolation) | TESTED AND PASSED: `438 passed` |
| Ruff | TESTED AND PASSED |
| Full suite without `DATABASE_URL`, after the final change | TESTED AND PASSED: `3653 passed, 106 skipped in 750.12s` |
| `import_check` | TESTED AND PASSED: 276 of 276 (3 new modules), `RESULT: OK` |

## Step 0: plan additions

Section 14 holds F1–F4 verbatim with what each one changes. The affected passages are corrected in place.

| Addition | Corrected passages |
|---|---|
| **F1: nullable kappa with status.** `cohen_kappa` becomes nullable, with a new `cohen_kappa_status` column (`DEFINED` / `UNDEFINED_EXPECTED_AGREEMENT_ONE`). | 3.2 (columns and constraint), 5.3, 6.1, 6.3 row 10, 7.1 item 3, 8.1, 8.2 |
| **F2: risk assignment.** It is fixed at registration and has its own `risk_assignment_content_hash`. It is not part of the item-set hash. Records copy it, and a mismatch has the new reason code `RISK_ASSIGNMENT_HASH_MISMATCH`. | 3.1, 3.3, 3.5, 6.1, 6.3 (row 5 and vocabulary), 7.1 |
| **F3: one study covers all levels.** A study can cover all three levels and stores `false_accept_limits` per level. Prior exposure is evaluated per study, and the other levels of the same study never count. | 3.3, 3.4, 3.5, 6.3 row 9, 7.1 |
| **F4: third origin.** `SYNTHETIC_NO_PLANTED_ERROR` is added, along with `synthetic_bad_answer_count` and a three-way sum rule. Origin and risk level never appear in annotator views or judge prompts. | 3.1, 3.5, 6.1, 6.3 row 11, 7.1, 7.2, 10 |

**Requirement not fully reconciled; decision for the owner (F4 with E8):** E8 blocks `VALIDATED` only for planted-only bad answers, and F4 does not say whether synthetic-only bad answers are allowed. I chose the fail-closed reading: `VALIDATED` needs `real_bad_answer_count >= 1`. It is marked as an agent choice in section 14, together with the literal alternative. Slice 1 does not implement this rule; it belongs to slice 3.

## Implementation

**`validation/judge_outcomes.py`:**
- **Vocabularies:** its own `Verdict` vocabulary, equal to the live judge's (tested); `ClaimLabel`, `AnswerLabel` and `JudgeOutcome` (with reserved `ABSTAIN` and the non-result `ERROR`).
- **`answer_label`:** the E5 roll-up, strict.
- **`answer_outcome(claim_ids, result)`:**
  - `ACCEPT` only when every claim is SUPPORTED;
  - any CONTRADICTED or NOT_SUPPORTED gives REJECT, still counting AMBIGUOUS verdicts;
  - AMBIGUOUS without a rejecting verdict gives AMBIGUOUS;
  - missing, extra or out-of-vocabulary verdicts give UNREADABLE and are never filtered;
  - `CallError` gives ERROR.
- **`count_outcomes`:**
  - refuses duplicates;
  - raises `IncompleteStudyError` for any ERROR, whatever the label;
  - counts each answer once;
  - keeps every label × outcome cell.
- **`StratumCounts`:** provides `d_fa_all`, `d_fa_sens`, `d_fr` and `sample_answer_count`.

**`validation/rates.py`:**
- **Limits:** the approved per-level limits.
- **`classify_rate`:** wraps the existing `statistics.confidence.wilson_interval` and adds the trichotomy. It compares exact bounds and refuses invalid counts, limits and confidence.
- **`minimum_zero_error_denominator`:** computes `ceil(z²(1−L)/L)`, with `z²` derived from the Wilson helper, and then checks the result against the helper in both directions. No sample size appears in the code; a test checks the source.
- **`stratum_rates`:** gives the three rates and a stage: BREACH if any rate breaches; ALL_PASS only if all three pass and every denominator meets its minimum; otherwise INCONCLUSIVE. Mapping these to stored statuses (pilot or confirmatory) is slice 3.

## Problem found by the full suite and fixed

The first full run failed `tests/evaluation/test_claim_support_judge.py::test_the_engine_has_no_caller_in_the_production_paths`, an accepted slice-3 guard. The first version of `judge_outcomes.py` imported `ClaimSupportVerdict`, so a production module named the engine.
- **What was not done:** the guard was not changed.
- **Fix:** the module now defines its own `Verdict` enum. A test asserts it equals `ClaimSupportVerdict`, the same pattern as the engine and `cases.outcomes`. The purity test now allows only standard-library imports, `.judge_outcomes` and `..statistics.confidence`.
- **Result:** after the fix the focused suites passed (`438 passed`), and the second full run was green.

## Tests

- `tests/validation/test_statistics_limits.py`:
  - explicit confidence, the limits, and risk names equal to `cases.classification.Risk`;
  - bounds equal to the Wilson helper in nine cases;
  - PASS, BREACH and UNDECIDED; 0/10 gives UNDECIDED; a zero denominator;
  - upper bound exactly equal to the limit gives PASS, and one ulp below gives UNDECIDED; lower bound exactly equal gives UNDECIDED, and one ulp below gives BREACH;
  - invalid arguments;
  - the minima: raw values, n and n−1 bounds, 73/35/22/22, no constants, and no denominator below the minimum can pass for n up to 199;
  - the eight worked-example bounds to six decimals, and the six 5.7 statuses;
  - sensitivity exclusion, sensitivity-only breach, and minima for both FA denominators;
  - unknown risk;
  - the FAILS ⇔ BREACH grid.
- `tests/validation/test_answer_outcomes.py`:
  - every outcome rule, unreadable cases, reserved ABSTAIN and ERROR;
  - the roll-up;
  - E2/E3/E5 counting with a full outcome table;
  - excluded answers in no denominator; ERROR incomplete for every label;
  - one count per answer, duplicates refused, strict typing;
  - purity and no caller.

**Failing first:** two collection errors (`ModuleNotFoundError`). After the implementation: `298 passed`.

**Planted bugs, each caught and each file restored byte-identical:**
- `upper < limit` (1 failed);
- `lower >= limit` (1);
- sensitivity using the full denominator (3);
- FR counting only REJECT (1);
- ERROR not refused (3);
- unclear taking precedence over bad (4).

## Not done

- Slices 2 to 4: labels, item set, the risk-assignment hash, derivation, storage.
- No caller, no database, no wiring.

Work stopped here, as instructed.
