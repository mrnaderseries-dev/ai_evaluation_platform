# R10 close-out (2026-12-24)

One row per R10 item. Narrative: [`R10_writeup.md`](R10_writeup.md).

Status values:
- **DONE:** implemented and verified as the cited report records.
- **LIMIT:** a known, documented limit that is accepted for R10.
- **R11:** work for the next round.
- **PHASE 4:** waits for the human review lifecycle.

Final verification of the tree:
- full suite without `DATABASE_URL`: 6046 passed, 120 skipped, 21 xfailed, 0 failed;
- `import_check`: 290 of 290 modules;
- source: [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Verification".

The last PostgreSQL run (183 passed, 7 Kafka skips) is from slice 4 ([`R10_semantics_4_slice4.md`](R10_semantics_4_slice4.md), "Verification").

## Items

| # | Item | Status | Evidence |
|---:|---|---|---|
| 1 | Evaluator manifests: persisted evaluator identity and evaluator-set hash | DONE | [`R10_phase1.md`](R10_phase1.md), "Item 1 — evaluator manifest" |
| 2 | Run reuse fix | DONE | [`R10_phase1.md`](R10_phase1.md), "Item 2 — run reuse" |
| 3 | Typed measurement failures | DONE | [`R10_phase1.md`](R10_phase1.md), "Item 3 — typed measurement failures" |
| 4 | Typed rule catalog, collect-all engine, decision semantics 2.0.0, fail-closed consumers, migration `0019` | DONE | [`R10_phase2a_slice1.md`](R10_phase2a_slice1.md), "Implemented in Slice 1" |
| 5 | Out-of-range measurements and regression trust (`measurement_out_of_range`) | DONE | [`R10_phase2a_slice2.md`](R10_phase2a_slice2.md), "What changed" |
| 6 | Static case classification | DONE | [`R10_phase2b_slice1.md`](R10_phase2b_slice1.md), "Slice 1: static classification" |
| 7 | Pure case-outcome function (`case-outcome/1`) | DONE | [`R10_phase2b_slice2.md`](R10_phase2b_slice2.md); [`../cases/case_outcomes.md`](../cases/case_outcomes.md) |
| 8 | Claim support judge, versions 1 to 4; version 3 frozen | DONE | [`R10_phase2b_slice3.md`](R10_phase2b_slice3.md), [`R10_phase2b_slice6.md`](R10_phase2b_slice6.md), [`R10_phase2b_slice7.md`](R10_phase2b_slice7.md) ("Part 1: freeze judge version 3") |
| 9 | Pilot tools for a rate-limited real judge | DONE | [`R10_phase2b_slice4.md`](R10_phase2b_slice4.md), "Part 2: pilot tools"; [`R10_phase2b_slice5.md`](R10_phase2b_slice5.md) |
| 10 | Claim support wiring: extractor, evaluator, assembly, case-evidence mapper | DONE | [`R10_phase2b_slice8.md`](R10_phase2b_slice8.md), "Slice 1" to "Slice 4" |
| 11 | Measured error of the claim extractor on real answers | R11 | [`R10_phase2b_slice8.md`](R10_phase2b_slice8.md), "Not done"; [`R10_phase2b_wiring_plan.md`](R10_phase2b_wiring_plan.md) (extractor error measurement) |
| 12 | Statistical gate, decision semantics 3.0.0, migration `0020` | DONE | [`R10_phase2c_summary.md`](R10_phase2c_summary.md), "Outcome" |
| 13 | Gate statistical limits: independence assumed, power needs about 200 or more paired cases, `max_unpaired_fraction` 0.0 | LIMIT | [`R10_phase2c_summary.md`](R10_phase2c_summary.md), "Known limitations" |
| 14 | Tango (1998) paper check of the binary condition | R11 | [`R10_phase2c_slice2b.md`](R10_phase2c_slice2b.md), verification row "Against Tango (1998)" (NOT TESTED); [`R10_phase2c_summary.md`](R10_phase2c_summary.md), "What remains" item 5 |
| 15 | PostgreSQL path repair: runner `%` defect, packaged chain in fixtures, review-flag and ungated-metrics environment variables | DONE | [`postgres_path_repair.md`](postgres_path_repair.md), "Result" |
| 16 | Registry pure rules: rates, item and label sets, external sets, `judge_validated` | DONE | [`R10_phase3_slice1.md`](R10_phase3_slice1.md), [`R10_phase3_slice2.md`](R10_phase3_slice2.md), [`R10_phase3_slice3.md`](R10_phase3_slice3.md); [`../evaluation/judge_validation_registry.md`](../evaluation/judge_validation_registry.md) |
| 17 | Migration `0021` (`case_outcomes`), model and repository | DONE | [`R10_registry_slice3a.md`](R10_registry_slice3a.md); [`R10_registry_postgres_verification.md`](R10_registry_postgres_verification.md) |
| 18 | Migration `0022`, registry storage, operator CLI | DONE | [`R10_registry_slice3b.md`](R10_registry_slice3b.md); [`R10_registry_postgres_verification.md`](R10_registry_postgres_verification.md) |
| 19 | PostgreSQL verification of `0021` and `0022`, with three missing ORM checks fixed | DONE | [`R10_registry_postgres_verification.md`](R10_registry_postgres_verification.md) |
| 20 | 4.0.0 catalog and pure engine | DONE | [`R10_semantics_4_slice1.md`](R10_semantics_4_slice1.md), sections 1 to 5 |
| 21 | Part C judge safety checks (findings recorded as strict xfails) | DONE | [`R10_semantics_4_slice1.md`](R10_semantics_4_slice1.md), section 6 |
| 22 | D1: `unvalidated_judge_metrics` label | DONE | [`R10_semantics_4_slice1_partD.md`](R10_semantics_4_slice1_partD.md), D1 |
| 23 | D2: `claim_support` plans refused under 2.0.0 and 3.0.0 | DONE | [`R10_semantics_4_slice1_partD.md`](R10_semantics_4_slice1_partD.md), D2; demo scenario E in [`R10_demo.md`](R10_demo.md) |
| 24 | D3: U+0085 escape in the claim-support payload | R11 | [`R10_semantics_4_slice1_partD.md`](R10_semantics_4_slice1_partD.md), D3; [`../evaluation/claim_support_judge.md`](../evaluation/claim_support_judge.md) |
| 25 | Unvalidated groundedness still satisfies declared metrics and thresholds in 2.0.0 and ungated 3.0.0 (labelled, not changed) | LIMIT | [`R10_semantics_4_slice1.md`](R10_semantics_4_slice1.md), section 6.1; [`R10_semantics_4_slice1_partD.md`](R10_semantics_4_slice1_partD.md), D1 |
| 26 | API: `unvalidated_judge_metrics` is null for decisions recorded before Part D | DONE | [`R10_unvalidated_judge_api_fix.md`](R10_unvalidated_judge_api_fix.md) |
| 27 | 4.0.0 slices 2 and 3: case outcome writer, digest, registry-derived `judge_validated`, stored proof | DONE | [`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "What was built" and "Tests" |
| 28 | 4.0.0 slice 4: deployer, release route, serialization, docs | DONE | [`R10_semantics_4_slice4.md`](R10_semantics_4_slice4.md), "What changed" |
| 29 | 4.0.0 release writer on PostgreSQL, end to end | DONE | [`R10_semantics_4_slice4.md`](R10_semantics_4_slice4.md), "Tests" (PostgreSQL file) and "Verification" |
| 30 | `AI_EVAL_POLICY_CASE_OUTCOMES` selector | DONE | [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Behaviour" and "Verification" |
| 31 | PostgreSQL rerun after the selector | R11 | [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Verification", PostgreSQL row (NOT TESTED) |
| 32 | Kafka end to end | R11 | [`R10_semantics_4_slice4.md`](R10_semantics_4_slice4.md), "Verification" (NOT TESTED, no broker) |
| 33 | End-to-end demo, scenarios A to H | DONE | [`R10_demo.md`](R10_demo.md), "Actual results" |
| 34 | Demo uses a scripted agent and FAKE judges | LIMIT | [`R10_demo.md`](R10_demo.md), "How the demo is built", items 1 and 2 |
| 35 | Demo scenario A on the policy engine only (the release service requires a baseline version) | LIMIT | [`R10_demo.md`](R10_demo.md), "How the demo is built", item 3 |
| 36 | First release under 4.0.0 is INCONCLUSIVE (no ungated path) | LIMIT | [`../policy/rules.md`](../policy/rules.md), "First releases under 4.0.0" |
| 37 | Human review lifecycle | PHASE 4 | [`R10_semantics_4_plan.md`](R10_semantics_4_plan.md), section 5; [`../cases/case_outcomes.md`](../cases/case_outcomes.md), "Not in scope here" |
| 38 | HIGH-risk cases that need review stay INCONCLUSIVE until Phase 4 | LIMIT | [`../policy/rules.md`](../policy/rules.md), "No reviewer until Phase 4"; demo scenario D |
| 39 | A VALIDATED record for the claim-support judge (confirmatory study, our own human labels, pinned binding) | R11 | [`R10_writeup.md`](R10_writeup.md), sections 6 and 9; [`../evaluation/judge_validation_registry.md`](../evaluation/judge_validation_registry.md), "`judge_validated`" |
| 40 | External judge results (ContractNLI BREACH, ConditionalQA UNDECIDED): external evidence only; no registry record | LIMIT | [`R10_writeup.md`](R10_writeup.md), section 6 (owner-computed figures) |
| 41 | Frozen judge model is an alias (`gemini-3.5-flash-lite`), so it can never reach VALIDATED | LIMIT | [`../evaluation/claim_support_judge.md`](../evaluation/claim_support_judge.md), "Frozen pins"; [`../evaluation/judge_validation_registry.md`](../evaluation/judge_validation_registry.md), check 3 |
| 42 | English only | LIMIT | owner statement, [`R10_writeup.md`](R10_writeup.md), section 8 |
| 43 | Deployer does not re-read case outcome rows | LIMIT | [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Known limits" 1 |
| 44 | `unvalidated_judge_metrics` unchanged under 4.0.0 | LIMIT | [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Known limits" 2 |
| 45 | Release route does not catalog-check 2.0.0 (D4) | LIMIT | [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Known limits" 3 |
| 46 | A malformed policy variable exits 1, not 2 | LIMIT | [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Known limits" 4 |
| 47 | `ReleaseEvaluationService.execute_plan` gives the execution no tenant | LIMIT | [`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "Open points for the owner" 2 |
| 48 | Groundedness is not a `CaseEvidence` input (no registry proof for it) | R11 | [`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "Open points for the owner" 3 |
| 49 | One registry resolution per consulted case, no caching | R11 | [`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "Open points for the owner" 4 |
| 50 | The 12 injection items in `tools/pilot/data/injection_items.jsonl` were never run against a real judge | R11 | [`R10_semantics_4_slice1.md`](R10_semantics_4_slice1.md), section 6.3, row "Real-judge behaviour on the injection items" (NOT TESTED) |
| 51 | Write-up, close-out, README section | DONE | [`R10_writeup.md`](R10_writeup.md), this file, [`../../README.md`](../../README.md) |

## Open owner decisions

| # | Decision | Recommendation on record | Source |
|---:|---|---|---|
| 1 | Production per-risk coverage minima. The demo used HIGH 1.0 / MEDIUM 0.95 / LOW 0.90; there are no defaults. | none: "decided at demo time" | [`R10_semantics_4_plan.md`](R10_semantics_4_plan.md), section 9 (R3, R8 decision 3); [`R10_demo.md`](R10_demo.md) |
| 2 | Timing of the Phase 4 review lifecycle | owner scheduling decision | [`R10_semantics_4_plan.md`](R10_semantics_4_plan.md), section 5.3 |
| 3 | Option (b) of Part C: retire groundedness as release-critical or thresholded in new rulesets. Part D applied only (c), the label. | (b) for every new ruleset | [`R10_semantics_4_slice1.md`](R10_semantics_4_slice1.md), section 6.5 item 1 |
| 4 | `execute_plan` and tenant-owned plans | none recorded | [`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "Open points for the owner" 2 |
| 5 | Groundedness as a `CaseEvidence` input | none recorded | [`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "Open points for the owner" 3 |
| 6 | Caching registry resolutions per stratum | none recorded | [`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "Open points for the owner" 4 |
| 7 | Exit code 2 for a malformed policy variable (needs validation before import) | none recorded | [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Fail-closed choices" 5 and "Known limits" 4 |
| 8 | Light's kappa (mean pairwise Cohen's kappa) for more than two annotators | the choice is recorded for the owner | [`R10_phase3_slice2.md`](R10_phase3_slice2.md), "Fail-closed choices recorded for the owner" 1; [`../evaluation/judge_validation_registry.md`](../evaluation/judge_validation_registry.md), "Human label set" |
| 9 | An external confirmatory breach gives INCONCLUSIVE, not REJECTED | the choice is recorded for the owner | [`R10_phase3_slice2.md`](R10_phase3_slice2.md), "Fail-closed choices recorded for the owner" 4 |
| 10 | Keep or delete `tools/pilot/data/injection_expected.csv` | "Delete the CSV if it is not wanted" | [`R10_semantics_4_slice1.md`](R10_semantics_4_slice1.md), section 6.3, "Format choice made without asking" |
| 11 | `STATUS_REPORT.md` ledger update (it is historical and does not mention R10) | "if wanted" | [`R10_phase2c_summary.md`](R10_phase2c_summary.md), "What remains" item 4 |
| 12 | Refuse or allow evaluators without a manifest in production. Still open in the code: such an evaluator gets an `undeclared` manifest (`src/ai_eval_platform/evaluation/manifest.py`, `undeclared_manifest`), and the only consequence is that its run is never reused (`src/ai_eval_platform/evaluation/plan_executor.py`, `reusable`). | none recorded | [`R10_phase1.md`](R10_phase1.md), "Item 1 — evaluator manifest" (decision D1) and "What Phase 2 needs from this phase" |
| 13 | Unclassified exceptions are ERROR with no `failure_kind`. Still open in the code: `failure_kind_of` returns `None` for an exception without a kind (`src/ai_eval_platform/evaluation/failures.py`). | none recorded | [`R10_phase1.md`](R10_phase1.md), "Report only (not fixed)" item 5 and "What Phase 2 needs from this phase" |

Decisions taken in R10 and kept as limits (not open):
- the Part D label under 4.0.0, the deployer row re-read and the 2.0.0 route check, all kept as they are ([`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Known limits");
- Option A with Option E as documentation only for the no-reviewer dead end ([`R10_semantics_4_plan.md`](R10_semantics_4_plan.md), section 9, R8 decision 5);
- U+0085 deferred to a new judge version ([`R10_semantics_4_slice1_partD.md`](R10_semantics_4_slice1_partD.md), D3).
