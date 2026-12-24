# R10 decision semantics 4.0.0, slices 2 and 3: case outcome writer and registry-derived `judge_validated` (2026-12-24)

Scope: `docs/reports/R10_semantics_4_plan.md` sections 2.3, 4 and 9. Section 9 (R1) wins where it conflicts.
- 4.0.0 stays out of `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS`; the deployer and the release route are unchanged (slice 4).
- No 2.0.0 or 3.0.0 outcome, rule, catalog, policy hash or decision detail changed.
- No model was called: the judge in every test is an in-process fake.

## What was built

`src/ai_eval_platform/release/case_outcome_evidence.py` is new, and `ReleaseEvaluationService` calls it only when the execution's **pinned** ruleset configures `case_outcomes` (a 4.0.0 policy). The full behaviour is documented in `docs/cases/case_outcomes.md`, section "Release evidence".

**At evidence-snapshot time (R1):**
1. The snapshot takes one resolution time `now` from the service clock (the injected clock).
2. For each selected dataset version it requires exactly one candidate evaluation run, and re-checks `verify_finalized`.
3. For each case:
   - classification is parsed strictly; unclassified cases are counted, and a malformed classification refuses the snapshot;
   - a classified case must have results from exactly one agent run;
   - `CaseEvidence` comes from the existing `cases.evidence.map_case_evidence` over the persisted run, the run's `evaluator_set` and the case's `EvaluationResult` rows.
4. When a judge is consulted:
   - the judge identity is the `claim_support` row's `evaluator_manifest_hash`, which must equal the run's `evaluator_set` entry;
   - `JudgeValidationRegistry.resolve` is called with that identity, the case's risk level and the execution's tenant scope at `now`. It runs `current_tip` and then `validation/derivation.py`;
   - `judge_validated` is set from the result.
5. `derive_case_outcome` derives the outcome.
6. The rows are written with `CaseOutcomeRepository.record`, bound to the new evidence bundle, in the same session transaction as the bundle.

**Evidence digest:**
- `case_outcome_evidence` (a summary) and `case_outcome_evidence_hash` (a deterministic SHA-256 over every case payload and judge proof, plus the classification counts, tenant scope and `now`) go into the snapshot context. Both are therefore covered by the bundle content hash.
- On decision entry, before the policy engine:
  - the bundle's rows are read with hash verification;
  - the digest and the summary are rebuilt from the latest revision of each row and compared;
  - the datasets are re-verified, and the rows per risk must equal the declared counts.
- Any mismatch raises `CompletionBarrierError`, with code `case_outcomes.persisted`, `case_outcomes.evidence_verified`, `case_outcomes.dataset_verified` or `case_outcomes.unexpected_evidence`.

**Policy subject:**
- `PolicySubject.case_outcomes` and `dataset_classification` are filled from the verified rows only.
- The run pass-rate counters (`_metrics_for_version`) remain descriptive and are not read for them.

**Proof storage:**
- The `case_outcomes` judge columns and `decision.details["case_outcome_evidence"]["cases"][i]["judge"]` both hold: `manifest_hash`, `metric_name`, `risk_level`, `judge_validated`, `reason_code`, `record_id`, `record_content_hash`, `resolved_at` and `tenant_id`.
- The details also hold `evidence_hash`, `resolved_at`, `tenant_id`, `dataset_classification`, `judge_proofs`, and each row's `case_outcome_id`, `content_hash` and `revision`.

**Past decisions:**
- Deciding a bundle again reads the same stored rows. It never resolves the registry again.
- A later revocation therefore leaves the recorded decision, its rows and its details unchanged. Only a new execution sees the revocation.

## Fail-closed choices made without asking

1. **A malformed `case_classification` refuses the snapshot.** It is treated as a dataset integrity error; no outcome is defaulted.
2. **Exactly one candidate evaluation run per selected dataset, and exactly one agent run per classified case.** Anything else refuses the snapshot. A classified case with no results is not turned into `NO_OUTPUT`, because the completion barrier already guarantees that every case was run, so a gap here is an integrity fault.
3. **Duplicate result rows for one metric and one case** are passed to the mapping as unreadable, so `measurement_status` becomes `ERROR` and the case cannot `PASS`.
4. **Judge identity:**
   - Judge rows with more than one manifest hash, or a hash different from the run's `evaluator_set`, refuse the snapshot (`case_outcomes.judge_identity`).
   - When a judge was consulted but no manifest hash is recorded anywhere, there is nothing to resolve. The judge columns stay null, `judge_validated` stays `false`, and the case is `INCONCLUSIVE` with `judge_not_validated`.
5. **A `validated` result is trusted only with full proof.** The derivation must also return reason `VALIDATED`, a non-empty record id and a 64-hex record hash. Otherwise the result is downgraded to `RECORD_INVALID`, on top of the repository's own refusal.
6. **Tenant scope is the execution's tenant.**
   - An unowned execution resolves unowned, and the registry refuses unowned writes, so an unowned execution can never get a validated judge (tested).
   - Records of another tenant or another risk level never validate (tested).
7. **Writer failures:** any row write failure rolls back the bundle as well (tested), and the snapshot is refused (`SnapshotValidationError`).
8. **Unexpected evidence:** a bundle that carries case outcome evidence under a ruleset without `case_outcomes` is refused at decision entry (`case_outcomes.unexpected_evidence`). This mirrors the statistical gate.
9. **Rows must match the bundle exactly.** Every row must have been computed at the bundle's resolution time, and the rows per risk must equal the declared classified counts. Otherwise the decision is refused.
10. **The judge metric name is read from `evaluation.metric_semantics.CASE_OUTCOME_EVIDENCE_METRICS`** (exactly `claim_support`), not written as a literal. The `claim_support` engine guard test is unchanged.

## Files

Pre-change copies are in `/mnt/c/Users/user/R10_2c_snapshots/semantics4_slice2/`; new files are listed in `NEW_FILES.txt` there.

New:
- `src/ai_eval_platform/release/case_outcome_evidence.py`;
- `tests/release/semantics4_support.py` (shared fixtures: classified 100-case seed, invoker, fake judge model, registry helper; the tenant releases go through `ApiTriggerService.begin` and then `resume_execution`);
- `tests/release/test_decision_semantics_4_release.py` (18 tests);
- `tests/release/test_decision_semantics_4_registry_proof.py` (9 tests);
- this report.

Modified:
- `src/ai_eval_platform/release/service.py`:
  - imports;
  - snapshot assembly and same-transaction write;
  - decision-entry verification;
  - subject fields;
  - decision details key;
  - `_snapshot_pinned_rules` and `_case_outcome_rules_for_snapshot`.
- `src/ai_eval_platform/cases/outcomes.py` and `cases/evidence.py`: module docstrings only. They said "no caller"; they now name the 4.0.0 caller.
- Documentation:
  - `docs/cases/case_outcomes.md`: new "Release evidence" section; header, scope, persistence and PostgreSQL lines corrected;
  - `docs/cases/case_evidence_mapping.md`: the caller and the `judge_validated` row;
  - `docs/evaluation/judge_validation_registry.md`: caller, persistence and decision bullets; validity-window line.

### Changed existing tests (intended expectation changes, each listed)

| Test | Change | Reason |
|---|---|---|
| `tests/cases/test_case_outcomes.py::test_the_function_has_no_caller_and_only_the_storage_repository_persists_it` | Renamed `test_only_the_4_0_0_release_evidence_step_calls_the_function_and_only_storage_persists_it`. `release/case_outcome_evidence.py` is allowlisted and must call `derive_case_outcome(`; every other file is still forbidden. | Slice 2 adds the release writer that the 3a guard said did not exist yet. |
| `tests/cases/test_case_outcomes.py::test_no_runtime_layer_reads_or_writes_case_outcome_rows_yet` | Renamed `test_only_the_4_0_0_release_evidence_step_reads_or_writes_case_outcome_rows`. The same single file is allowlisted and must use `CaseOutcomeRepository`; every other runtime-layer file is still forbidden. | Same |
| `tests/validation/test_answer_outcomes.py::test_the_module_is_pure_and_has_no_caller` | Renamed `test_the_module_is_pure_and_only_storage_and_the_4_0_0_release_evidence_step_call_it`. The release file may import only `ai_eval_platform.validation.derivation`, and is the only runtime-layer file that may name `JudgeValidationRegistry`. The purity checks are unchanged. | Slice 3 resolves judges through the registry. |

No test was deleted, skipped or weakened. The `claim_support` engine guard (`tests/evaluation/test_claim_support_judge.py`) was not changed.

## Tests

`test_decision_semantics_4_release.py` (slice 2):
- **2.0.0 and 3.0.0 unchanged** on a dataset that is classified, including a HIGH case: ALLOWED, `all_requirements_satisfied`, same version, no context or details key, 0 `case_outcomes` rows.
- **4.0.0 ALLOWED** on 100 LOW cases with verified answers. The test checks the 100 rows (bound to the bundle, `computed_at` equal to the injected `now`) and the policy case view.
- **Rows, not counters:** counters patched to "all failed" give REVIEW `candidate_case_failures` under 3.0.0, but ALLOWED under 4.0.0.
- **Same transaction:** a failure at the 50th row leaves 0 rows and 0 bundles.
- **B6:**
  - an all-unclassified dataset is BLOCKED `dataset_not_fully_classified` with 0 rows;
  - a mixed dataset is BLOCKED, with 90 rows for the classified cases.
- **B1:**
  - 3 LOW `FAIL`s have no case rule; the decision follows the gate (`metric_noninferiority_not_shown`). The FAILs appear in the details and in the `case_outcome_failed` observation;
  - a HIGH `FAIL` is BLOCKED `case_outcome_failed`.
- **B2:**
  - an unresolved HIGH case with no reviewer is INCONCLUSIVE `case_outcome_inconclusive`;
  - 10 unresolved LOW cases give INCONCLUSIVE `case_risk_coverage_insufficient` at minimum 1.0, and ALLOWED at 0.9.
- **Digest:** the hash is in the context and the bundle hash, and is copied to the details; the details' case ids and hashes equal the rows.
- **Tamper tests**, each refused before the policy engine (the engine is patched to fail if called) and with 0 decisions written:
  - a row changed without its hash: `persisted`;
  - a row rewritten with its row hash recomputed: `evidence_verified`;
  - a deleted row: `evidence_verified`;
  - a later revision written through the repository: `evidence_verified`;
  - case evidence in a 3.0.0 bundle: `unexpected_evidence`.

`test_decision_semantics_4_registry_proof.py` (slice 3):
- **Unvalidated judge:** with no registry record, every case is INCONCLUSIVE `untrusted_measurement` with `judge_not_validated`, and the decision is INCONCLUSIVE. The proof equals the row columns in all 100 cases (`RECORD_MISSING`, null record, `resolved_at` = `now`, tenant `tenant-a`), and the context `judge_proofs` equal the details.
- **VALIDATED record:** a confirmatory study and a VALIDATED record, created through `JudgeValidationRegistry`, make every case `judge_validated = true` with that record's id and content hash. The cases PASS and the decision is ALLOWED.
- **Only a current VALIDATED record for the exact stratum gives true** (5 cases): mutable alias (`MODEL_BINDING_UNPINNED`), other tenant (`RECORD_MISSING`), other risk (`RECORD_MISSING`), revoked before the release (`RECORD_REVOKED`) and unowned release (`RECORD_MISSING`). Each gives false, a null record and INCONCLUSIVE.
- **Cross risk:** a LOW record does not validate the judge on a HIGH case (HIGH row `RECORD_MISSING`), while the LOW cases cite the record.
- **Later revocation:** deciding the same bundle again returns the same decision id and outcome, with unchanged row hashes and unchanged details (still citing the record). A new execution after the revocation is INCONCLUSIVE with `RECORD_REVOKED`. The table holds 200 rows.

## Verification

| Scenario | Label | Evidence |
|---|---|---|
| New tests before the implementation | TESTED AND FAILED (as intended) | First a collection error (no module). With only the module constants present: **23 failed, 3 passed** in 356.48 s. The 3 passes are the 2.0.0 and 3.0.0 unchanged tests and the unclassified-blocked test; they already hold on the old code. The cross-risk test was added later, to kill mutant M3 below; it was observed failing against that mutant, never against the pre-implementation code. |
| Test-side fixes during implementation | — | One test reused a plan id with different content, so it now uses a distinct plan id. One test read a case tally that exists only when `all_requirements_satisfied` is the primary rule, so it now reads the decision's case evidence and the finding observation. The tenant helper first used `execute_plan`, which gives the execution no tenant, and the repository correctly refused the tenant mismatch; it now uses `ApiTriggerService.begin` and `resume_execution`. |
| Slice 2 and slice 3 tests after the implementation | TESTED AND PASSED | All 27 passed in the final full suite. Before that, the registry file passed 8 of 8, the cross-risk test 1 of 1, and the release file 17 of 18; the one remaining test passed after the test-side fix. |
| Focused suites `tests/cases tests/storage tests/validation tests/policy tests/migrations tests/tools tests/api tests/release` plus `tests/evaluation/test_claim_support_judge.py` | TESTED AND FAILED, then fixed | 4 failed, 3592 passed, 18 skipped, 17 xfailed in 1455.77 s. All 4 were runtime-caller guards: the three listed above, and the `claim_support` guard (fixed in the code by removing the literal). After the fix, the guard files plus `test_case_outcome_metric_admission.py` gave 288 passed. |
| Mutation checks (6, each file restored and checked with `cmp`) | TESTED AND PASSED | M1, digest comparison removed: 2 of 3 digest tests fail. The deleted-row test is also caught by the case-count check. M2, registry result not applied: caught. M3, risk forced to LOW: survived at first, then caught by the new cross-risk test. M4, rows not fed to the subject: 2 caught. M5, unexpected-evidence refusal removed: caught. M6, tenant scope forced to `tenant-a`: caught (unowned release). |
| Full suite `env -u DATABASE_URL python -m pytest -q --tb=short -rs` after the final change of Steps 1–3 | TESTED AND PASSED, except the accepted benchmark flake | **1 failed, 5963 passed, 118 skipped, 21 xfailed, 5 warnings in 2140.79 s.** The failure is `tests/observability/test_benchmarks.py::test_http_middleware_overhead_is_reported_and_bounded` (1,099,845 ns against a 1,000,000 ns bound), the flake accepted in the working rules. It failed once more alone (1 failed in 13.56 s), then passed three consecutive times alone (10.78 s, 11.02 s, 10.50 s). |
| Count reconciliation against slice 3b (5930 passed, 1 flake, 111 skipped) | INSPECTED ONLY | Passed +33: Step 2 +6 (one test replaced, six added) and Step 3 +27 (18 + 9). Skipped +7: `tests/integration/test_postgres_registry_cli.py` without `DATABASE_URL`. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | 290 modules found, 290 imported (289 + `release.case_outcome_evidence`); `RESULT: OK` |
| Ruff F401/F821/F841 on the new and changed files | TESTED AND PASSED | No findings in this work's files. A run over the whole `src/ai_eval_platform/api` directory also reported `API_KEY_ENV` unused in `api/tenant_access.py`. That file was not touched by this work: its modification time is 2026-11-12. |
| No code comments added | TESTED AND PASSED | `grep` finds no comment line in the new module, the support module or the three new test files. Only docstrings were edited in `cases/outcomes.py` and `cases/evidence.py`. |
| All PostgreSQL-gated modules after the final change | TESTED AND PASSED | 181 passed, 7 skipped (Kafka) in 786.56 s; see `docs/reports/R10_registry_postgres_verification.md` |
| The 4.0.0 release writer on PostgreSQL | NOT TESTED | The slice 2 and 3 tests use the SQLite release fixtures. The 0021 triggers are verified on PostgreSQL separately, but not through the release service. |
| 4.0.0 deployable or accepted by the release route | NOT TESTED (out of scope) | Slice 4. `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` is unchanged. |

## Open points for the owner

1. **The `unvalidated_judge_metrics` label (Part D) is unchanged under 4.0.0.** It still labels every `llm_judge` metric, `claim_support` included, `not_validated` / `no_validation_record`, even when the case proofs cite a VALIDATED record. The label describes the inherited 3.0.0 gate view (plan section 3.2 item 8), but its reason code then reads wrongly beside a VALIDATED proof. Options: a 4.0.0-only label for case-outcome judges that cites the proof, or a reworded reason code. Not changed here, because neither was asked for and both touch Part D's contract.
2. **`ReleaseEvaluationService.execute_plan` never gives the execution a tenant**, even when the plan was persisted with one. Only the API trigger path (`begin`, then `resume_execution`) creates tenant-owned executions. Under 4.0.0, a tenant plan run through `execute_plan` would have its case outcome rows refused, because the tenant scopes differ, and fails closed. This predates this work and was not changed.
3. **Groundedness is not a `CaseEvidence` input.** Only `claim_support` is consulted as a judge (`cases/evidence.py`), so a groundedness judge never receives a registry proof.
4. **One registry resolution per consulted case.** The snapshot resolves the registry once for every case that consults a judge, without caching (100 resolutions in the 100-case tests). The result is correct, but large datasets may need caching per stratum.
