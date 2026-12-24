# R10 Phase 2b slice 2: the pure case-outcome function

Date: 2026-12-23. This is plan slice 3 (`docs/reports/R10_phase2b_plan.md` section 4), as amended by section 11 B3–B5.
- It has no persistence and no caller.
- The groundedness judge, the policy engine, the release service and the migrations were not changed, and no release decision changes.
- No existing file was modified. `/mnt/c/Users/user/R10_2c_snapshots/2b_slice2/NEW_FILES.txt` lists the new files.

## Result

| Item | Label |
|---|---|
| `ai_eval_platform.cases.outcomes` per B3–B5 | TESTED AND PASSED (failing first) |
| One test per row of B3, the loophole test, strict typing | TESTED AND PASSED |
| Exhaustive test over all 4,976,640 combinations, with an independent oracle and the required invariants | TESTED AND PASSED |
| Full suite without `DATABASE_URL`, after this final change | TESTED AND PASSED: 3103 passed, 106 skipped, 0 failed in 764.78 s |
| `import_check` | TESTED AND PASSED: `RESULT: OK` |
| Ruff F821 gate; F401/F821/F841 on new files | TESTED AND PASSED: `All checks passed!` |
| Release effect (B1, B2, B6), migration 0021, reviewer lifecycle (Phase 4) | NOT TESTED: out of scope; not implemented |

## Code

`src/ai_eval_platform/cases/outcomes.py` imports only the standard library and `.classification`.

- **Enums with the approved vocabularies:**
  - `CaseOutcome`, `AgentExecution`, `MeasurementStatus`, `ClaimVerdict`, `Judgment`, `ContextEvidence`;
  - `VerificationStatus` (B4: `VERIFIED_CORRECT`, `VERIFIED_INCORRECT`, `NOT_VERIFIED`, `NOT_VERIFIABLE`, `NOT_REQUIRED`);
  - `ReviewStatus` (all six states, B5);
  - `CaseOutcomeRule` (rows 1–9, with `.row`);
  - the closed `CaseReasonCode` (28 codes).
- **`CaseEvidence`:** frozen and strictly typed. `classification` must be a `CaseClassification`, so an unclassified case cannot enter the table (B6).
- **`aggregate_judgment`:** `CONTRADICTED`, then `NOT_SUPPORTED`, then `AMBIGUOUS`, then `SUPPORTED`, else `NONE`.
- **`derive_case_outcome`:** returns `CaseOutcomeResult(outcome, rule, judgment, reason_codes, version="case-outcome/1")`. The reason codes are sorted and unique.

The table (B3) and the derived values are documented in `docs/cases/case_outcomes.md`.
- **Trusted failures:** `VERIFIED_INCORRECT`, or a validated judge's `NOT_SUPPORTED` or `CONTRADICTED` on `PRESENT` context.
- **Completed reviews:** keep the trusted failure codes. `review_overrides_deterministic_failure` is added when a pass contradicts `VERIFIED_INCORRECT`.
- **Reviewer availability:** until Phase 4, `reviewer_available` is `false` in production paths (B5). There is no production caller yet, and the function accepts every review state for testing.

## Choices (fail closed, beyond the literal B3 text)

These are recorded under the unattended rules for reversible details, with the reasons in `docs/cases/case_outcomes.md`:
1. A judge failure is trusted only when the context was `PRESENT`. Under `TRUNCATED_UNKNOWN` it is untrusted (row 5).
2. Any verdict present means the judge was consulted. Unvalidated readings are never ignored, so an unvalidated `NOT_SUPPORTED` gives `INCONCLUSIVE`, never `PASS`.
3. `PENDING`, `UNAVAILABLE` and `EXPIRED` make review needed even when the classification does not require it.
4. `EXPIRED` gives `INCONCLUSIVE` even with a reviewer available (decision 10.7).
5. Row 8 needs positive evidence: `VERIFIED_CORRECT`, or a trusted `SUPPORTED` judgment. Otherwise row 9, `no_passing_evidence`.
6. **When verification is required:** `reference_available` or `derivable`, or a risk other than `LOW` (decision 10.5). A LOW-risk case with neither may pass on trusted support, with `correctness_not_verified` recorded.
7. `NOT_REQUIRED` given for a case that requires verification is treated as not run.

## Tests: `tests/cases/test_case_outcomes.py` (61 tests)

- **Vocabularies:** fixed to the approved values; `CaseOutcomeRule` rows are 1–9.
- **One test per row, each pinning outcome, rule and reason codes:**
  - row 1, both cases;
  - row 2: pass, fail, and a review contradicting a deterministic failure (both codes kept);
  - row 3: deterministic failure, `NOT_SUPPORTED`, `CONTRADICTED`, both, "an error or unvalidated judge elsewhere does not hide it", and HIGH risk without a reviewer;
  - row 4: high-risk, general and expert requirements, pending, no reviewer, unavailable, expired, and an outstanding review without a requirement;
  - row 5: all seven untrusted conditions, plus "an unvalidated judge cannot be ignored" and "truncated context is no trusted failure";
  - row 6: with and without a reviewer;
  - row 7: four cases;
  - row 8: three cases;
  - row 9.
- **Loophole test:** a claim absent from the context (`NOT_SUPPORTED`) next to supported claims, judged by a validated judge on present context, gives `FAIL`, not `INCONCLUSIVE`.
- **Strict typing (10 cases):** an unclassified case raises `TypeError`, and the result and the evidence are immutable.
- **Module shape:**
  - imports are only the standard library and `.classification`;
  - **no caller and no persistence:** no module outside `cases/` names `cases.outcomes` or `derive_case_outcome`.
- **Exhaustive test:**
  - 36 classifications × 3 agent × 4 measurement × 16 claim sets × 2 validated × 2 required × 3 context × 5 verification × 6 review × 2 reviewer = **4,976,640 combinations**.
  - Each combination is compared with `_oracle`, an independent first-match reading of B3 in the test.
  - Checked for every combination:
    - exactly one `CaseOutcome`, with the oracle's row and outcome;
    - non-empty, sorted, unique reason codes;
    - `UNAVAILABLE` or `EXPIRED` review never gives `PASS`;
    - a HIGH-risk `PASS` only with `COMPLETED_PASS`;
    - only rows 1 and 2 take precedence over a trusted failure, and otherwise the outcome is row 3 `FAIL`;
    - an untrusted measurement gives neither `PASS` nor a non-trusted `FAIL` outside rows 1, 2 and 4.
  - Also checked: determinism on every 997th item, and every reason code reached.
  - **Cost:** about 262 s (measured `262.10s`). Without changing coverage, it was reduced from 534 s by building the axis product once, merging the reachability pass, sampling the determinism re-run and removing a slow enum `.value` read in `_review_requirement_codes`.

**Failing first:** `ModuleNotFoundError: No module named 'ai_eval_platform.cases.outcomes'` (1 collection error). After the implementation: `61 passed in 263.24s`.

**The exhaustive test can fail for real.** An in-memory mutant moved the trusted-failure row after the review row. On one HIGH-risk classification cell it gave `{'table': 9216, 'a row other than 1 or 2 took precedence over a trusted failure': 9216}`. The repository file was not changed for this check.

## Full suite and checks

- Full suite without `DATABASE_URL`, after this slice: `3103 passed, 106 skipped in 764.78s` (2963 + 79 + 61), 0 failed.
- `import_check`: `RESULT: OK` (272 of 272 modules).
- Ruff F821 gate and F401/F821/F841 on the new files: `All checks passed!`.

## Not done

- B1, B2 and B6 at release level (4.0.0 catalog and rules, coverage minimum, mixed-dataset refusal), the `case_outcomes` table of migration `0021`, and wiring the function into the release service are later slices.
- The groundedness judge contract (plan slice 2) and review requests (Phase 4) are not started.
- Work stopped here, as instructed.
