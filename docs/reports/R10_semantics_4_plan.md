# R10 decision semantics 4.0.0 plan: case outcomes and the judge validation registry

Date: 2026-12-23. Status: **plan only**. Whole-document label: **INSPECTED ONLY** for the current-state citations in the live tree, and **NOT VERIFIED** for every proposed rule, schema, integration, command and test. Nothing in this document was implemented, executed or tested. Only this file was created; no source, test, config, migration, other document or Git metadata was changed.

Working directory: `/mnt/c/Users/user/ai-evaluation-platform`. Paths are relative to the repository root unless stated otherwise. No secret file was opened. No number in this plan is presented as measured or decided unless it comes from a cited report line; every unsourced numeric or configuration value is marked **owner decision**.

Authoritative constraints applied throughout:

- `docs/reports/R10_phase2b_plan.md` section 11 wins over sections 0–10. It fixes B1–B6 (`docs/reports/R10_phase2b_plan.md:729-752`).
- B1: a trusted `FAIL` on a HIGH-risk case gives `BLOCKED`; a `FAIL` on a LOW or MEDIUM case is recorded, counted and reported, and its release effect comes from the statistical gate and the absolute thresholds.
- B2: an unresolved HIGH-risk case gives `INCONCLUSIVE` or `REVIEW`. Unresolved LOW and MEDIUM cases are excluded from pass computation and count against an explicit per-risk decision-grade coverage minimum with no default; below the minimum the release is `INCONCLUSIVE`.
- B6: a 4.0.0 policy refuses a dataset that mixes classified and unclassified cases.
- Decision semantics 2.0.0 and 3.0.0 decisions never change. Only 4.0.0 reads case outcomes and the judge validation registry.

---

## 1. Current state

All citations in this section are **INSPECTED ONLY** on 2026-12-23 in the live workspace.

### 1.1 Semantics versions, catalogs and precedence

| Claim | Live evidence | Label |
|---|---|---|
| Supported versions are `1.0.0`, `2.0.0`, `3.0.0`; deployable versions are `{2.0.0, 3.0.0}`. There is no `4.0.0`. | `src/ai_eval_platform/policy/rule_catalog.py:68-74`. | INSPECTED ONLY |
| Catalog precedence is `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED`; ties use the catalog priority. | `src/ai_eval_platform/policy/rule_catalog.py:10-14`, `:76-85`. | INSPECTED ONLY |
| A catalog exists per version; `catalog_for_version` rejects an unknown version. | `src/ai_eval_platform/policy/rule_catalog.py:101-180`, `:183-187`. | INSPECTED ONLY |
| 3.0.0 retires `pass_rate_regression` and `statistical_metric_regression` and adds four statistical-gate rules; all other 2.0.0 rules, including `candidate_case_failures` (REVIEW, priority 190) and `all_requirements_satisfied` (ALLOWED, priority 200), are inherited. | `src/ai_eval_platform/policy/rule_catalog.py:120-121`, `:161-174`. | INSPECTED ONLY |
| Rules categories currently available include `policy_configuration`, `measurement_sufficiency`, `human_review`, `dataset_integrity`, `acceptance`, and `statistical_evidence`. | `src/ai_eval_platform/policy/rule_catalog.py:17-28`. | INSPECTED ONLY |
| The engine collects all findings, skips `all_requirements_satisfied` until the other checks finish, matches it only when no other rule matched, and chooses the primary finding by minimum `(outcome_precedence, priority)`. | `src/ai_eval_platform/policy/engine.py:1542-1583`. | INSPECTED ONLY |

### 1.2 Policy rules, version selection and hash preservation

| Claim | Live evidence | Label |
|---|---|---|
| `PolicyRules` is frozen with `extra="forbid"`; default `policy_version` is `1.7.0`; `statistical_gate` defaults to `None`. | `src/ai_eval_platform/policy/engine.py:115-126`, `:198`. | INSPECTED ONLY |
| A ruleset with `statistical_gate` must not reuse an ungated default version `1.7.0` or `1.7.1`. | `src/ai_eval_platform/policy/engine.py:201-205`; `src/ai_eval_platform/policy/statistical_gate.py:24`. | INSPECTED ONLY |
| An absent statistical gate is omitted from the serialized dump so existing policy hashes stay byte-identical. | `src/ai_eval_platform/policy/engine.py:262-265`. | INSPECTED ONLY |
| `rules_content_hash` hashes the full `model_dump(mode="json")`; any new field must therefore be omitted when absent or existing pinned hashes change. | `src/ai_eval_platform/policy/engine.py:800-801`; hazard also recorded at `docs/reports/R10_phase2c_plan.md:38` and `docs/reports/R10_phase2b_plan.md:439`, `:476`. | INSPECTED ONLY |
| `decision_semantics_version_for` returns only `2.0.0` (no gate) or `3.0.0` (gate); the engine selects that catalog, verifies supplied gate evidence against the pinned gate rules, and stamps the selected version on the evaluation. | `src/ai_eval_platform/policy/engine.py:804-807`, `:855-871`, `:1574-1583`. | INSPECTED ONLY |
| The engine requires checker coverage of the entire selected catalog and rejects a catalog mismatch or partial evaluation order. | `src/ai_eval_platform/policy/engine.py:1533-1540`. | INSPECTED ONLY |
| 3.0.0 `candidate_case_failures` fires on `subject.failed_cases > 0` unless `review_on_candidate_case_failure` is false; the reason text says the pass rate is descriptive under a gate. | `src/ai_eval_platform/policy/engine.py:1359-1369`. | INSPECTED ONLY |

### 1.3 3.0.0 statistical gate and persisted evidence

| Claim | Live evidence | Label |
|---|---|---|
| The gate rules require at least one gating metric with a margin, gating metrics must be binary or bounded-continuous higher-is-better scores, and `statistically_ungated_metrics` must be disjoint from gating metrics. | `src/ai_eval_platform/policy/statistical_gate.py:20-97`. | INSPECTED ONLY |
| Gate defaults include `min_effective_pairs = 15` and `min_pairs_continuous_noninferiority = 100`; `max_unpaired_fraction` defaults to `0.0`; `GATE_METHOD_VERSION` is `paired-gate/2`. | `src/ai_eval_platform/policy/statistical_gate.py:20-24`, `:27-40`. | INSPECTED ONLY |
| Gate evidence statuses are `NON_INFERIOR`, `MEANINGFUL_REGRESSION`, `UNDERPOWERED` and `UNMEASURABLE`; an `UNMEASURABLE` metric must carry a reason. | `src/ai_eval_platform/policy/statistical_gate.py:112-148`. | INSPECTED ONLY |
| The 3.0.0 gate labels every result whose engine kind includes `llm_judge` as `judge_not_validated`; this is a 3.0.0 path and must not change for 3.0.0. | `src/ai_eval_platform/release/statistical_gate.py:147-155`, `:257-258`. | INSPECTED ONLY |
| Gate evidence is embedded in the snapshot context and its hash, persisted to `statistical_gate_evidence`, and re-verified during decision evaluation; an unexpected gate context without a pinned gate is refused. | `src/ai_eval_platform/release/service.py:1974-2013`, `:2049-2060`, `:2235-2252`; migration `src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql:1-30`. | INSPECTED ONLY |

### 1.4 Case classification and pure case outcomes

| Claim | Live evidence | Label |
|---|---|---|
| Static classification lives under `metadata_json["case_classification"]` and has exactly `risk` (`LOW`/`MEDIUM`/`HIGH`), `reference_available`, `derivable`, `review_requirement` (`NONE`/`GENERAL`/`EXPERT`); a present malformed object is rejected, and only an absent key means unclassified. | `src/ai_eval_platform/cases/classification.py:17-58`, `:91-134`. | INSPECTED ONLY |
| `CaseEvidence` takes a required `CaseClassification`, plus execution, measurement, judgment, `judge_validated`, claim verdicts, context evidence, verification, review status and reviewer availability. | `src/ai_eval_platform/cases/outcomes.py:152-185`; `docs/cases/case_outcomes.md:5-20`. | INSPECTED ONLY |
| `derive_case_outcome` is a pure function with version `case-outcome/1` and implements the B3 first-match rows; a judge is trusted only when `judge_validated` is true and context evidence is `PRESENT`. | `src/ai_eval_platform/cases/outcomes.py:19-23`, `:197-207`, `:231-322`; `docs/cases/case_outcomes.md:3`, `:24-43`. | INSPECTED ONLY |
| An unvalidated judge consulted on a case produces untrusted measurement `INCONCLUSIVE` with reason code `judge_not_validated`; it never silently passes or fails. | `src/ai_eval_platform/cases/outcomes.py:280-291`, `:117`. | INSPECTED ONLY |
| Case outcomes have no persistence and no production caller; `docs/cases/case_outcomes.md` explicitly leaves B1, B2, B6, migration `0021` and release effect to 4.0.0. | `docs/cases/case_outcomes.md:3`, `:57-65`; live `src/ai_eval_platform/cases/` contains only `classification.py`, `outcomes.py`, `__init__.py`. | INSPECTED ONLY |

### 1.5 Judge validation registry derivation and proof

| Claim | Live evidence | Label |
|---|---|---|
| The pure registry package exists under `src/ai_eval_platform/validation/` with no database, file, network or clock access and no runtime caller. | `docs/evaluation/judge_validation_registry.md:1-10`; live `src/ai_eval_platform/validation/` modules (`canonical.py`, `derivation.py`, `external.py`, `item_set.py`, `judge_outcomes.py`, `labels.py`, `rates.py`, `strata.py`). | INSPECTED ONLY |
| The derivation request is `manifest_hash`, `metric_name`, `risk_level`, `tenant_id`; `judge_validated(...)` takes explicit `now`, confidence and result-limit parameters and returns `validated`, a closed `reason_code`, and on success the exact `record_id` and `record_content_hash`. | `src/ai_eval_platform/validation/derivation.py:118-124`, `:234-243`, `:634-658`; `docs/evaluation/judge_validation_registry.md:58-70`. | INSPECTED ONLY |
| `ValidationRecordView` carries stored status/type, identity, study/exposure/label/hash/statistics/validity fields; the record content hash is recomputed and checked; check order is fail-closed with a closed reason-code vocabulary. | `src/ai_eval_platform/validation/derivation.py:166-214`, `:258-270`, `:596-614` (as documented in `docs/reports/R10_phase3_plan.md:592-614`). | INSPECTED ONLY |
| `judge_validated` has no production producer today; a future 4.0.0 adapter must copy the record id and content hash alongside the bool so a past decision keeps the exact record after correction, revocation or expiry. | `docs/reports/R10_phase3_plan.md:35-41`, `:590`; `docs/evaluation/judge_validation_registry.md:58-70`. | INSPECTED ONLY |
| The registry data model is proposed as five immutable/append-only tables (`judge_validation_item_sets`, `judge_validation_label_sets`, `judge_validation_studies`, `judge_validation_item_set_exposures`, `judge_validation_records`) with `VALIDATED` limited to a 180-day validity window and explicit per-risk Wilson bounds and limits. | `docs/reports/R10_phase3_plan.md:148-347`, `:364-394`, `:508-517`. | INSPECTED ONLY (proposal, NOT VERIFIED) |

### 1.6 Consumers and documentation

| Claim | Live evidence | Label |
|---|---|---|
| The deployer refuses a decision whose semantics version is not in `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` (`{2.0.0, 3.0.0}`), and checks the recorded rule outcome and category against that version's catalog. | `src/ai_eval_platform/deployment/deployer.py:27`, `:70-96`. | INSPECTED ONLY |
| The release route reports an `allowed` decision as `allowed` for 2.0.0 without a catalog check, validates 3.0.0 against the 3.0.0 catalog, and reports any other version as `failed`. | `src/ai_eval_platform/api/release_routes.py:492-518`. | INSPECTED ONLY |
| Existing tests pin deployable and route behavior: `1.0.0` and unknown versions are refused; `2.0.0` and `3.0.0` are accepted; 3.0.0 outcomes are catalog-checked. | `tests/policy/test_slice1_consumers.py:27-28`, `:77-88`; `tests/deployment/test_deployment_semantics.py`; `tests/deployment/test_deployment_semantics_3.py:35-68`; `tests/api/test_release_route_semantics_3.py:17-38`. | INSPECTED ONLY |
| `docs/policy/rules.md` documents version-specific rule entries and deployer/route behavior; `docs/policy/semantics_changelog.md` documents 1.0.0→2.0.0 and 2.0.0→3.0.0 changes. | `docs/policy/rules.md:1-15`, `:434-470`; `docs/policy/semantics_changelog.md:1-70`. | INSPECTED ONLY |

### 1.7 Migrations, storage and boundary

| Claim | Live evidence | Label |
|---|---|---|
| The live packaged migration chain is `0000` through `0020`; `0021` is absent. `0020` stores persisted statistical gate evidence. | Live listing of `src/ai_eval_platform/migrations/`; `src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql:1-30`; `docs/reports/R10_phase3_plan.md:94`. | INSPECTED ONLY |
| B5 reserves migration `0021` for `case_outcomes` only; the user/reviewer lifecycle moves to Phase 4; registry tables use `0022` or later only after `0021` exists. | `docs/reports/R10_phase2b_plan.md:751`; `docs/reports/R10_phase3_plan.md:26`, `:141`, `:150`; `docs/reports/R10_phase2b_wiring_plan.md:226-237`, `:289-291`. | INSPECTED ONLY |
| `PolicyDecision` already stores `decision_semantics_version` with default `1.0.0`, plus `human_review_required` and `human_review_outcome`; decision details are persisted as JSON. | `src/ai_eval_platform/storage/models.py:559-598`; `src/ai_eval_platform/release/service.py:2548-2620`. | INSPECTED ONLY |
| `release/service.py` builds `PolicySubject`, calls `evaluate_release_policy`, enforces idempotent decision reuse keyed by evidence bundle and policy version, and refuses stale/relabeled decisions. | `src/ai_eval_platform/release/service.py:2456-2497`, `:2510-2544`, `:2546-2620`. | INSPECTED ONLY |
| Existing documentation records pre-existing migration/PG limitations: the packaged runner cannot apply `0014` on empty PostgreSQL through psycopg because of `%I`; some PG fixtures point at a stale top-level migrations directory. | `docs/reports/R10_phase2c_summary.md:173-180`. | INSPECTED ONLY |

---

## 2. Decision semantics 4.0.0 rules

Everything in this section is a **NOT VERIFIED** proposal. Rule ids, category names, priority integers, reason-code strings and config field names are owner decisions unless already fixed by B1–B6 or an earlier plan.

### 2.1 Scope and separation from earlier versions

1. `4.0.0` is a new catalog and a new selection path. It inherits the complete 3.0.0 catalog and statistical gate behavior unchanged except for the explicit 4.0.0 changes listed in section 2.2.
2. `2.0.0` and `3.0.0` catalogs, checkers, version selection, `PolicyRules` serialization, policy hashes, release-route behavior and deployment behavior remain untouched. No 4.0.0 field or rule may appear in a 2.0.0 or 3.0.0 evaluation.
3. Only a 4.0.0 evaluation reads persisted case outcomes and the validation registry. The 3.0.0 `judge_not_validated` gate path (`release/statistical_gate.py:257-258`) is not changed.
4. 4.0.0 is selected only by explicit pinned rules configuration, never by the mere presence of case rows, a registry record or a dataset classification. Default configuration must keep producing `2.0.0` until the owner approves another default (owner decision 4).
5. New `PolicyRules` fields for 4.0.0 are omitted from `model_dump(mode="json")` when absent (the existing pattern at `policy/engine.py:262-265`), and a test must pin the existing 2.0.0 and gated 3.0.0 hashes unchanged.

### 2.2 4.0.0 catalog changes

The inherited 3.0.0 rules keep their rule ids, outcomes, categories and priorities. The 4.0.0 catalog makes only these changes:

| Rule id (proposed; owner decision 1) | Outcome | Category (proposed) | Trigger and inputs | Reason codes |
|---|---|---|---|---|
| `candidate_case_failures` retired | — | — | Removed from the 4.0.0 catalog only. Keeping it would turn every LOW/MEDIUM `FAIL` into `REVIEW` and contradict B1. 3.0.0 keeps it unchanged. | n/a |
| `case_outcome_failed` | `BLOCKED` | `human_review` or a new case-outcome category (owner decision) | At least one classified candidate case with risk `HIGH` has derived case outcome `FAIL` (B1). A LOW or MEDIUM `FAIL` never matches this rule. Inputs: verified case outcome snapshots (outcome, risk, rule, reason codes) for the candidate execution and dataset content hash. | Proposed closed code `high_risk_case_failed`; the case snapshot's own `CaseReasonCode` values (`verification_incorrect`, `judgment_not_supported`, `judgment_contradicted`, `review_completed_fail`, etc.) are copied into finding metrics/details, not used as policy reason codes. |
| `case_review_required` | `REVIEW` | `human_review` | At least one classified candidate case has derived outcome `REVIEW_REQUIRED`. Per B2 this applies to unresolved HIGH-risk cases when a reviewer is available; before Phase 4 `reviewer_available` is always `false`, so production produces `INCONCLUSIVE` instead (section 5). Inputs: case outcome summaries and review state. | Proposed closed code `case_review_required`. |
| `case_outcome_inconclusive` | `INCONCLUSIVE` | `measurement_trust` or `human_review` (owner decision) | At least one classified HIGH-risk candidate case has derived outcome `INCONCLUSIVE` (B2). LOW/MEDIUM `INCONCLUSIVE` cases do not match this rule; they are excluded from pass computation and counted in the per-risk coverage rule. Inputs: case outcome summaries by risk and reason codes. | Proposed closed code `unresolved_high_risk_case`; case reason codes are carried in finding metrics/details. |
| `case_risk_coverage_insufficient` | `INCONCLUSIVE` | `measurement_sufficiency` | For at least one risk level (`HIGH`, `MEDIUM`, `LOW`), the resolved-case coverage for the candidate's declared classified cases is below the explicit policy minimum required by B2. There is no default minimum: absent config refuses the 4.0.0 decision or matches a configuration rule (owner decision 3). Inputs: per-risk declared count, resolved/pass-eligible count, excluded/unresolved count and configured minimums. | Proposed closed code `risk_coverage_below_minimum`; finding metrics record each risk level's observed and expected coverage. |
| `mixed_classification_dataset` | `BLOCKED` | `dataset_integrity` | The candidate execution's selected dataset contains at least one classified and at least one unclassified case (B6). Refuse before a pass is computed. Inputs: per-dataset classification presence/counts and dataset content hashes. | Proposed closed code `mixed_classified_unclassified_dataset`. |

Notes on the catalog:

- The earlier Phase 2b proposal named three case rules (`case_outcome_failed`, `case_review_required`, `case_outcome_inconclusive`) at `docs/reports/R10_phase2b_plan.md:421-426`. B1 and B2 in section 11 win: `case_outcome_failed` is narrowed to HIGH-risk trusted `FAIL`, LOW/MEDIUM `FAIL` has no per-case policy rule, and B2 requires the per-risk coverage rule. The owner must confirm the final ids and whether `case_risk_coverage_insufficient` and `mixed_classification_dataset` are catalog rules or pre-policy refusals.
- `all_requirements_satisfied` remains the sole `ALLOWED` rule and matches only when no other rule matched (`policy/engine.py:1549-1568`). In 4.0.0 its matching condition is: execution/evidence gates pass, the inherited 3.0.0 statistical gate and thresholds pass, the dataset is all-classified (or the owner confirms an all-unclassified path), no HIGH-risk case blocks/reviews/is inconclusive, per-risk coverage meets the configured minimum, and all remaining policy conditions pass.
- No separate rule is added for an unvalidated judge. It already flows into the case outcome as `INCONCLUSIVE` with `judge_not_validated` (`cases/outcomes.py:280-291`): HIGH-risk unresolved then matches `case_outcome_inconclusive`; LOW/MEDIUM unresolved counts against coverage. This avoids double-counting a single judge-validation failure.

### 2.3 Inputs to `PolicySubject` for 4.0.0

The following are **NOT VERIFIED** proposed fields, defaulted empty so 2.0.0/3.0.0 subject construction is unchanged:

| Input group | Fields | Source and binding |
|---|---|---|
| Case outcome summaries | One immutable record per candidate `(evaluation_run_id, case_id, revision)` with dataset version id, case id, risk, outcome (`PASS`/`FAIL`/`REVIEW_REQUIRED`/`INCONCLUSIVE`), rule, reason codes, context/measurement/judge inputs summary, content hash | Latest verified revision from protected `case_outcomes` snapshots; derived by `derive_case_outcome` from persisted classification/results; never from run pass-rate counters (`release/service.py:2460-2462` counters remain descriptive). |
| Risk coverage | Per-dataset and per-risk declared classified counts, resolved counts, excluded/unresolved counts, coverage ratio | Recomputed from verified case snapshots and the finalized dataset classification; dataset content hash verified with `verify_finalized` (pattern cited at `docs/reports/R10_phase2b_plan.md:436`, `:455`). |
| Judge validation proofs | For every consulted judge: manifest hash, metric name, risk level, `judge_validated` bool, derivation reason code, exact `record_id` and `record_content_hash` (nullable when not validated) | Output of `validation/derivation.py:634-658` scoped to tenant and evaluated at a recorded timestamp; copied into case snapshot and decision evidence (section 4). |
| Classification integrity | Dataset ids, dataset content hashes, classified/unclassified case counts and mixed-dataset marker | Parsed strictly with `parse_case_classification` (`cases/classification.py:91-134`) while verifying finalized datasets; malformed classification is a dataset integrity error, never defaulted. |
| Evidence digest | Deterministic digest of the verified case-outcome payload and judge-validation proofs | Included in the evidence snapshot context and content hash in the same pattern as `reliability_evidence_hash` and statistical gate evidence (`release/service.py:1989-2013`), and re-verified on decision re-entry (pattern `release/service.py:2235-2252`). |

### 2.4 4.0.0 configuration and explicit owner decisions

A proposed `PolicyRules` addition is a 4.0.0 case-outcome configuration object, for example:

- an explicit selector that makes the pinned ruleset a 4.0.0 policy (owner confirms the field name and environment variable);
- per-risk minimum coverage values for `HIGH`, `MEDIUM`, `LOW` with **no defaults**: every 4.0.0 policy must supply all three explicitly, or the policy is refused during configuration/evaluation (B2);
- optional knobs the owner wants to confirm, such as whether an all-unclassified dataset may use 4.0.0 at all (B6 only says a mixed dataset is refused; recommendation is to require all-classified for 4.0.0, owner decision 2).

Any numeric minimum, precision/rounding rule, coverage numerator/denominator definition, environment-variable name and default behavior is an **owner decision**; none is invented here.

### 2.5 Precedence and result semantics

4.0.0 uses the existing outcome precedence `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED` and ties by catalog priority (`policy/rule_catalog.py:76-85`; `policy/engine.py:1571-1573`). Proposed relative ordering within one outcome is an owner decision (owner decision 1); the integer priority values must be unique across the 4.0.0 catalog because the catalog tests require unique total priorities (`tests/policy/test_rule_catalog.py:93`). Proposed semantics:

1. A mixed classified/unclassified dataset or a HIGH-risk trusted `FAIL` produces `BLOCKED`; a `BLOCKED` finding always wins.
2. Otherwise a HIGH-risk case `REVIEW_REQUIRED` produces `REVIEW`.
3. Otherwise a HIGH-risk unresolved `INCONCLUSIVE` case or insufficient per-risk coverage produces `INCONCLUSIVE`.
4. `ALLOWED` only if no other finding matched and every inherited 3.0.0 gate/threshold and 4.0.0 coverage condition passed.

Reason codes on new findings are closed machine strings (proposed names above); human-readable reasons remain separate text fields as in current findings. Findings carry observed/expected numeric metrics only, matching the existing trace rule (`tests/policy/test_rule_catalog.py:239`).

---

## 3. Composition with the 3.0.0 statistical gate without double-counting

Everything in this section is a **NOT VERIFIED** design proposal; the cited current behavior is **INSPECTED ONLY**.

### 3.1 What the inherited 3.0.0 gate does

- 3.0.0 retires `pass_rate_regression` and `statistical_metric_regression`; the composite pass rate is descriptive only (`docs/policy/semantics_changelog.md:37-55`; `policy/rule_catalog.py:161-174`).
- The gate computes per-metric paired non-inferiority from per-case metric measurements; `max_unpaired_fraction` defaults to `0.0`, so a missing/failed case measurement on either side makes that metric `UNMEASURABLE` (`policy/statistical_gate.py:35`; `docs/reports/R10_phase2c_summary.md:184`).
- 3.0.0 labels `llm_judge` engine results as `judge_not_validated` regardless of any registry (`release/statistical_gate.py:257-258`).

### 3.2 4.0.0 composition rules

1. **Inherit the gate unchanged.** 4.0.0 adds case-outcome rules around the same statistical gate evidence. It does not change gate metric definitions, margins, alpha, pairing, multiplicity or persisted gate evidence format.
2. **Case outcomes never modify metric measurements or gate pair counts.** The gate consumes per-metric result measurements exactly as under 3.0.0. Case outcomes are a separate, deterministic aggregation used only by the new 4.0.0 case rules. This is what prevents adding a failed case twice (once in a case-failure rule and once as a removed pair or metric failure).
3. **LOW/MEDIUM `FAIL` has no 4.0.0 per-case policy rule.** Per B1 it is recorded, counted and reported in case evidence and decision details; its release effect is only through the inherited statistical gate and absolute `metric_thresholds` rules (`metric_below_threshold` etc.). It is not an input to a new 4.0.0 rule, and it does not alter gate inputs.
4. **LOW/MEDIUM unresolved cases are excluded from pass computation and counted only against coverage.** They do not trigger `case_outcome_inconclusive` or `case_review_required` under this reading of B2. If the inherited gate also finds a metric UNMEASURABLE because of the same missing measurement, that is an independent gate result (`metric_comparison_unmeasurable`, `INCONCLUSIVE`) and is reported as its own finding; it is not a second case-outcome penalty and the engine remains collect-all (`policy/engine.py:1542-1573`).
5. **HIGH-risk trusted `FAIL` is a separate BLOCKED rule.** Because `candidate_case_failures` is retired in 4.0.0 and the pass-rate regression rule was already retired in 3.0.0, a HIGH-risk `FAIL` is counted exactly once in policy rule terms (`case_outcome_failed`). If the same case also causes an inherited gate regression or threshold failure, both findings remain visible in `findings`; the primary rule is chosen by precedence and priority, not by summing penalties.
6. **Unresolved HIGH-risk case** maps to the 4.0.0 case rule only (REVIEW when `REVIEW_REQUIRED`, INCONCLUSIVE when `INCONCLUSIVE` under B2). It does not add a second case rule for judge validation.
7. **Pass computation exclusion** in B2 is implemented in the 4.0.0 per-risk coverage denominator/numerator definition, not by rewriting run counters or `PolicySubject.total_cases/passed_cases/failed_cases`. Those existing counters stay unchanged for compatibility and descriptive reporting (`release/service.py:2780-2803`, `:3190-3194` as cited in `docs/reports/R10_phase2b_plan.md:440`).
8. **No gate change for registry-validated judges in this plan.** Although 4.0.0 may derive `judge_validated = true` for a case outcome from a registry record, the inherited 3.0.0 gate still marks `llm_judge` metrics `judge_not_validated` unless a separate owner decision authorizes a 4.0.0-only gate change. Keeping the gate unchanged preserves 3.0.0 decisions and avoids an implicit second path for registry trust. The consequence is documented: a validated LLM judge may improve/derive a case outcome but a gated LLM-judge metric remains UNMEASURABLE in this plan.
9. **`all_requirements_satisfied`** matches only when every inherited 3.0.0 check and every 4.0.0 case/coverage check is non-matching (`policy/engine.py:1549-1568`), so the gate and the new rules compose by conjunction without duplicate scoring.

### 3.3 Explicit non-double-counting matrix

| Case condition | 4.0.0 case rule | Inherited gate/threshold effect | Notes |
|---|---|---|---|
| HIGH-risk trusted `FAIL` | `case_outcome_failed` → BLOCKED | Gate evaluates its own metric evidence independently; threshold may also match | No `candidate_case_failures`; no pass-rate rule |
| LOW/MEDIUM trusted `FAIL` | none (recorded/counted/reported) | Gate and thresholds only | Per B1 |
| HIGH-risk `REVIEW_REQUIRED` | `case_review_required` → REVIEW | Gate rules may also match | Non-HIGH review state is not a per-case 4.0.0 rule |
| HIGH-risk `INCONCLUSIVE` | `case_outcome_inconclusive` → INCONCLUSIVE | Gate may independently report unmeasurable | Case rule carries case reason codes |
| LOW/MEDIUM `INCONCLUSIVE` or unresolved | none for that case; counted in `case_risk_coverage_insufficient` if below minimum | Gate may independently report unmeasurable | Excluded from pass computation per B2 |
| Any risk below configured coverage minimum | `case_risk_coverage_insufficient` → INCONCLUSIVE | Independent | Minimum is explicit owner config, no default |
| Mixed classified/unclassified dataset | `mixed_classification_dataset` → BLOCKED | Evaluation should not reach a pass decision | B6 |
| Unvalidated judge on a consulted case | None directly; case outcome is INCONCLUSIVE `judge_not_validated` | 3.0.0 gate still `judge_not_validated` for LLM-judge metrics | Only HIGH-risk unresolved gets per-case rule; LOW/MEDIUM goes to coverage |
| All cases resolved PASS and gate/thresholds pass | `all_requirements_satisfied` → ALLOWED | Gate NON_INFERIOR and thresholds met | Only if no other finding matched |

---

## 4. Registry-derived `judge_validated` and stored record proof

Everything in this section is a **NOT VERIFIED** integration proposal. The pure derivation behavior cited is **INSPECTED ONLY**.

### 4.1 Current gap

- `CaseEvidence.judge_validated` is only a boolean input (`cases/outcomes.py:165`, `:177`); `derive_case_outcome` uses it only together with `context_evidence is PRESENT` to decide whether judge verdicts are trusted (`cases/outcomes.py:238`, `:243-246`), and reports `judge_not_validated` when a consulted judge is not validated (`:280-291`).
- No production code computes that boolean (`docs/cases/case_outcomes.md:3`, `:65`). The pure registry derivation returns `validated`, `reason_code`, `record_id`, `record_content_hash`, `manifest_hash`, `metric_name` and `risk_level` (`validation/derivation.py:234-243`, `:634-658`), but nothing in the runtime calls it.
- Until migration `0021` and the registry tables (`0022` or later) exist and an approved 4.0.0 consumer reads them, every production `judge_validated` value stays `false` and the unvalidated-judge path stays `INCONCLUSIVE` (`docs/reports/R10_phase2b_wiring_plan.md:238`, `:243`, `:290`).

### 4.2 4.0.0 adapter rules

1. **Resolve per exact identity stratum.** For each consulted judge in a candidate case, the 4.0.0 adapter builds `JudgeValidationRequest(manifest_hash, metric_name, risk_level, tenant_id)` from persisted, hash-verified manifest and classification data. `risk_level` is the case's classification risk. The resolver must use an explicit tenant scope; `NULL` means explicitly unowned, never everyone (`docs/reports/R10_phase3_plan.md:345-347`; `validation/derivation.py:118-124`).
2. **Use the pure derivation as the only decision source.** The adapter passes `now` (an injected aware UTC timestamp), the manifest view, current-tip record view and evidence bundle to `judge_validated(...)` with the explicit owner-approved parameters: confidence `0.95`, false-accept limits `0.05` HIGH / `0.10` MEDIUM / `0.15` LOW, false-reject limit `0.15` (`docs/reports/R10_phase3_plan.md:574`; `docs/evaluation/judge_validation_registry.md:58-70`). No default is supplied by the adapter.
3. **A bool alone is never accepted as proof.** A case outcome may set `judge_validated = true` only when the derivation returns `validated = True`, `reason_code = VALIDATED`, and non-null `record_id` and `record_content_hash`. Any failure (`RECORD_MISSING`, `RECORD_EXPIRED`, `RECORD_REVOKED`, `RECORD_REJECTED`, `RECORD_INCONCLUSIVE`, `VALIDITY_PERIOD_INVALID`, hash mismatch, tenant mismatch, label/statistics ineligibility, etc.) sets `judge_validated = false` and preserves the derivation `reason_code` in the case-outcome proof so the existing case outcome yields `INCONCLUSIVE` with `judge_not_validated` when a judge was consulted.
4. **Risk levels do not cross-validate.** A `VALIDATED` record for `HIGH` does not validate `LOW` or `MEDIUM`: risk level is part of the record identity and the resolver request (`docs/reports/R10_phase3_plan.md:289-292`, `:452`). Each case receives the derivation result for its own risk stratum.
5. **Correction, revocation and expiry are effective from the moment of resolution.** The resolver reads the current tip and the injected clock; a superseded/revoked/expired record fails closed with its derivation reason code. An old case-outcome snapshot or policy decision is never rewritten when the registry changes (`docs/reports/R10_phase3_plan.md:364-382`, `:590`).
6. **3.0.0 gate isolation.** The adapter is called only by the 4.0.0 path. It does not change `release/statistical_gate.py:257-258`, does not change 2.0.0/3.0.0 decisions, and does not make a 3.0.0 `llm_judge` gate result measured (section 3.2 item 8).

### 4.3 Where the proof must be stored

The exact record id/content hash must survive in two places, both bound into immutable persisted evidence:

| Location | Required content | Purpose |
|---|---|---|
| Case outcome snapshot (`case_outcomes` table, migration `0021`, plus case-outcome details JSON) | For each consulted judge: `manifest_hash`, `metric_name`, `risk_level`, `judge_validated`, derivation `reason_code`, `record_id` (nullable), `record_content_hash` (nullable), resolution `now`/evaluation timestamp, tenant scope | Makes the case outcome reproducible and shows which exact record produced the bool; a later registry change cannot silently reinterpret the snapshot. |
| Release decision evidence and decision details (`evidence_bundles.context` digest and `PolicyDecision.details`) | The same proof fields for every judge consulted in the decision, plus a deterministic digest of all case-outcome snapshots and their content hashes | Binds the decision to the exact case outcomes/registry records it used; copies both `record_id` and `record_content_hash`, not only the bool (`docs/reports/R10_phase3_plan.md:590`); follows the `reliability_evidence_hash`/statistical gate evidence pattern at `release/service.py:1989-2013`, `:2564-2619`. |

Proposed storage rules (owner must confirm exact JSON keys before implementation):

- Never write `judge_validated: true` without a non-empty `record_id` and 64-hex `record_content_hash`; a schema/validator failure is a fail-closed decision error, not `true`.
- Preserve the derivation `reason_code` for both true and false outcomes; the closed vocabulary is defined at `validation/derivation.py:596-614` (`docs/reports/R10_phase3_plan.md:612`).
- On re-verification of a decision's evidence, recompute/verify the case-outcome snapshot hashes and confirm the stored proof fields still match the stored snapshot, then resolve the registry only for a new decision. Never re-resolve a past decision in place (`release/service.py:2515-2544`, `:2622-2640`; `docs/reports/R10_phase2b_plan.md:444-446`).
- Registry resolution failures (missing record, integrity mismatch, malformed payload) are recorded as `judge_validated = false` with the derivation reason code and produce the ordinary unvalidated-judge `INCONCLUSIVE` case outcome; a corrupt persisted `case_outcomes` snapshot itself is refused as evidence tampering before policy evaluation.
- No secret material, provider credentials or raw prompt/response payloads are copied into the proof; only identifiers, hashes, reason codes and the derivation inputs summary already permitted by the registry design.

### 4.4 Registry-dependent boundary and sequencing

- The 4.0.0 adapter and proof fields cannot be tested end-to-end until migration `0021` exists (for `case_outcomes`) and the registry storage migration (`0022` or later) exists with repositories. Pure derivation tests can be written earlier against `validation/derivation.py`; storage and PostgreSQL tests are blocked without those migrations and `DATABASE_URL`.
- Even after storage exists, an unclassified or malformed case never receives a proof; B6 refuses mixed datasets and malformed classification is a dataset integrity error.
- The bool-and-proof contract is the only way a 4.0.0 case outcome can treat a judge as validated. An operator cannot set it by assertion, dataset metadata or API call.

---

## 5. The no-reviewer dead-end: options, safety costs and recommendation

Everything in this section is a **NOT VERIFIED** recommendation; current state citations are **INSPECTED ONLY**.

### 5.1 The dead-end in current and proposed behavior

- Until Phase 4, `reviewer_available` is always `false` in production paths (B5; `docs/cases/case_outcomes.md:18`; `docs/reports/R10_phase2b_wiring_plan.md:194`, `:291`).
- For HIGH-risk cases, `effective_review_requirement` is at least `GENERAL` even when the dataset says `NONE` (`cases/classification.py:46-54`).
- `derive_case_outcome` checks trusted FAIL row 3 before the review row 4 (`cases/outcomes.py:265-278`): a HIGH-risk case with a trusted deterministic failure or trusted judge failure returns `FAIL` without needing a reviewer; an otherwise pass-eligible, pending, unavailable or ambiguous HIGH-risk case needs review, and with `reviewer_available=false` returns `INCONCLUSIVE` with `reviewer_unavailable` (`cases/outcomes.py:268-278`, `:293-303`).
- Under B1 a HIGH-risk trusted `FAIL` blocks (`case_outcome_failed`). Under B2 an unresolved HIGH-risk case gives `INCONCLUSIVE` or `REVIEW`; with no reviewer only `INCONCLUSIVE` is reachable. Therefore, under 4.0.0 today, any dataset containing a HIGH-risk case that would otherwise pass can never reach `ALLOWED`; the release is `INCONCLUSIVE` until Phase 4 or until the owner changes the rule. This is a deliberate fail-closed dead-end, not a missing check.

### 5.2 Options

| Option | Behavior | Safety cost | Operational cost / notes |
|---|---|---|---|
| **A. Keep fail-closed `INCONCLUSIVE` until Phase 4 (recommended)** | HIGH-risk unresolved cases remain `INCONCLUSIVE`; `case_outcome_inconclusive` gives release `INCONCLUSIVE`; no unreviewed HIGH-risk pass. HIGH-risk trusted FAIL still blocks. | Lowest safety cost: never allows an unreviewed HIGH-risk pass and never silently downgrades HIGH risk. | Every 4.0.0 dataset with a pass-eligible HIGH-risk case is blocked from `ALLOWED` until the Phase 4 review subsystem exists. Owner must schedule Phase 4 or avoid HIGH-risk datasets in early 4.0.0 releases. |
| B. Waive review for HIGH-risk deterministic `VERIFIED_CORRECT` (or trusted `SUPPORTED`) | A HIGH-risk case with positive deterministic/trusted evidence would become `PASS` without a reviewer; only other HIGH-risk cases stay `INCONCLUSIVE`. | High: contradicts the owner rule that HIGH risk always needs review and B2; creates a silent unreviewed high-risk pass path; changes `case-outcome/1` semantics or needs a new outcome version and explicit tests. | Requires an owner amendment to B1/B2 and a pure-function change; not compatible with the present B5 constraint. |
| C. Report release-level `REVIEW` for unresolved HIGH-risk cases even with no reviewer | Policy outcome `REVIEW` and `human_review_required=true` instead of `INCONCLUSIVE`. | Medium-high: misleading because no reviewer subsystem exists to complete the review; `REVIEW` is still not deployable and produces a dead-end operator workflow; contradicts B2's `INCONCLUSIVE` branch when unavailable. | Requires changing the case outcome mapping or policy rule to emit `REVIEW` despite `reviewer_available=false`; no completion path before Phase 4. |
| D. Exclude unresolved HIGH-risk cases from pass computation like LOW/MEDIUM, gated only by an aggregate coverage minimum | A HIGH-risk unresolved case could be ignored if coverage is met, allowing a release. | Critical: silently allows a release while a high-risk case is unresolved; violates B2 and the reason HIGH risk exists; no coverage number should be allowed to buy that outcome. Reject. | Would require removing `case_outcome_inconclusive` for HIGH risk and changing B2. |
| E. Keep Option A and prohibit pinning 4.0.0 on datasets containing HIGH-risk cases until Phase 4 ships | Same semantics as A plus an explicit rollout guard in documentation/configuration and tests; early 4.0.0 releases use only LOW/MEDIUM cases (still subject to coverage minima) or wait for Phase 4. | Same low semantic safety cost as A; adds an explicit operational guard against a stream of `INCONCLUSIVE` decisions and gives a clear path to first ALLOWED releases. | Requires owner to accept that HIGH-risk support in production waits for Phase 4; no new code semantics except tests/docs. The owner must choose the rollout boundary. |

### 5.3 One recommendation

**Choose Option A and pair it with Option E's rollout guidance:** keep the fail-closed `INCONCLUSIVE` behavior for unresolved HIGH-risk cases until the Phase 4 review lifecycle exists, and do not pin 4.0.0 for datasets containing HIGH-risk cases until Phase 4 is available (or the owner explicitly accepts that those releases will be `INCONCLUSIVE`). A HIGH-risk trusted `FAIL` remains `BLOCKED`; a HIGH-risk pass-eligible case without a reviewer remains `INCONCLUSIVE`; never waive HIGH-risk review, never silently exclude HIGH-risk unresolved cases, and never emit a reviewable `REVIEW` state without a reviewer subsystem. The exact Phase 4 timing is an owner scheduling decision; no SLA or reviewer identity/expiry number is invented here.

---

## 6. First releases, gate default and the smallest ALLOWED dataset

### 6.1 Version and gate defaults

- **Current default (INSPECTED ONLY):** all policy environment variables are unset by default; unset/blank gives `PolicyRules()` with policy version `1.7.0` and decision semantics `2.0.0` (`docs/policy/rules.md:7-15`). The statistical gate is absent by default (`policy/engine.py:198`); setting `AI_EVAL_POLICY_STATISTICAL_GATE` selects 3.0.0 and requires `AI_EVAL_POLICY_VERSION` (`docs/policy/rules.md:14`).
- **Proposed 4.0.0 default (NOT VERIFIED; owner decision 4):** keep the default semantics at `2.0.0`; require 4.0.0 to be explicitly pinned in configuration, with all three per-risk coverage minima explicitly supplied and no defaults. No environment variable may silently switch an existing `2.0.0` or `3.0.0` policy to 4.0.0. If the owner wants a production default later, that is a separate explicit decision and must not change existing pinned hashes.

### 6.2 First releases

- **Inherited 3.0.0 behavior (INSPECTED ONLY):** a first release with no baseline under a gated policy has gate result `UNMEASURABLE` with reason `no_baseline`, which gives `INCONCLUSIVE` (`docs/reports/R10_phase2c_plan.md:472`, `:503`; `docs/reports/R10_phase2c_summary.md:183`; `docs/policy/rules.md:512`, `:522`). It must be decided under an explicit ungated policy (`docs/policy/rules.md:522`).
- **4.0.0 consequence (NOT VERIFIED):** if 4.0.0 inherits the statistical gate and requires it for production decisions (recommended owner decision 4), the first release of an agent under 4.0.0 is `INCONCLUSIVE` whenever no baseline exists, regardless of case outcomes. The owner must decide whether 4.0.0 may be configured without the statistical gate; the recommendation is **no new ungated 4.0.0 production path** in this slice. First releases continue to use an explicit ungated `2.0.0` policy as documented, or wait until a baseline exists.

### 6.3 Smallest ALLOWED dataset using report numbers only

**Report numbers (INSPECTED ONLY):** `docs/reports/R10_phase2c_summary.md:68-76` gives exact power `P(NON_INFERIOR)` at true `Δ = 0`, `δ = 0.05`, baseline `0.8`:

| discordance | n=60 | n=100 | n=200 | n=300 | n=400 |
|---|---:|---:|---:|---:|---:|
| 0.05 | 0.3869 | 0.5842 | 0.8853 | 0.9728 | 0.9944 |
| 0.12 | 0.2557 | 0.3966 | 0.6312 | 0.7882 | 0.8839 |
| 0.20 | 0.1998 | 0.2890 | 0.4684 | 0.6106 | 0.7192 |

The summary states the same result at `docs/reports/R10_phase2c_summary.md:179`: at `δ = 0.05`, an unchanged binary metric is shown non-inferior with probability `≥ 0.8` only from **about 200** paired cases (discordance `0.05`) to **more than 400** paired cases (discordance `0.2`); smaller datasets give `INCONCLUSIVE` by design.

Using **only those report numbers**:

- The smallest grid point in the report table that reaches power `≥ 0.8` is **200 paired cases** at discordance `0.05` (`0.8853`); at discordance `0.12` the table reaches only `0.7882` at n=300 and `0.8839` at n=400; at discordance `0.20` n=400 is `0.7192`, so the report says more than 400.
- The report does **not** evaluate n between 100 and 200; therefore `200` is the smallest table point shown above `0.8`, not a proven mathematical minimum. Do not invent a smaller number. The exact smallest dataset size between 100 and 200 is **NOT VERIFIED** and requires new computation or an owner decision if needed.
- These power figures are only the statistical gate's binary non-inferiority condition for one metric at `δ = 0.05`. They are **not** the full 4.0.0 ALLOWED dataset size: 4.0.0 additionally requires an all-classified dataset (B6), all required case outcomes resolved to a pass-eligible state (or excluded per B2), each risk level's coverage at or above the owner-configured minimum (no default; values are owner decisions), no HIGH-risk dead-end (section 5), all configured thresholds met, and all other inherited 3.0.0 conditions met.
- Gate floors are not adequacy targets: `min_effective_pairs` defaults to `15` and `min_pairs_continuous_noninferiority` defaults to `100` (`policy/statistical_gate.py:33-34`); the report states 15 is a floor for meaningful computation, not a promise of decisions (`docs/reports/R10_phase2c_plan.md:265`), and continuous metrics need at least 100 pairs before non-inferiority can be shown (`docs/reports/R10_phase2c_plan.md:516`).
- Because per-risk coverage minimums and the exact dataset case mix are owner decisions, the **smallest ALLOWED 4.0.0 dataset is NOT DETERMINABLE from the current reports**. The only report-grounded lower reference is the `about 200` paired-case power statement at `δ = 0.05`, discordance `0.05`; any smaller or larger claim would invent data.

---

## 7. Consumer, deployer, API and changelog changes

Everything in this section is a **NOT VERIFIED** change proposal. Current consumer behavior cited is **INSPECTED ONLY**.

### 7.1 Catalog constants and version selection

| Change | Proposed file and behavior |
|---|---|
| Add a 4.0.0 version constant and 4.0.0 catalog | `src/ai_eval_platform/policy/rule_catalog.py`: add `CASE_OUTCOME_DECISION_SEMANTICS_VERSION = "4.0.0"` (name owner-confirmable), include `4.0.0` in `SUPPORTED_DECISION_SEMANTICS_VERSIONS` and `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS`, and register `_CASE_OUTCOME_ENTRIES` in `_CATALOGS`. The 4.0.0 catalog inherits `_STATISTICAL_ENTRIES`, removes `candidate_case_failures`, and adds the new rules from section 2.2. Existing `1.0.0`/`2.0.0`/`3.0.0` entries stay byte-identical. |
| Version selection | `src/ai_eval_platform/policy/engine.py`: `decision_semantics_version_for` must return `4.0.0` only for a ruleset that explicitly carries the owner-confirmed 4.0.0 configuration, and must keep returning exactly `2.0.0` or `3.0.0` for all existing rulesets. The engine must check the 4.0.0 configuration, reject missing per-risk minima, run the new checkers, and include them in the catalog-coverage assertion (`policy/engine.py:1533-1535`). |
| Rule hash compatibility | Any new `PolicyRules` field is omitted from `model_dump(mode="json")` when absent (existing pattern `policy/engine.py:262-265`), and tests must pin the existing 2.0.0 and gated 3.0.0 hashes unchanged (`tests/policy/test_rule_catalog.py:101-107`; `tests/policy/test_decision_semantics_2_golden.py`). |

### 7.2 Deployer

- `src/ai_eval_platform/deployment/deployer.py:70-96` already validates the semantics version against `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` and checks the recorded rule outcome and category against `outcome_for`/`category_for`. Once `4.0.0` is in that set and its catalog exists, the deployer accepts a catalog-consistent 4.0.0 decision and refuses `1.0.0`, unknown versions and mismatched rule/outcome/category exactly as today.
- Consumer acceptance set becomes **`{2.0.0, 3.0.0, 4.0.0}`** after explicit owner approval (owner decision 8). `1.0.0` remains non-deployable.
- Tests to add/keep: `tests/deployment/test_deployment_semantics.py`, `tests/deployment/test_deployment_semantics_3.py` unchanged for 2.0.0/3.0.0; new `tests/deployment/test_deployment_semantics_4.py` covers 4.0.0 accepted with each new rule outcome/category, 1.0.0/unknown refused, mismatched outcome/category refused, and a 4.0.0 ALLOWED decision deployable only after the owner decision.

### 7.3 Release API route

- `src/ai_eval_platform/api/release_routes.py:492-518` currently allows 2.0.0 without catalog checking, checks 3.0.0 against its catalog, and marks everything else `failed`. The proposed change keeps the 2.0.0 branch unchanged (D4) and extends the catalog-check branch to accept both `3.0.0` and `4.0.0`: for either version, an `allowed` decision must match the version's catalog rule/outcome; a mismatch reports `failed`. `1.0.0` and unknown versions remain `failed`, and non-allowed outcomes (`blocked`, `review`, `inconclusive`) keep their current pass-through status.
- Acceptance set for the route is therefore **`{2.0.0, 3.0.0, 4.0.0}`**. The owner must confirm whether the route should also catalog-check 2.0.0 (not recommended in this change because it would change existing 2.0.0 route behavior; the deployer remains the enforcing check there, `docs/policy/rules.md:5`).
- Tests: keep `tests/api/test_release_route_semantics_3.py` unchanged for 2.0.0/3.0.0; add `tests/api/test_release_route_semantics_4.py` covering 4.0.0 catalog-consistent `allowed`, 4.0.0 mismatch/unknown rule/`rule_id=None` → `failed`, `1.0.0`/unknown versions → `failed`, and unchanged 2.0.0/3.0.0 statuses.

### 7.4 Other consumers

- `src/ai_eval_platform/api/evaluations.py:270-281`, `src/ai_eval_platform/api/models.py:196`, and `src/ai_eval_platform/ingestion/outbox.py:208-238` pass `decision_semantics_version` through serialized decision/outbox payloads; they do not currently maintain an acceptance set (INSPECTED ONLY). Proposed change: pass `4.0.0` through unchanged and add serialization tests asserting the version string and no catalog-specific branching. No acceptance decision is invented there.
- `src/ai_eval_platform/release/domain.py:148-163` and `src/ai_eval_platform/storage/models.py:588` keep their legacy `1.0.0` defaults; no storage migration is needed for the version string because it is already a `VARCHAR(32)` with server default `1.0.0`. Do not change defaults.

### 7.5 Documentation and changelog

| Document | Required change |
|---|---|
| `docs/policy/rules.md` | Add `4.0.0` to the intro/deployer/route text (`docs/policy/rules.md:1-5`); document the 4.0.0 environment/config selector and mandatory per-risk coverage minima with no defaults (`:7-31`); add one entry per new rule id with introduced version, purpose, outcome in 4.0.0, inputs, reason codes, category/priority and tests; update `candidate_case_failures` and `all_requirements_satisfied` entries to say `candidate_case_failures` is retired in 4.0.0 and `all_requirements_satisfied` includes the 4.0.0 case conditions; document the first-release behavior and no-reviewer dead-end. |
| `docs/policy/semantics_changelog.md` | Add a `3.0.0 -> 4.0.0` section with the rule table (retired `candidate_case_failures`, added `case_outcome_failed`, `case_review_required`, `case_outcome_inconclusive`, `case_risk_coverage_insufficient`, `mixed_classification_dataset`), the B1/B2/B6 reasons, registry-proof and gate-composition notes, the explicit statement that 2.0.0 and 3.0.0 decisions/catalogs/hashes are unchanged, and the consumer acceptance change. Mark all entries as pending implementation until tests pass. |
| `docs/cases/case_outcomes.md` | Replace the "Not in scope here" list (`:57-63`) when the 4.0.0 slice is implemented: document that 4.0.0 reads case outcomes, B1/B2/B6 semantics, the `case_outcomes` table of `0021`, and the registry proof fields; state that the pure function remains `case-outcome/1` unless the owner changes its contract. |
| `docs/evaluation/judge_validation_registry.md` | Add a short "4.0.0 consumer" section pointing to the adapter, stored proof fields and tenant/validity rules; do not change the pure rules documented there. |

---

## 8. Test-first slices, dependencies, risks and owner decisions

All slices, tests, files and commands in this section are **NOT VERIFIED** proposals. No test was written or run for this plan. Tests must be written first and observed failing for the right reason (missing 4.0.0 version/rule/adapter or current behavior), then made to pass without weakening, deleting or skipping any existing test (`CLAUDE.md` invariants).

### 8.1 Test-first slices

| Slice | Scope and failing-first tests | Files (proposed) | Dependencies | Focused verification (later, not run) |
|---|---|---|---|---|
| **1. 4.0.0 catalog and pure engine** | Write `tests/policy/test_decision_semantics_4_catalog.py` and `tests/policy/test_decision_semantics_4_engine.py` first: 4.0.0 catalog exists; 2.0.0/3.0.0 catalogs/hashes/golden outputs unchanged; `candidate_case_failures` absent only in 4.0.0; B1 HIGH-risk `FAIL` → BLOCKED while LOW/MEDIUM `FAIL` does not match a case rule; B2 HIGH-risk unresolved → INCONCLUSIVE/REVIEW, LOW/MEDIUM unresolved excluded and counted in coverage; B6 mixed dataset → BLOCKED; missing per-risk minima refused (no default); unique priorities and catalog coverage; precedence `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED`; `all_requirements_satisfied` only when no other finding matched; `judge_validated` false/true paths flow through pure outcome tests. | `src/ai_eval_platform/policy/rule_catalog.py`; `src/ai_eval_platform/policy/engine.py`; new tests above; extend `tests/policy/test_rule_catalog.py` only where new assertions do not weaken existing ones; keep `tests/policy/test_decision_semantics_2_golden.py`, `test_statistical_gate_engine.py`, `test_statistical_gate_rules.py`, `test_slice1_consumers.py` unchanged. | No database or registry dependency. Owner decisions 1–5 and 7 gate rule/config behavior. | `python -m pytest -q --tb=short -rs tests/policy`; `python -m tools.packaging.import_check` |
| **2. Release evidence adapter for case outcomes and coverage** | Write `tests/release/test_decision_semantics_4_release.py` and `tests/cases/test_case_outcome_snapshot.py` first: 4.0.0 subject reads verified latest `case_outcomes` snapshots and classification, never computes outcomes from run pass-rate counters; malformed/mixed dataset refused (B6); tampered outcome snapshot or dataset content hash refused; LOW/MEDIUM `FAIL` recorded/counted/reported without new policy rule; HIGH-risk `FAIL` gives `case_outcome_failed` BLOCKED; per-risk coverage below explicit minimum gives INCONCLUSIVE; missing minima refused; case evidence digest is in snapshot context/content hash and decision details; re-verification rejects altered evidence; 2.0.0/3.0.0 decision output unchanged when no 4.0.0 config is present. | `src/ai_eval_platform/release/service.py`; new pure snapshot/verification module under `src/ai_eval_platform/cases/` (owner-approved name, for example `cases/snapshots.py` or the wiring plan's builder); new tests above; extend `tests/release/conftest.py` fixtures if needed; keep `tests/release/test_statistical_gate_release.py`, `test_reliability_evidence.py`, `test_pinned_policy_rules.py`, `test_release_slice.py` passing. | **Blocking:** migration `0021` with `case_outcomes` table and repository snapshots must exist first (B5). Depends on slice 1 and on the case-outcome persistence/snapshot builder from the wiring plan. PostgreSQL verification needs `DATABASE_URL`; expectations regeneration in `src/ai_eval_platform/migrations/expectations.json` must come from a real PostgreSQL run, never approximated. | `python -m pytest -q --tb=short -rs tests/cases tests/release tests/migrations`; `python -m pytest -q --tb=short -rs`; `ai-eval-platform-migrate --check` requires `DATABASE_URL` and is BLOCKED without it |
| **3. Registry-derived `judge_validated` and stored proof** | Write `tests/validation/test_judge_validation_adapter.py`, `tests/release/test_decision_semantics_4_registry_proof.py`, `tests/storage/test_judge_validation_registry_repository.py` and `tests/integration/test_judge_validation_registry_postgres.py` first: only an exact current-tip `VALIDATED` record within its validity window makes `judge_validated` true; wrong tenant/risk/metric/manifest, expired, revoked, rejected, inconclusive, superseded, tampered hash or missing record gives false with the derivation reason code; `judge_validated=true` without `record_id`/`record_content_hash` is refused; case snapshot and decision evidence/details copy both proof fields and re-verification preserves the exact past record after a later correction/revocation/expiry; unvalidated consulted judge still yields `INCONCLUSIVE`/`judge_not_validated`; 3.0.0 gate still marks `llm_judge` `judge_not_validated`; no 2.0.0/3.0.0 decision changes. | New adapter module (owner-approved path, for example `src/ai_eval_platform/validation/registry_resolver.py` or `cases/registry_proof.py`); `src/ai_eval_platform/release/service.py`; optional repository read helpers in `src/ai_eval_platform/storage/repositories.py` only after registry models exist; new tests above; keep `tests/validation` pure tests, `tests/cases`, `tests/release` green. | **Blocking:** migration `0021` must exist, and registry migration `0022` or later (with five immutable tables, repositories and `expectations.json` entry) must exist after `0021`. Depends on slice 1 and slice 2. PostgreSQL tests and `ai-eval-platform-migrate --check` require `DATABASE_URL`; pre-existing runner `0014` defect (`docs/reports/R10_phase2c_summary.md:173-180`) may block runner verification and must be reported as BLOCKED/NOT VERIFIED, not faked. | `python -m pytest -q --tb=short -rs tests/validation tests/cases tests/storage tests/release`; PostgreSQL integration test only with `DATABASE_URL`, otherwise BLOCKED; `python -m pytest -q --tb=short -rs`; `python -m tools.packaging.import_check` |
| **4. Consumers, docs and end-to-end boundary** | Write `tests/deployment/test_deployment_semantics_4.py`, `tests/api/test_release_route_semantics_4.py`, and updated `tests/policy/test_slice1_consumers.py` assertions (without weakening 1.0.0/2.0.0/3.0.0 expectations): deployer and route accept `{2.0.0, 3.0.0, 4.0.0}`; 4.0.0 catalog-consistent `allowed` deployable/reported allowed; 4.0.0 mismatch/unknown version refused/failed; 2.0.0/3.0.0 behavior unchanged; docs `rules.md`, `semantics_changelog.md`, `case_outcomes.md` updated. | `src/ai_eval_platform/deployment/deployer.py` (only if the version set/catalog check needs adaptation); `src/ai_eval_platform/api/release_routes.py`; `src/ai_eval_platform/api/evaluations.py`/`api/models.py`/`ingestion/outbox.py` only if serialization tests require it; `docs/policy/rules.md`; `docs/policy/semantics_changelog.md`; `docs/cases/case_outcomes.md`; docs/evaluation/judge_validation_registry.md; new tests above. | Depends on slice 1 for catalog; full 4.0.0 end-to-end consumer test needs slices 2–3 persisted decisions. Owner decision 8 gates adding 4.0.0 to the acceptance sets. | `python -m pytest -q --tb=short -rs tests/deployment tests/api tests/policy`; `python -m pytest -q --tb=short -rs`; `python -m tools.packaging.import_check` |

### 8.2 Migration and test dependencies

1. **Migration order is blocking:** the live chain ends at `0020`. Migration `0021` is reserved for `case_outcomes` only (B5). Registry tables use `0022` or later, and no registry migration may be authored ahead of `0021` (`docs/reports/R10_phase3_plan.md:26`, `:94`, `:141`, `:150`). An owner decision is required before authoring `0021` (wiring plan owner decision 6) and before authoring the registry migration.
2. **Expectations and PostgreSQL tests:** `src/ai_eval_platform/migrations/expectations.json` must be regenerated only from a real PostgreSQL run with `DATABASE_URL`. Without it, migration application, `ai-eval-platform-migrate --check`, repository trigger tests and PG behavior are **BLOCKED**, not passed. SQLite model/repository tests can check shape but not PostgreSQL triggers or migration semantics.
3. **Stateful and Kafka tests:** stateful integration tests require `DATABASE_URL`; Kafka tests require `KAFKA_*`; the full suite skips them when unset (`CLAUDE.md` commands). A green default run does not validate PostgreSQL/Kafka.
4. **Existing pre-existing limitations** recorded at `docs/reports/R10_phase2c_summary.md:173-180` (runner `0014` `%` defect; stale top-level migrations fixture; environment cannot set `review_on_candidate_case_failure`/`ungated_metrics`) remain and must be reported honestly during verification.
5. **Test-first rule:** each slice's new tests are authored and observed failing before the implementation change; no existing test is weakened, deleted or skipped. The exhaustive case-outcome test is expensive (`docs/cases/case_outcomes.md:73`), so focused slices should run the specific new test files during development and the full suite at the end.

### 8.3 Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Changing 2.0.0/3.0.0 decisions or hashes | Existing pinned decisions and golden outputs break; violates the boundary | New `PolicyRules` fields omitted when absent; keep catalogs/checkers/version selection unchanged for old configs; run golden/hash tests; only 4.0.0 reads case outcomes/registry. |
| Double-counting a LOW/MEDIUM `FAIL` or an unvalidated judge | Release blocked/reviewed through unintended `candidate_case_failures` or duplicate case rule | Retire `candidate_case_failures` only in 4.0.0; implement the section 3.3 matrix; tests assert LOW/MEDIUM `FAIL` has no case rule and unvalidated judge flows only through case outcome/gate as defined. |
| Accidentally changing the 3.0.0 `judge_not_validated` gate path | 3.0.0 decisions with `llm_judge` metrics change | Boundary tests assert `release/statistical_gate.py:257-258` behavior unchanged and no registry import on 3.0.0 path; owner decision 7 confirms gate stays unchanged. |
| Per-risk coverage minimum has an implicit default or ambiguous denominator | B2 violation; silent allow or arbitrary INCONCLUSIVE | Require all three explicit values; refuse 4.0.0 config when absent; document numerator/denominator and test boundary values; exact numbers owner decision 3. |
| Mixed or malformed classifications | B6 violation or silent downgrade of a case | Parse strictly (`classification.py:91-134`); refuse mixed datasets with `mixed_classification_dataset` BLOCKED; malformed metadata is dataset integrity error; test both. |
| Bool-only `judge_validated` loses proof | Past decision cannot be reproduced after registry correction/revocation/expiry | Store `record_id` + `record_content_hash` + reason code + identity + timestamp in case snapshot and decision evidence/details; tamper tests; never true without proof. |
| Tenant leakage or cross-risk validation | A record from another tenant/risk validates a judge | Explicit tenant scope/unowned flag; request includes risk level; repository resolver returns no cross-tenant row; tests cover cross-tenant and cross-risk. |
| Migration order / PG runner limitations | Registry or case-outcome tables cannot be applied or verified | Wait for `0021`, then `0022+`; regenerate expectations only on PostgreSQL; report `BLOCKED` without `DATABASE_URL`; do not renumber or insert ahead. |
| Evidence tampering or stale decision reuse | Decision uses altered case outcomes or old registry state | Verify content hashes/dataset hash on read; include case-outcome digest in snapshot context; re-verify on decision entry; keep unique `(evidence_bundle_id, policy_version_id)` and refuse stale reuse; new decisions only after review/registry changes. |
| No-reviewer dead-end and first-release INCONCLUSIVE surprise | Operators cannot ALLOW HIGH-risk datasets or first releases under 4.0.0 | Document behavior in `rules.md`/`case_outcomes.md`; tests pin INCONCLUSIVE; rollout guidance avoids 4.0.0 for HIGH-risk datasets until Phase 4; owner decisions 4 and 5. |
| Secrets or unbounded raw payloads in proofs/evidence | Sensitive provider/response content persisted | Store identifiers, hashes, reason codes and bounded summaries only; no credentials/keys/raw provider headers; follow existing registry/evidence payload rules. |

### 8.4 Numbered owner decisions and recommendations

1. **4.0.0 rule ids, outcomes, categories and priorities; retirement of `candidate_case_failures` in 4.0.0 only.** Recommendation: confirm `case_outcome_failed` (BLOCKED, HIGH-risk trusted FAIL), `case_review_required` (REVIEW, HIGH-risk `REVIEW_REQUIRED`), `case_outcome_inconclusive` (INCONCLUSIVE, HIGH-risk unresolved), `case_risk_coverage_insufficient` (INCONCLUSIVE), `mixed_classification_dataset` (BLOCKED); retire `candidate_case_failures` only in 4.0.0; assign unique priority integers in a documented order (owner/proposed values). No numeric or naming change to 2.0.0/3.0.0.
2. **Mixed dataset handling and unclassified datasets under 4.0.0.** B6 fixes refusal of mixed classified/unclassified datasets. Recommendation: represent it as a recorded BLOCKED rule `mixed_classification_dataset` rather than an unrecorded exception, and require 4.0.0 datasets to be all-classified; all-unclassified datasets remain on their current 2.0.0/3.0.0 semantics (and are not silently upgraded). Owner confirms rule form and all-unclassified behavior.
3. **Per-risk coverage minimum configuration (B2).** No default is allowed. Recommendation: require explicit entries for HIGH, MEDIUM and LOW in every 4.0.0 ruleset; define coverage over the declared classified cases with unresolved LOW/MEDIUM excluded from pass computation and counted against the minimum; reject a 4.0.0 ruleset at configuration/evaluation when any minimum is missing or invalid; leave all numeric minima and the exact fraction/count unit to the owner (do not invent numbers).
4. **4.0.0 selection, gate default and first releases.** Recommendation: keep the default ruleset at `2.0.0` with no gate; require 4.0.0 to be explicitly pinned with its case-outcome configuration and the inherited statistical gate; therefore a first release (no baseline) under 4.0.0 is `INCONCLUSIVE` by inherited 3.0.0 `no_baseline`, and first releases continue on an explicit ungated `2.0.0` policy. Confirm the environment-variable names and whether 4.0.0 without a statistical gate is permitted (recommended no).
5. **No-reviewer HIGH-risk dead-end.** Recommendation: Option A plus Option E from section 5: keep unresolved HIGH-risk cases fail-closed `INCONCLUSIVE` until Phase 4; do not waive HIGH-risk review, do not emit unfinishable `REVIEW`, and do not exclude HIGH-risk from pass computation; rollout guidance is not to pin 4.0.0 on datasets containing HIGH-risk cases until the Phase 4 review lifecycle exists, unless the owner explicitly accepts `INCONCLUSIVE` decisions.
6. **Registry-derived `judge_validated` proof and resolution.** Recommendation: `judge_validated = true` only from `validation/derivation.py` returning an exact current-tip `VALIDATED` record with `record_id` and `record_content_hash`; resolve per tenant and exact `(manifest_hash, metric_name, risk_level)`; store both proof fields plus the derivation reason code and evaluation timestamp in the case-outcome snapshot and decision evidence/details; keep production `judge_validated = false` until migration `0021` and registry tables `0022+` exist.
7. **Gate composition and unvalidated judge handling.** Recommendation: inherit the 3.0.0 gate unchanged; LOW/MEDIUM `FAIL` has no separate 4.0.0 rule and acts only through gate/thresholds; unresolved LOW/MEDIUM cases count only through per-risk coverage while HIGH-risk unresolved has the per-case rule; keep the 3.0.0 `judge_not_validated` behavior for `llm_judge` metrics even when a registry record exists (any gate change is a separate owner decision).
8. **Consumer acceptance set `{2.0.0, 3.0.0, 4.0.0}`.** Recommendation: after the owner approves 4.0.0, extend `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` and update deployer and release-route acceptance to `{2.0.0, 3.0.0, 4.0.0}`; catalog-check 3.0.0 and 4.0.0 per version, preserve 2.0.0 route behavior as-is, and keep `1.0.0`/unknown refused. Require explicit tests for all three accepted versions.
9. **Re-decision after registry change or review completion.** Recommendation: never mutate a stored decision or its evidence; keep decision idempotency by `(evidence_bundle_id, policy_version_id)` and require an explicit new execution/bundle/decision to consume a new registry record or completed review; old decisions retain their exact proof (compare `docs/reports/R10_phase2b_plan.md:702-705`; no new background worker).
10. **Policy reason-code vocabulary and documentation wording.** Recommendation: approve the closed machine reason-code strings proposed in section 2.2 for the new 4.0.0 findings (`high_risk_case_failed`, `case_review_required`, `unresolved_high_risk_case`, `risk_coverage_below_minimum`, `mixed_classified_unclassified_dataset` or equivalent names), keep case reason codes (`cases/outcomes.py:96-124`) in finding metrics/details, and record the final names in `docs/policy/rules.md` and `docs/policy/semantics_changelog.md` before implementation.
11. **Migration sequencing and expectations.** Recommendation: authorize `0021_case_outcomes.sql` only as a separate owner-approved step containing `case_outcomes` only (B5); after `0021` is in the chain, authorize the registry migration at `0022` or later; regenerate `migrations/expectations.json` only from a real PostgreSQL run with `DATABASE_URL`; do not author ahead, renumber or fake PostgreSQL verification.
12. **Scope of the 4.0.0 rollout (gate/coverage/threshold configuration).** Recommendation: document required production configuration for every 4.0.0 policy: explicit version, statistical gate configuration, all per-risk coverage minima, thresholds/ungated metrics decisions, and acceptance of the first-release/no-reviewer behavior; no production 4.0.0 policy may rely on hidden defaults. Exact values remain owner decisions and must not be inferred from this plan.

### 8.5 Verification of this plan

| Item | Label | Evidence / note |
|---|---|---|
| Current-state file:line claims in section 1 and throughout this document | INSPECTED ONLY | Read-only inspection of the live workspace on 2026-12-23 (`read`, `grep`, directory listings). No test, migration, import check, install, model call or Git command was executed. |
| Proposed 4.0.0 catalog/engine behavior, rule ids/outcomes/reason codes, config fields, coverage definition and priorities | NOT VERIFIED | Design proposal only; owner decisions 1–12 must be confirmed before implementation. No code changed. |
| Proposed storage proof fields, case-outcome/decision evidence integration, registry resolution, API/consumer changes | NOT VERIFIED | Design proposal only; depends on migration `0021`, registry tables `0022+` and future implementation slices. |
| Test-first slices, test files, verification commands and results | NOT VERIFIED / NOT TESTED | No tests were written or run for this plan. Commands are proposed for later slices; stateful PostgreSQL/Kafka suites require `DATABASE_URL`/`KAFKA_*`, and migration checks require `DATABASE_URL`. |
| Smallest ALLOWED dataset | NOT VERIFIED beyond cited report numbers | Report power figures (`docs/reports/R10_phase2c_summary.md:68-76`, `:179`) give about 200 paired cases at discordance 0.05 / δ=0.05 and more than 400 at discordance 0.2; exact 4.0.0 minimum is not determinable without owner coverage minima and classification mix. No number was invented. |
| This document as a whole | INSPECTED ONLY (current state) / NOT VERIFIED (plan) | Only `docs/reports/R10_semantics_4_plan.md` was created. No other file was modified by this work. |

---

End of plan. The five most important owner decisions are numbers 1, 2, 3, 4 and 5 in section 8.4; the remaining decisions record proof, gate, consumer, re-decision, naming, migration and rollout details.


## 9. Owner review (2026-12-23)

Section 9 wins over sections 1 to 8 where they conflict.

- **R1. Case outcome writer.** Case outcomes are derived at evidence-snapshot time in the release service by `derive_case_outcome` from persisted results, classification and registry resolution at an injected `now`. They are written to `case_outcomes` (migration `0021`) in the same transaction, bound to the evidence bundle. Never at run time.
- **R2. One classification rule.** One rule, `dataset_not_fully_classified` (`BLOCKED`, `dataset_integrity`), replaces `mixed_classification_dataset`. Under 4.0.0 it also refuses an all-unclassified dataset.
- **R3. Coverage per risk.** Coverage per risk = resolved / declared classified cases of that risk, where resolved = `PASS` or `FAIL`. A risk with 0 declared cases is not applicable and is recorded as such. Configuration: three required fractions in `[0, 1]` for `HIGH`, `MEDIUM` and `LOW`, with no defaults. A missing or invalid value refuses the ruleset.
- **R4. No gated judge metrics.** A 4.0.0 ruleset whose statistical gate gates a metric produced by an `llm_judge` engine is refused at configuration time. The inherited gate marks such a metric `judge_not_validated`, so it can never be measured.
- **R5. Documented: missing measurements.** With `max_unpaired_fraction` `0.0` (the default), any missing measurement makes a gated metric `UNMEASURABLE`. Coverage minima below `1.0` therefore only matter for ungated metrics.
- **R6. Documented: unvalidated judge** (`src/ai_eval_platform/cases/outcomes.py:280-291`, row 5 `untrusted_measurement`, reached before row 8 `all_passed`). A consulted judge that is not validated makes the case `INCONCLUSIVE`, even when verification is `VERIFIED_CORRECT`. While no judge record is `VALIDATED`, a 4.0.0 `ALLOWED` needs LOW/MEDIUM cases with deterministic verification and no judge.
- **R7. Deployable-set tests.** Changing tests that assert the deployable set `{2.0.0, 3.0.0}` to `{2.0.0, 3.0.0, 4.0.0}` is an intended expectation change. List each one in the report with its reason, and keep every negative test.
- **R8. Owner decisions (section 8.4):**
  - 1: yes, with R2.
  - 2: = R2.
  - 3: = R3; the numeric minima are decided at demo time.
  - 4: yes.
  - 5: Option A, with Option E as documentation only.
  - 6: yes.
  - 7: yes, plus R4.
  - 8 to 12: yes, as written.
