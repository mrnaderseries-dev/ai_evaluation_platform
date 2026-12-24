# R10 write-up: release decisions an evaluator can defend (2026-12-24)

This write-up is for a technical reader who has not followed R10 slice by slice. Every statement points to the file that records it. The status of each item is in [`R10_closeout.md`](R10_closeout.md).

## 1. The problem

The platform decides whether a new agent version may be released. Before R10, the decision had four weaknesses, each recorded in its own report:

- **Results could not be traced to the evaluator that produced them.** A change of judge model, decoding or prompt left no trace in persisted results ([`R10_phase1.md`](R10_phase1.md), "Item 1").
- **A decision was a single answer, not a record of why.** The policy collected one winning rule and no trace of the others. A legacy or unknown decision could still look favourable to consumers ([`R10_phase2a_slice1.md`](R10_phase2a_slice1.md), "Implemented in Slice 1").
- **Regressions were judged on a composite pass rate**, with no statistical test or margin ([`R10_phase2c_summary.md`](R10_phase2c_summary.md); [`../policy/semantics_changelog.md`](../policy/semantics_changelog.md), "2.0.0 -> 3.0.0").
- **LLM judges were trusted without evidence that they are right.** An unvalidated groundedness score could turn an INCONCLUSIVE decision into ALLOWED ([`R10_semantics_4_slice1.md`](R10_semantics_4_slice1.md), section 6.1).

R10 addresses these in three decision semantics versions and a judge validation registry. Each version is opt-in, so an existing ruleset keeps its decisions and its content hash.

## 2. From agent answer to release decision

The implemented path is API trigger, then durable pending job, then evaluation worker, then release decision ([`../../CLAUDE.md`](../../CLAUDE.md), "What this project is"). Inside the release service ([`../../src/ai_eval_platform/release/service.py`](../../src/ai_eval_platform/release/service.py)) the steps are:

1. **Plan and admission.** A plan pins a policy version and its content hash. A plan that declares `claim_support` is refused before any agent call unless the ruleset is 4.0.0 ([`R10_semantics_4_slice1_partD.md`](R10_semantics_4_slice1_partD.md), D2; [`../../src/ai_eval_platform/release/plan_admission.py`](../../src/ai_eval_platform/release/plan_admission.py)).
2. **Execution.** The executor calls the agent for every case of every selected dataset version, for both the baseline and the candidate. It persists each answer and runs the evaluators. Each result row carries its evaluator manifest hash, and each run carries its `evaluator_set` ([`R10_phase1.md`](R10_phase1.md), "Item 1").
3. **Completion barrier.** The policy cannot be reached until every required component has produced verified evidence for this execution ([`../../src/ai_eval_platform/release/service.py`](../../src/ai_eval_platform/release/service.py), `decide`).
4. **Evidence snapshot.** An evidence bundle is created with a content hash. Under 3.0.0 it holds the statistical gate evidence (migration `0020`, [`R10_phase2c_summary.md`](R10_phase2c_summary.md)). Under 4.0.0 it also holds one case outcome row per classified case, written in the same transaction, and a digest of those rows (migration `0021`, [`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "What was built").
5. **Decision.** The policy engine evaluates every catalog rule into a finding. The primary rule follows the precedence `blocked > review > inconclusive > allowed`, then catalog priority ([`../policy/rules.md`](../policy/rules.md), introduction). The decision records its semantics version, rule, category and findings.
6. **Consumers.**
   - The deployer authorizes only an `allowed` decision of a deployable version (2.0.0, 3.0.0 or 4.0.0) whose rule, outcome and category match that version's catalog and whose bundle still verifies.
   - The release route catalog-checks 3.0.0 and 4.0.0.
   - Sources: [`R10_semantics_4_slice4.md`](R10_semantics_4_slice4.md), "What changed"; [`../policy/rules.md`](../policy/rules.md), introduction.

## 3. Decision semantics 2.0.0, 3.0.0 and 4.0.0

| Version | Selected by | What decides | Source |
|---|---|---|---|
| 2.0.0 | the default `PolicyRules()` (policy 1.7.0), and any ruleset without a gate | Collect-all rule catalog with typed outcomes and findings. The composite pass rate is compared with the baseline (`pass_rate_regression`), and any failed candidate case gives REVIEW (`candidate_case_failures`). | [`R10_phase2a_slice1.md`](R10_phase2a_slice1.md); [`../policy/rules.md`](../policy/rules.md), "Environment configuration" |
| 3.0.0 | `AI_EVAL_POLICY_STATISTICAL_GATE` (requires `AI_EVAL_POLICY_VERSION`) | A paired non-inferiority test with margins on each gating metric. `pass_rate_regression` and `statistical_metric_regression` are retired, and the pass rate becomes descriptive. Release-critical score metrics must be gated or explicitly statistically ungated (D2). | [`../policy/semantics_changelog.md`](../policy/semantics_changelog.md), "2.0.0 -> 3.0.0"; [`R10_phase2c_summary.md`](R10_phase2c_summary.md) |
| 4.0.0 | `AI_EVAL_POLICY_CASE_OUTCOMES` (requires the gate and an explicit version) | The 3.0.0 gate, plus per-case outcomes by risk level. `candidate_case_failures` is retired. An unclassified case BLOCKS (`dataset_not_fully_classified`), and a HIGH-risk FAIL BLOCKS (`case_outcome_failed`). A HIGH-risk REVIEW_REQUIRED is REVIEW, and a HIGH-risk INCONCLUSIVE or missing outcome is INCONCLUSIVE. Each risk level needs resolved coverage (PASS or FAIL over declared cases) at its configured minimum. | [`../policy/semantics_changelog.md`](../policy/semantics_changelog.md), "3.0.0 -> 4.0.0"; [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md) |

Points that hold for all three:
- **Separate catalogs, stable hashes.** Each version has its own catalog, and the earlier catalogs are byte-identical (`tests/policy/test_decision_semantics_4_catalog.py`, `test_earlier_catalogs_are_byte_identical`). An absent gate or absent `case_outcomes` is omitted from the serialised rules, so pinned hashes do not change ([`../policy/rules.md`](../policy/rules.md), "Decision semantics 4.0.0 selector").
- **Under 4.0.0 the policy reads case outcome rows, never the run pass-rate counters.** The rows are derived at evidence-snapshot time from persisted results, the dataset classification and a registry resolution at one injected time. A tampered, deleted or re-revised row refuses the decision before policy evaluation ([`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "What was built" and "Tests").
- **Two documented dead ends under 4.0.0:**
  - A first release is INCONCLUSIVE, because the inherited gate has no baseline and 4.0.0 has no ungated path.
  - Until Phase 4 there is no reviewer, so a HIGH-risk case that would otherwise pass is INCONCLUSIVE ([`../policy/rules.md`](../policy/rules.md), "First releases under 4.0.0" and "No reviewer until Phase 4").

## 4. Judge validation registry rules

The registry decides whether a judge may be trusted for one metric, risk level and tenant. Its pure rules are in `src/ai_eval_platform/validation/` and its storage in migration `0022` ([`../evaluation/judge_validation_registry.md`](../evaluation/judge_validation_registry.md)).

- **Item and label sets.** An item set is question + source document + answer + claims, with one source document per set and a recorded answer origin. A label set needs at least two human annotators, an isolation attestation, and a recorded resolution for every disagreement (same doc, "Item set" and "Human label set").
- **Rates.** Three rates per risk level are judged with Wilson bounds: false accept over all bad answers, false accept in the sensitivity calculation, and false reject. Each is PASS, BREACH or UNDECIDED against approved limits ([`../../src/ai_eval_platform/validation/rates.py`](../../src/ai_eval_platform/validation/rates.py), `StratumRates`). False accept is limited to 0.05 / 0.10 / 0.15 for HIGH / MEDIUM / LOW, and false reject to 0.15, at confidence 0.95, with minimum denominators (same doc, module table and "`judge_validated`"; [`../../src/ai_eval_platform/validation/rates.py`](../../src/ai_eval_platform/validation/rates.py)).
- **`judge_validated`.** It runs twelve ordered checks; the first failure returns its reason code, and only success returns VALIDATED with the exact record id and hash. The checks require, among other things:
  - a pinned model binding (`MUTABLE_ALIAS` gives `MODEL_BINDING_UNPINNED`);
  - a matching tenant;
  - the current tip of the record lineage;
  - a CONFIRMATORY study registered before its results were seen, with no prior exposure or tuning overlap;
  - our own human label evidence;
  - recomputed statistics in which every rate is PASS, and at least one real agent bad answer;
  - a validity window of at most 180 days.

  Source: same doc, "`judge_validated`".
- **External labelled sets** (ContractNLI, ConditionalQA) are never VALIDATED. Their annotation rules cannot be checked, so a pilot gives PILOT_REJECTED or PILOT_INCONCLUSIVE and a confirmatory study gives INCONCLUSIVE. The registry also refuses to store an external label set (same doc, "External labelled sets" and "Fail-closed choices made without asking").
- **Storage.** The five registry tables are append-only. On PostgreSQL, triggers refuse UPDATE and DELETE and enforce record lineage ([`R10_registry_postgres_verification.md`](R10_registry_postgres_verification.md)).
- **Consumer.** Only the 4.0.0 release evidence step reads the registry. A past decision keeps the proof it recorded, so a later revocation changes only new releases ([`R10_semantics_4_slice2.md`](R10_semantics_4_slice2.md), "Past decisions").

## 5. Demo results

`python -m tools.demo.run` runs scenarios A to H on in-memory SQLite. It uses 200 LOW and 200 MEDIUM classified cases with deterministically checked reference answers, seed `20261224`, minima HIGH 1.0 / MEDIUM 0.95 / LOW 0.90, and an `exact_match` gate with margin 0.05. The agent is scripted and the judges are FAKE; no model is called. The expectations were written before the first run ([`R10_demo.md`](R10_demo.md), "Expected outcomes" and "Actual results").

| Scenario | 2.0.0 | 3.0.0 | 4.0.0 |
|---|---|---|---|
| A. First release, no baseline (policy engine only) | REVIEW `candidate_case_failures` | INCONCLUSIVE `metric_comparison_unmeasurable` | INCONCLUSIVE `metric_comparison_unmeasurable` |
| B. Unchanged candidate | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | ALLOWED `all_requirements_satisfied` |
| C. Regressed candidate | BLOCKED `pass_rate_regression` | BLOCKED `metric_meaningful_regression` | BLOCKED `metric_meaningful_regression` |
| D. One HIGH-risk case, no reviewer | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | INCONCLUSIVE `case_outcome_inconclusive` |
| E. `claim_support` with an unvalidated judge | **refused at plan admission** | **refused at plan admission** | INCONCLUSIVE `case_risk_coverage_insufficient` |
| F. Mixed classified and unclassified | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | BLOCKED `dataset_not_fully_classified` |
| G. Synthetic external judge record | — | — | INCONCLUSIVE `case_risk_coverage_insufficient` |
| H. `groundedness` under 2.0.0 | REVIEW, labelled `unvalidated_judge_metrics: groundedness, no_validation_record` | — | — |

What the table shows:
- **2.0.0 sends every release with any failed case to REVIEW**, even an unchanged candidate (B).
- **3.0.0 decides on the gate**, so classification and HIGH-risk cases are invisible to it (D, F).
- **4.0.0 adds the case view.** A HIGH-risk case with no reviewer stops the release (D). An unvalidated judge leaves its cases unresolved (E, G). An incompletely classified dataset blocks (F).
- **In G the external route is closed at every step.** The external evidence is INCONCLUSIVE with `EXTERNAL_ANNOTATION_RULES_UNVERIFIABLE`, the registry refuses the external label set, and the resolution is `RECORD_MISSING`.

**The E mismatch.** The expectation for E under 2.0.0 and 3.0.0 was REVIEW and ALLOWED. The actual result is a refusal before any agent call: the Part D rule refuses a plan that declares `claim_support`, which produces case-outcome evidence only, under a version that cannot use it. The expectation was left unchanged and the difference is reported. The behaviour is the intended fail-closed refusal ([`R10_demo.md`](R10_demo.md), "The one difference"; [`R10_semantics_4_slice1_partD.md`](R10_semantics_4_slice1_partD.md), D2).

## 6. Judge results (external evidence)

These figures were computed by the owner outside the repository. They are reported exactly as given. They are external evidence only: the registry refuses external label sets ([`../evaluation/judge_validation_registry.md`](../evaluation/judge_validation_registry.md), "Fail-closed choices made without asking"). It therefore holds no VALIDATED and no REJECTED record for this judge, and under 4.0.0 the judge resolves `RECORD_MISSING`.

| Set | Judge | Bad accepted | Good rejected | Exact agreement | Rate status |
|---|---|---|---|---|---|
| ContractNLI, 150 items | frozen v3 on `gemini-3.5-flash-lite` | 26/100 (Wilson 95 % 0.184–0.354) | 16/50 (0.208–0.458) | 92/150 | BREACH at every limit |
| ConditionalQA, 21 items | frozen v3 on `gemini-3.5-flash-lite` | 1/14 (0.013–0.315) | 0/7 (0–0.354) | 15/21 | UNDECIDED |

Tuning set, 30 items: flash-lite v3 22/30, flash-lite v4 20/30, `gemini-3.5-flash` v3 19/30. This set is too small to rank the models.

Reading:
- **ContractNLI.** The lower bound for bad answers accepted, 0.184, is above every false-accept limit (0.05, 0.10, 0.15), and the lower bound for good answers rejected, 0.208, is above the 0.15 limit. That is a breach at every risk level under the registry's rule.
- **ConditionalQA.** Each interval contains its limit, so the result is undecided at this size.
- **Why neither can become a registry record.** These are external labels, so even a confirmatory study on them would be INCONCLUSIVE, not REJECTED ([`../evaluation/judge_validation_registry.md`](../evaluation/judge_validation_registry.md), "External labelled sets").
- **Frozen v3.** The frozen judge identity is pinned in [`../evaluation/claim_support_judge.md`](../evaluation/claim_support_judge.md), "Frozen pins", and in [`R10_phase2b_slice7.md`](R10_phase2b_slice7.md).

## 7. Safety findings and how Part D handled them

Part C tested whether an unvalidated judge can loosen a decision, and whether `claim_support` resists prompt injection ([`R10_semantics_4_slice1.md`](R10_semantics_4_slice1.md), section 6).

| Finding (Part C) | Evidence | Part D handling |
|---|---|---|
| **Groundedness loosens decisions.** In 2.0.0 and ungated 3.0.0, an unvalidated groundedness score satisfies a declared metric or threshold. With the rows, 11 of 72 scenarios are ALLOWED; without them they are INCONCLUSIVE. Adding the judge to a plan never loosens; only gating it under 3.0.0 stops it. | section 6.1; 17 strict xfails in `tests/policy/test_unvalidated_judge_cannot_loosen.py` (section 6.4) | **D1:** decisions now carry `unvalidated_judge_metrics`, labelling groundedness `not_validated` / `no_validation_record`. No outcome, rule or hash changed. 4.0.0 refuses to gate an `llm_judge` metric (R4). Since Step 2, a decision recorded before Part D reports `null`, not an empty list ([`R10_unvalidated_judge_api_fix.md`](R10_unvalidated_judge_api_fix.md)). |
| **Errored `claim_support` rows hide a regression.** Under 2.0.0 they removed the passed cases on both versions and turned BLOCKED into REVIEW (2 of 6 scenarios). | section 6.2 | **D2:** a plan declaring `claim_support` is refused under 2.0.0 and 3.0.0 before any agent call ([`R10_semantics_4_slice1_partD.md`](R10_semantics_4_slice1_partD.md), D2). The demo's scenario E shows this refusal. |
| **U+0085 (NEL) is not escaped in the claim-support payload.** The DATA line is not one line under Unicode line boundaries: 4 strict xfails. The `\n` structure and the JSON are intact, and 24 off-schema replies are refused. | section 6.3 | **D3:** deferred to a future judge implementation version; frozen v3 is unchanged. Recorded in [`../evaluation/claim_support_judge.md`](../evaluation/claim_support_judge.md) ([`R10_semantics_4_slice1_partD.md`](R10_semantics_4_slice1_partD.md), D3). |

## 8. Limits

- **The demo uses a scripted agent and fake judges.** The fixture executor could not be used, because it records no `evaluator_set` and every 4.0.0 case would be INCONCLUSIVE ([`R10_demo.md`](R10_demo.md), "How the demo is built", items 1 and 2).
- **Scenario A ran on the policy engine only.** The release service takes the baseline from the plan's required `from_agent_version_id`, so a release without a baseline version cannot go through it (same section, item 3).
- **No human review until Phase 4.** HIGH-risk cases that need review stay INCONCLUSIVE ([`../policy/rules.md`](../policy/rules.md), "No reviewer until Phase 4"; demo scenario D).
- **The claim extractor's error on real answers is not measured.** The extractor has no measured error record ([`R10_phase2b_slice8.md`](R10_phase2b_slice8.md), "Not done"; [`R10_phase2b_wiring_plan.md`](R10_phase2b_wiring_plan.md), the extractor section on how its errors must be measured).
- **English only.** All judge work, the prompt and the external sets above are English (owner statement for this write-up; no repository file measures other languages).
- **The model is an alias.** The frozen judge names `gemini-3.5-flash-lite` ([`../evaluation/claim_support_judge.md`](../evaluation/claim_support_judge.md), "Frozen pins"). A mutable alias can never reach VALIDATED (`MODEL_BINDING_UNPINNED`; [`R10_phase3_plan.md`](R10_phase3_plan.md), section 13.D4 and line 113; [`../evaluation/judge_validation_registry.md`](../evaluation/judge_validation_registry.md), check 3).
- **PostgreSQL was not rerun after the selector.** The last PostgreSQL run was slice 4: 183 passed, 7 Kafka skips ([`R10_semantics_4_slice4.md`](R10_semantics_4_slice4.md), "Verification"; [`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Verification", PostgreSQL row).
- **Kafka was not tested.** No broker was available ([`R10_semantics_4_slice4.md`](R10_semantics_4_slice4.md), "Verification").
- **Other known limits are kept as they are** ([`R10_semantics_4_selector.md`](R10_semantics_4_selector.md), "Known limits"):
  - the deployer does not re-read case outcome rows;
  - `unvalidated_judge_metrics` is unchanged under 4.0.0;
  - the route does not catalog-check 2.0.0;
  - a malformed policy variable exits 1, not 2.

## 9. Next steps

1. **A confirmatory study with our own human labels** (two annotators), on a judge with a pinned model binding. It is the only route to a VALIDATED record ([`../evaluation/judge_validation_registry.md`](../evaluation/judge_validation_registry.md), "`judge_validated`").
2. **A new claim-support implementation version** that escapes U+0085 (Part D, D3).
3. **Measure the claim extractor on labelled answers** ([`R10_phase2b_wiring_plan.md`](R10_phase2b_wiring_plan.md)).
4. **Phase 4 review lifecycle**, so that HIGH-risk cases can be resolved ([`R10_semantics_4_plan.md`](R10_semantics_4_plan.md), section 5.3).
5. **Rerun the PostgreSQL suite after the selector, and run the Kafka tests with a broker.**
6. **The open owner decisions** listed in [`R10_closeout.md`](R10_closeout.md).
