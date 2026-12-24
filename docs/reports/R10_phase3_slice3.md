# R10 Phase 3 slice 3: pure `judge_validated` derivation

Date: 2026-12-23. Rules: `docs/reports/R10_phase2c_plan.md` section 0c.
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/3_slice3/` holds `NEW_FILES.txt`. No existing file was modified for this slice.
- **Dependencies:** it depends on slice 2 (`docs/reports/R10_phase3_slice2.md`).
- **Scope:** pure code only. There is no database, migration or caller, and nothing changes a release decision.

## Result

| Item | Label |
|---|---|
| `validation/derivation.py`: inputs, order of checks and reason codes of plan section 6 as amended (E1 to E9, F1 to F4) | TESTED AND PASSED (failing first: collection error) |
| Clock, approved limits and confidence level are explicit keyword arguments without defaults; unapproved values give `REQUEST_INVALID` | TESTED AND PASSED |
| Every reason code has a test (31 codes, closed vocabulary equal to section 6.3) | TESTED AND PASSED |
| Every check alone blocks `VALIDATED` (12 checks) | TESTED AND PASSED |
| Exhaustive test: all 4096 combinations of one breaker per check; only the empty combination validates; otherwise the reason is the first broken check's code | TESTED AND PASSED |
| Validity boundaries: `now == valid_from` valid, `valid_until - 1 µs` valid, `now == valid_until` expired, exactly 180 days valid, 180 days + 1 µs invalid | TESTED AND PASSED |
| Past-decision proof: the decision keeps the record id and content hash; a later successor or supersession does not change it | TESTED AND PASSED |
| Every stored record field binds the record content hash; the derived `is_current_tip` does not | TESTED AND PASSED |
| Focused, ruff, full suite, `import_check` | TESTED AND PASSED; same runs as slice 2: `793 passed`; `3898 passed, 106 skipped in 583.83s`; 282 of 282 `RESULT: OK` |

## Design

**Signature:** `judge_validated(request, manifest, record, evidence, *, now, confidence_level, false_accept_limits, false_reject_limit)`.

**Inputs:**
- **Request:** `JudgeValidationRequest` (manifest hash, metric, risk level, tenant or `None` for unowned).
- **Manifest:** `ManifestView`, with the declared hash, the canonical payload text and the model binding. A test ties it to `EvaluatorManifest.manifest_hash`.
- **Record:** `ValidationRecordView`, with the stored fields of plan 3.5 plus the resolver's `is_current_tip`.
- **Evidence:** `EvidenceBundle`:
  - the item set, risk assignment and label set, plus the label set tenant;
  - the study (`StudyView`), the registrations and the exposures;
  - the per-item judge receipts and the verified dataset provenance hash.

**Recomputation:** the derivation recomputes the record hash (`record_content_hash` over all stored fields), the item set, label set and risk hashes, the label set from its payload, the per-level counts (`strata.stratum_evidence`) and the Wilson bounds (`rates.stratum_rates`). It compares every stored value exactly.

**Error handling:** each check has a fallback code. An unexpected error inside a check returns that code, never `VALIDATED`.

**Order:** the order and codes are as in plan 6.3. Where the plan names several codes for one row, `docs/evaluation/judge_validation_registry.md` gives the mapping. These parts of that mapping are my choice:
- **Unresolved errors:** an unresolved `ERROR` gives `STUDY_REGISTRATION_INVALID` (check 9: the study is incomplete, E4). So does an empty provenance attestation.
- **Tuning list:** a tuning list that is not canonical gives `TUNING_OVERLAP`, because disjointness cannot then be shown.
- **No real bad answer:** without a `REAL_AGENT_OUTPUT` bad answer, the result is `RECORD_INELIGIBLE`, following decision F4. This applies when bad answers are synthetic only, or when there are none. All-planted bad answers give `PLANTED_ONLY_BAD_ANSWERS`.
- **Revocation hashes:** a revocation record checks only its own content hash at check 5, and then reaches `RECORD_REVOKED` at check 8.
- **Pilot study:** a `VALIDATED` record whose study is a pilot gives `RECORD_INVALID` at check 8, so a pilot correction never validates.
- **Timing:** registration must be strictly before the study's first results. Another study's exposure at or before that moment is prior exposure (F3).

## Tests (`tests/validation/test_pure_derivation.py`, 127)

**Fixture:**
- **Items:** a LOW-level confirmatory study with 22 real bad and 22 good answers. That is the minimum denominators at 0.95, so the false-accept upper bound is `0.148654874609`.
- **Extra items:** two MEDIUM items show that the rates use only the record's level.
- **Other variants:** HIGH-level variants check the 73-answer minimum (72 fails, 73 validates). Further variants use planted, synthetic, unowned, local-weights and later-exposure fixtures.

**Exhaustive test:** each of the 12 checks has one breaker, and record changes are resealed so they do not trip check 5. The test runs all 4096 subsets. It asserts `validated` only for the empty subset, and otherwise the code of the lowest-numbered broken check. A test that only proves "never true" would be weaker.

## Mutation checks (each file restored byte-identical)

These planted bugs were caught:
- real bad answer required (1 failed);
- planted-only (1);
- registration strictly before results (1);
- expiry at `valid_until` (3);
- 180-day maximum (1);
- tuning overlap (1);
- pilot correction never validated (1);
- all three rates PASS (5);
- label set tenant (3).

One planted bug survived at first: "prior exposure at equal time". That was a missing test case, so I added it, and the bug was then caught (1 failed).

## Not covered

- **Defensive source check:** check 9's source-document uniqueness test is defensive. `ItemSet` already refuses duplicates at construction, so this branch is reachable only by bypassing the frozen dataclass. The same code, `ITEM_SET_HASH_MISMATCH`, is tested at check 5.
- **Later slices:** the scoped resolver that produces the views, storage, migration and the operator console script belong to later slices.

## Follow-up task (same date): final verification

The derivation was not changed in the follow-up task. The final runs after all changes:
- **Focused:** `1248 passed`.
- **Full suite:** `1 failed, 3919 passed, 106 skipped in 1343.59s`; the one failure is the accepted benchmark flake `tests/observability/test_benchmarks.py::test_http_middleware_overhead_is_reported_and_bounded`, threshold unchanged; rerun alone after the final change: `4 passed in 8.18s`.
- **`import_check`:** 282 of 282, `RESULT: OK`.

Work stopped here, as instructed.
