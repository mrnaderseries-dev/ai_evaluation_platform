# R10 Phase 3 — evaluator validation registry plan

Date: 2026-12-23. Status: **plan only**. This document is **INSPECTED ONLY**: no source, test, configuration, migration or other document was created or changed by this work, no test or migration was run, no package was installed, no Git command was run, and no secret file was opened. The only file this agent created or changed is `docs/reports/R10_phase3_plan.md`.

Inspection basis: the live workspace `/mnt/c/Users/user/ai-evaluation-platform` was read directly on 2026-12-23. Line citations were confirmed again against that live tree immediately before writing. Another agent is editing this workspace concurrently, so every claim is limited to what was inspected at this time. `src/ai_eval_platform/evaluation/engines/claim_support_judge.py` now exists in the live tree and is accepted per §13; its live file:line evidence is in §1.3 **(Amended (13.E9))**.

---

## 0. Requirements copied verbatim

### Purpose

`cases/outcomes.py` takes `judge_validated` as an input, and today nothing can answer it. The registry must answer: may this exact judge be trusted for this kind of case, and on what evidence?

### Given requirements (copied verbatim; challenge them only with evidence)

1. Validation belongs to an exact evaluator identity: manifest hash × metric × stratum. First stratum is risk level. Any change to model, prompt, schema or setting gives a new identity that starts unvalidated.
2. Ground truth is human labels, never another model and never generator intended answers. Record annotator count, agreement, and how disagreements were resolved.
3. Two error rates, each with count, denominator, Wilson interval: false accept (judge accepts answer humans found bad) and false reject (judge rejects answer humans found good). Define unit (answer or claim) and justify it. Claims of one answer are not independent.
4. Limits approved by owner: false accept ≤5% HIGH, 10% MEDIUM, 15% LOW; false reject ≤15%. Compare interval UPPER end with limit, never point estimate. Calculate smallest number of bad answers per level that can pass with zero errors and show formula.
5. Judge errors, unreadable replies, abstentions and AMBIGUOUS verdicts are never dropped silently. Define how each counts.
6. Fail closed: missing, expired, revoked or mismatched record means not validated. Model alias that provider can change silently is a risk; propose handling.
7. Data used to tune prompt can never validate it. Datasets identified by content hash.
8. Validation record is immutable. Corrections and revocations are new records. Past release decisions keep the record they used.
9. A small pilot can reject a poor judge but can never validate one.
10. No existing decision under 2.0.0 or 3.0.0 changes. Only 4.0.0 will read the registry. Migration 0021 is reserved for `case_outcomes`; registry uses 0022 or later.
11. Tenant isolation follows existing schema pattern.

---

## 1. Current state confirmed in the live code

All citations in this section and throughout this plan are **INSPECTED ONLY** in the live tree on 2026-12-23 unless explicitly labelled otherwise.

### 1.1 `judge_validated` is an isolated input with no producer

| Claim | Live evidence |
|---|---|
| The pure case-outcome function takes `judge_validated: bool` as an input. | `src/ai_eval_platform/cases/outcomes.py:156` (docstring), `:165` (`judge_validated: bool`), `:177` (strict bool check), `:231` (`derive_case_outcome`), `:238` (`judge_trusted = evidence.judge_validated and evidence.context_evidence is ContextEvidence.PRESENT`). |
| An unvalidated judge produces untrusted measurement, never a trusted failure or a silent pass. | `src/ai_eval_platform/cases/outcomes.py:243-245` (trusted failures require `judge_trusted`), `:280-291` (untrusted reasons; `JUDGE_NOT_VALIDATED` at `:287`, enum at `:117`). |
| Nothing in the production decision path answers `judge_validated`. | `docs/cases/case_outcomes.md:3` (pure function, no persistence and no caller), `:13` (`judge_validated` is only a bool input), `:65` ("Nothing in this module is called by the release service, the policy engine or the evaluators."). Live inspection found no validation-registry module, table, migration or repository. |
| Static case classification exists and is content-covered. | `src/ai_eval_platform/cases/classification.py:17` (`case_classification` metadata key), `:20-29` (`Risk`, `ReviewRequirement`), `:40-58` (`CaseClassification`, effective review, verification possible); `src/ai_eval_platform/datasets/lifecycle.py:143` (classification validated during finalization), `:82-96` (content hash), `:217-247` (finalized verification). |

### 1.2 Evaluator identity today is the manifest hash

| Claim | Live evidence |
|---|---|
| An evaluator manifest commits metric, implementation version, engine kind, model id, provider host, prompt template hash, decoding settings, preprocessing and output schema. | `src/ai_eval_platform/evaluation/manifest.py:37` (`EvaluatorManifest`), `:46-47` (`model_id`, `provider_host`), `:48-57` (prompt, decoding, preprocessing, output schema), `:65-66` (`manifest_hash = content_hash(canonical_payload())`). |
| Canonical hashing is SHA-256 over sorted-key JSON. | `src/ai_eval_platform/evaluation/manifest.py:83-84` (`content_hash`). |
| A declared manifest is checked against the evaluator's metric, and an evaluator set is content-hashed. | `src/ai_eval_platform/evaluation/manifest.py:133-151` (`manifest_for` refuses mismatch), `:154-162` (`evaluator_set`, `evaluator_set_hash`). |
| A run records the evaluator-set hash and reuse requires exact equality. | `src/ai_eval_platform/evaluation/plan_executor.py:590` (run records `evaluator_set_hash`), `:846-847` (reuse refuses a different set hash). |
| Manifests and result bindings are persisted. | `src/ai_eval_platform/storage/models.py:656` (`EvaluationRun.evaluator_set_hash`), `:716` (`EvaluationResult.evaluator_manifest_hash` FK), `:724-731` (`EvaluatorManifestRecord`); `src/ai_eval_platform/migrations/0018_evaluator_identity.sql:1-21`. |
| Manifests are content-addressed, verified and effectively insert-only. | `src/ai_eval_platform/storage/repositories.py:4444-4508` (`EvaluatorManifestRepository` checks payload hash on `ensure`, returns identical row, refuses a conflicting payload; no update or delete method). |

Identity gap: the manifest stores `model_id` and `provider_host` as declared strings (`evaluation/manifest.py:46-47`), filled by `model_identity` from attributes without a provider revision or digest (`evaluation/manifest.py:113-119`). The manifest hash protects changes to declared fields, but it cannot detect a provider silently repointing a mutable model alias.

### 1.3 Groundedness judge and judge-related status

| Claim | Live evidence |
|---|---|
| The existing groundedness judge is a scalar-score judge, not a per-claim verdict judge. | `src/ai_eval_platform/evaluation/engines/groundedness_judge.py:56-58` (`IMPLEMENTATION_VERSION = "groundedness/1"`, `TRUNCATION_POLICY_VERSION`, `OUTPUT_SCHEMA_VERSION = "unit_interval_score/1"`), `:131-134` (`JudgeVerdict` has score, raw reply, truncation), `:174-195` (`manifest` with `engine_kind="llm_judge"` at `:180`). |
| The groundedness evaluator records a successful scalar with `passed=None`. | `src/ai_eval_platform/evaluation/evaluators/groundedness.py:140-152` (score clamped at `:140`, `status=EvaluationStatus.SUCCESS` at `:144`, `passed=None` at `:147`). |
| Case counters only treat an explicit `passed is False` as a failed case. | `src/ai_eval_platform/evaluation/service.py:75-85` (`failed_cases` only for `passed is False` at `:78-79`; score-only results are `no_verdict_cases` at `:84-85`). |
| Truncation retention defaults to `"unknown"` and is not overridden by the judge. | `src/ai_eval_platform/evaluation/engines/groundedness_judge.py:107-127` (field default at `:115`, payload at `:126`), `:232-243` (verdict constructed without `evidence_retained`). |
| The per-claim support judge now exists and is engine-only. **(Amended (13.E9))** | `src/ai_eval_platform/evaluation/engines/claim_support_judge.py:1-5` (receives claims, not wired into evaluator/metric/plan executor/policy/release), `:26-29` (`IMPLEMENTATION_VERSION = "claim_support/2"`, `OUTPUT_SCHEMA_VERSION = "claim_support_verdicts/1"`, `TRUNCATION_POLICY_VERSION`, `METRIC_NAME = "claim_support"`), `:53-79` (prompt template and prompt hash), `:93-97` (`ClaimSupportVerdict` = `SUPPORTED`, `CONTRADICTED`, `NOT_SUPPORTED`, `AMBIGUOUS` — no abstention value), `:100-103` (`ContextState` = `PRESENT`, `ABSENT`, `TRUNCATED_UNKNOWN`), `:124-145` (`Claim`, `ClaimJudgment`, `ClaimSupportResult`), `:231-261` (`manifest` with `engine_kind="llm_judge"` at `:238`, `model_identity` at `:233`, prompt hash, decoding, preprocessing, output schema), `:266-307` (one model call per answer at `:305`, strict parser call at `:307`; empty context raises `UNAVAILABLE_CONTEXT` at `:286-290`), `:409-477` (strict parser: no text, malformed fence, duplicate JSON keys/constants, wrong keys, exact per-claim `verdict`/`quote` fields, verdict vocabulary, quote rules); `:109-121` (`ClaimSupportJudgeError` default `failure_kind=INVALID_OUTPUT`, capped raw reply). `docs/evaluation/claim_support_judge.md:5-7` states engine-only, not wired, accuracy NOT TESTED (tests use a fake model), and Phase 3 registry required. | Live code cited directly; accepted interface; no registry integration exists yet. |

### 1.4 Statistics and validation-adjacent persistence that already exist

| Claim | Live evidence |
|---|---|
| A two-sided Wilson interval helper already exists with default confidence 0.95 and clamping to `[0, 1]` and to the point estimate. | `src/ai_eval_platform/statistics/confidence.py:43-84` (`wilson_interval`, default `confidence_level: float = 0.95` at `:46`, z-score `norm.ppf(0.5 + confidence_level / 2.0)` at `:61`, `lower_bound`/`upper_bound` at `:77-83`). |
| Statistical-gate configuration and evidence exist for 3.0.0. | `src/ai_eval_platform/policy/statistical_gate.py:18` (`AI_EVAL_POLICY_STATISTICAL_GATE`), `:27-110` (`StatisticalGateRules`), `:151-168` (`StatisticalGateEvidence`); `src/ai_eval_platform/release/statistical_gate.py:181-340` (assembly), `:343-358` (persistence), `:361-409` (persisted-evidence verification); `src/ai_eval_platform/storage/models.py:734-748` (`StatisticalGateEvidenceRecord`); `src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql:1-30`. |
| The existing 3.0.0 statistical gate unconditionally marks any `llm_judge` result unvalidated. | `src/ai_eval_platform/release/statistical_gate.py:257-258` (`if "llm_judge" in engine_kinds: reasons.append("judge_not_validated")`). |
| The release service embeds statistical-gate evidence and its content hash into the bundle context and verifies it on reuse. | `src/ai_eval_platform/release/service.py:1974-2013` (assemble report; hash into context at `:2007-2012`), `:2049-2056` (persist report), `:2235-2244` (verify on reuse), `:2485-2488` (pass evidence to policy), `:2611-2612` (decision details). |
| Persisted statistical evidence is insert-only, content-hashed and tenant-owned. | `src/ai_eval_platform/storage/models.py:734-748`; `src/ai_eval_platform/storage/repositories.py:4511-4605` (`create`, `verified`, `_same`; conflicts refused); `src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql:1-30`. |

### 1.5 Decision semantics versions and the 4.0.0 boundary

| Claim | Live evidence |
|---|---|
| Supported decision semantics versions today are `1.0.0`, `2.0.0`, `3.0.0`; deployable versions are `{2.0.0, 3.0.0}`. | `src/ai_eval_platform/policy/rule_catalog.py:68-74`. |
| `4.0.0` does not exist and the policy engine selects only `2.0.0` or `3.0.0`. | `src/ai_eval_platform/policy/rule_catalog.py:68-74`; `src/ai_eval_platform/policy/engine.py:804-807` (`decision_semantics_version_for` returns only `DECISION_SEMANTICS_VERSION` or `STATISTICAL_DECISION_SEMANTICS_VERSION`), `:863` (version selected), `:871` (catalog selected), `:1582` (version stamped on evaluation). |
| Phase 2b reserves decision semantics 4.0.0 for case outcomes. | `docs/reports/R10_phase2b_plan.md:409-415` and `:694-700`; `:729-752` contains the owner amendments B1–B6, including B5 (migration 0021 holds `case_outcomes` only) and B6 (unclassified cases never enter, 4.0.0 rejects mixed datasets). |
| The design expects the registry to feed the policy engine and be required before evaluator outputs are used in decisions. | `docs/analysis_remediation_design.md:612` (registry node feeds policy engine), `:633` (policy may read persisted comparisons and registry, never evaluator internals), `:636` (validation required before use in decisions), `:672` (measurement trusted check), `:739` (UNMEASURABLE if not trusted), `:820` (gating metric whose manifest is not validated for the stratum is UNMEASURABLE). |

### 1.6 Dataset hashes, tenants, append-only patterns and migration order

| Claim | Live evidence |
|---|---|
| Case content, expected output and `metadata_json` enter the dataset content hash. | `src/ai_eval_platform/datasets/lifecycle.py:45-62` (`_case_payload` includes metadata at `:62`), `:82-96` (`compute_content_hash`), `:179-211` (finalization stores content hash), `:217-247` (`verify_finalized` recomputes and rejects a mismatch). |
| Finalized dataset cases are immutable. | `src/ai_eval_platform/storage/repositories.py:1714-1755` (`EvaluationCaseRepository._require_draft_parent` refuses changes to a finalized version's cases); `src/ai_eval_platform/datasets/lifecycle.py:179-247`. |
| Tenant ownership follows a nullable `tenant_id` FK, an index, explicit repository scoping and a parent trigger. | `src/ai_eval_platform/storage/models.py:46-59` (`TenantOwnedMixin`: nullable `tenant_id` FK to `tenants` with `ON DELETE RESTRICT`, index); `src/ai_eval_platform/storage/repositories.py:135-151` (`_tenant_scope`: null tenant means unowned, not everyone; null and tenant filters are explicit); `src/ai_eval_platform/migrations/0014_tenant_ownership.sql:112-151` (`enforce_tenant_parent`), `:166-169` (`dataset_versions` parent guard), `:172-176` (`evaluation_cases` parent guard); `src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql:24-30` (same pattern on a new table). |
| An append-only table pattern exists. | `src/ai_eval_platform/migrations/0013_identity_tenancy_foundation.sql:152-166` (`security_audit_events_append_only()` raises on UPDATE/DELETE; trigger `trg_security_audit_no_mutation`). |
| The packaged migration chain currently ends at `0020`; `0021` is absent in the live tree. | Live directory listing of `src/ai_eval_platform/migrations/` contains `0000_baseline_schema.sql` through `0020_statistical_gate_evidence.sql`; `src/ai_eval_platform/migrations/expectations.json:2224` has the `0020` expectation. Requirement 10 reserves `0021` for `case_outcomes`, so the registry migration is `0022` or later. |
| Storage has dataset versions, cases, runs, results, manifests and statistical evidence, but no validation-registry or human-annotation table. | `src/ai_eval_platform/storage/models.py:559` (`PolicyDecision`), `:613-644` (`DatasetVersion`, `EvaluationCase`), `:647-720` (`EvaluationRun`, `EvaluationResult`), `:724-748` (manifest and statistical evidence). No validation-registry table exists in `0000`–`0020`. |

---

## 2. Contradictions and gaps, most serious first

1. **`judge_validated` has no producer, but the registry cannot be wired into 2.0.0 or 3.0.0.**
   - `derive_case_outcome` trusts a judge only when its caller supplies `judge_validated=True` (`cases/outcomes.py:165`, `:238`), and no production module computes that value (`docs/cases/case_outcomes.md:3`, `:65`).
   - The existing 3.0.0 statistical gate unconditionally reports `judge_not_validated` for every `llm_judge` result (`release/statistical_gate.py:257-258`). Requirement 10 forbids changing decisions under 2.0.0 or 3.0.0, so Phase 3 must not change that path or switch it to registry lookup. Phase 3 builds immutable evidence and a pure derivation; only a later 4.0.0 implementation may consume it.

2. **No human-label evidence model exists, and a validation item is not a `dataset_versions` row. (Amended (13.E5), (13.E6), (13.E8), (13.D2))**
   - There is no table or schema for human annotators, raw per-claim labels, percentage agreement, Cohen's kappa, or adjudication. `EvaluationCase.expected_answer` exists (`storage/models.py:630-644`), and datasets are content-hashed (`datasets/lifecycle.py:82-96`), but an intended answer or a generator expectation is explicitly not ground truth under requirement 2.
   - A validation item must be question + source document + answer + claims, with per-claim human labels `supported`, `contradicted`, `not_mentioned`, `unclear`; an answer is `GOOD` only if all final claim labels are `supported`, `BAD` if any is `contradicted` or `not_mentioned`, otherwise `EXCLUDED_UNCLEAR`. Excluded answers must be counted and shown and are in neither denominator; `sample_answer_count = bad + good + excluded_unclear`. Claim labels, not only answer labels, must be stored. The earlier mandatory `dataset_version_id` foreign key is removed and replaced by `item_set_content_hash`, with an optional `dataset_version_id` for provenance only. The canonical item-set hash and the rule that each source document appears at most once per validation set must be defined and enforced at creation so answers are independent.
   - At least two independent human annotators blind to the judge and each other, every disagreement resolved by a recorded human resolution, and both percentage agreement and Cohen's kappa are required; no minimum agreement value is required for now. These are attestation-backed fields: a hash cannot prove who annotated or that blinding occurred.
   - There is also no field recording how bad answers arose: real agent output or planted errors. A record based only on planted errors cannot be `VALIDATED`; it can be `REJECTED` or `INCONCLUSIVE`, and the count/source must be stored and shown.

3. **Model aliases can silently change under the same manifest hash. (Amended (13.D4))**
   - `EvaluatorManifest` records only `model_id` and `provider_host` strings (`evaluation/manifest.py:46-47`), extracted by `model_identity` without a revision or digest (`:113-119`). The live claim-support manifest uses the same `model_identity` (`evaluation/engines/claim_support_judge.py:231-261`). The manifest hash catches prompt/schema/setting changes but not provider-side alias repointing or silent weight changes.
   - Fail-closed handling is decided: only an immutable model id, a pinned provider revision, or local weights identified by a digest may reach `VALIDATED`; `MUTABLE_ALIAS` never may. An open-weight model on a third-party host without a documented fixed revision counts as `MUTABLE_ALIAS`. A canary can detect drift after the fact but cannot prove validation-time production binding. Any manifest-schema extension needed to carry binding evidence is separate future work; the registry stores the approved binding kind and reference.

4. **Tuning, pilot and repeated-attempt separation is not detectable from today's data. (Amended (13.D6), (13.E6), (13.E7))**
   - Dataset content hashes and finalized immutability exist (`datasets/lifecycle.py:82-96`, `:179-247`; `storage/repositories.py:1714-1755`), but nothing records which data or item sets were used to write or tune a prompt, nor links a study to a pre-registered attempt or an item set's prior results. Requirement 7 and amendment E7 cannot be enforced by a single validation package alone.
   - A study must be registered before judge results exist with its identity, item set hash, limits and planned size, and every registered study must remain visible even if abandoned. Every manifest already tested on an item set must be stored, and the record must show the number of earlier attempts. Once results of an item set have been seen, that item set counts as tuning data for every later judge version; a later validation attempt on it cannot become `VALIDATED` (it may be `REJECTED` or `INCONCLUSIVE`). Exact content-hash intersection is detectable; paraphrased or derived tuning data is not. The owner accepts the recorded provenance attestation for now (D6), with that limitation documented; an intersection with validation item-set/data hashes or prior results exposure is refused for validation.

5. **No immutable validation lifecycle exists: no expiry, revocation, correction or supersession. (Amended (13.D3))**
   - Reusable patterns exist: append-only trigger (`migrations/0013_identity_tenancy_foundation.sql:152-166`) and insert-only content-hash repositories (`storage/repositories.py:4444-4608`). No registry table stores a record.
   - Requirements 6 and 8 need immutable records, an explicit validity deadline with no implicit permanent validation, revocation and correction as new records, and deterministic current-record resolution. A `VALIDATED` record is valid for at most 180 days (owner judgment, not a researched number); renewal requires a new validation record. Because `CaseEvidence` carries only a bool (`cases/outcomes.py:165`), a future 4.0.0 path must record the exact validation record id and content hash in decision evidence; a bool alone would not preserve which record a past decision used.

6. **Claims are not independent, so the answer must be the unit and labels must be per claim. (Amended (13.E5), (13.E6), (13.E9))**
   - The live per-claim judge returns several claim verdicts from one model call on one answer and one shared context (`evaluation/engines/claim_support_judge.py:266-307`, call at `:305`). Treating those claims as independent Wilson samples would overstate precision and create pseudoreplication; the design already notes nested claims as a clustering risk (`docs/analysis_remediation_design.md:46`, `:248`, `:287`).
   - The plan defines the answer as the single unit: claims are aggregated once per answer and stored as detail, never as independent interval observations. Human labels are given per claim, then deterministically rolled up to answer label `GOOD`/`BAD`/`EXCLUDED_UNCLEAR`. A validation set uses each source document at most once so answers do not share a source document.

7. **Judge outcome counting rules were incomplete and the earlier rejection rule was wrong. (Amended (13.E1), (13.E2), (13.E3), (13.E4), (13.E9))**
   - Existing groundedness defaults `evidence_retained` to `"unknown"` without overriding it (`groundedness_judge.py:107-127`, `:232-243`), and groundedness records a scalar success with `passed=None` (`evaluation/evaluators/groundedness.py:140-152`). The live claim-support judge has a strict JSON parser (`claim_support_judge.py:409-477`) that raises `ClaimSupportJudgeError` for invalid output (`:109-121`), and no abstention output (`ClaimSupportVerdict` at `:93-97`; parser verdict check at `:459-463`).
   - The earlier rejection rule was wrong and is removed: per rate, `PASS` requires `upper <= limit`, `BREACH` requires `lower > limit`, otherwise `UNDECIDED`. Any breach rejects; all rates must pass and all other checks must pass to validate; everything else is inconclusive (or pilot-inconclusive). The earlier single-outcome exclusion idea is replaced by E2/E3 explicit counting: false reject counts every good answer not accepted (REJECT, AMBIGUOUS, reserved ABSTAIN, UNREADABLE); false accept is computed twice (all bad answers, and bad answers excluding UNREADABLE and ABSTAIN), both must pass and both denominators meet minima; ERROR is not a judge result, an unresolved ERROR makes the study incomplete and blocks record creation, and missing calls are completed under the same manifest.

8. **The per-claim judge exists and is accepted, but it is engine-only and has no abstention output. (Amended (13.E9))**
   - `evaluation/engines/claim_support_judge.py` now exists: one call per answer returns a verdict for every given claim with vocabulary `SUPPORTED`, `CONTRADICTED`, `NOT_SUPPORTED`, `AMBIGUOUS`, context states `PRESENT`/`ABSENT`/`TRUNCATED_UNKNOWN`, a strict parser, and its own `EvaluatorManifest` (`claim_support_judge.py:26-29`, `:93-103`, `:231-261`, `:266-340`, `:409-477`). It is documented as engine-only and not wired (`:1-5`; `docs/evaluation/claim_support_judge.md:5-7`).
   - It has no abstention output. `ABSTAIN` is retained only as a reserved registry/package value for the statistics and future judges; the live `claim_support` writer/parser never emits it, and an invalid verdict string such as an abstention is `UNREADABLE` under the strict parser. Phase 3 does not modify the judge or wire it into any runtime path.

9. **Tenant handling for global manifests and content-addressed item sets requires explicit scoping. (Amended (13.E6))**
   - `evaluator_manifests` is global and has no `tenant_id` (`storage/models.py:724-731`; `migrations/0018_evaluator_identity.sql:1-10`), while operational tables follow the nullable tenant pattern (`storage/models.py:46-59`; `migrations/0014_tenant_ownership.sql`). Validation item sets, labels, studies, exposures and records are tenant-owned because human labels and evaluation data are tenant-owned.
   - Records and studies must scope by tenant (and explicitly unowned, never wildcard), guard tenant consistency for item sets, optional provenance dataset versions and label sets, and guard cross-tenant supersession. A tenant-scoped lookup that misses another tenant's record must yield record-missing/not-validated, not a global lookup.

10. **There is no pilot/study import path, and migration order is blocked until `0021` exists. (Amended (13.D5), (13.E7), (13.E10))**
    - No importer or study-registration path exists for item sets, human-label files, judge outputs, pre-registered studies or their results exposures. Phase 3 defines a strict package, pure builder, study registration, exposures and a separate operator-only console script as the record writer (D5); no API route, worker or background job is added.
    - The live chain is `0000`–`0020` and requirement 10 reserves `0021` for `case_outcomes`. Slices 1–3 are pure and can start now; the storage slice (Slice 4) waits for `0021` and uses `0022` or later only after `0021` is in the chain. This is a scheduling dependency, not a reason to relax the reserved order.

11. **The 4.0.0 consumer does not exist yet.**
    - Supported/deployable versions are only `1.0.0`, `2.0.0`, `3.0.0` (`policy/rule_catalog.py:68-74`), and selection returns only 2.0.0 or 3.0.0 (`policy/engine.py:804-807`). Implementing the registry must leave those paths untouched. Reading the registry, per-risk coverage minima and mixed-dataset refusal belong to the later 4.0.0 integration, requiring separate owner approval and tests.

---

## 3. Data model

Proposed migration: `0022_judge_validation_registry.sql`, or the next free migration number **at least 0022 after `0021` exists**. The migration must not be authored ahead of the reserved `0021` chain position (Amended (13.E10)). No existing table is altered. The new tables follow the existing patterns: SQLAlchemy models in `storage/models.py`, repositories in `storage/repositories.py`, migration SQL plus `expectations.json` checksum/objects in a later implementation slice. All values below are proposals; no schema has been created by this plan.

Five immutable/append-only tenant-owned tables are proposed: `judge_validation_item_sets`, `judge_validation_label_sets`, `judge_validation_studies`, `judge_validation_item_set_exposures`, and `judge_validation_records`. The item-set, study and exposure tables are added by amendments E5–E8; label and record tables are amended accordingly.

### 3.1 `judge_validation_item_sets` (what is labelled — new; Amended (13.E5), (13.E6), (13.E8))

One row is one immutable, content-addressed validation item set. A validation item is question + source document + answer + claims, not a `dataset_versions` row (which has no agent answer).

| Column | Type | Constraint / meaning |
|---|---|---|
| `item_set_id` | `VARCHAR(64)` PK | Deterministic id over the tenant scope plus the canonical item payload. |
| `tenant_id` | `VARCHAR(64)` NULL | FK `tenants.tenant_id` `ON DELETE RESTRICT`, indexed; follows `TenantOwnedMixin` (`storage/models.py:46-59`). NULL means explicitly unowned, never everyone (`storage/repositories.py:135-151`). New writer paths must supply explicit tenant scope. |
| `item_set_content_hash` | `CHAR(64)` NOT NULL | SHA-256 of the canonical item-set payload defined below; unique within tenant scope. |
| `schema_version` | `VARCHAR(64)` NOT NULL | Accepted item-set schema version, `validation-item-set/1`; a new schema is a new version, not a mutation. |
| `item_payload` | `JSON` NOT NULL | Canonical payload: ordered items, each with `item_id`, `question`, `source_document` (`document_id`, `content_hash`, `text`), `answer`, `answer_origin`, and `claims` (`claim_id`, `text`). `answer_origin` is `REAL_AGENT_OUTPUT`, `PLANTED_ERROR` or `SYNTHETIC_NO_PLANTED_ERROR` (Corrected (14.F4)). No generator expected answer or model label is accepted. `answer_origin` and the item's risk level never appear in anything shown to annotators or sent to the judge (Corrected (14.F4)). |
| `source_document_content_hashes` | `JSON` NOT NULL | Sorted array of the item `source_document.content_hash` values. Each source document may appear at most once per validation set; duplicates are refused at creation (repository and trigger/constraint check item count equals list length and distinct hashes). |
| `dataset_version_id` | `VARCHAR(64)` NULL | **Optional provenance only**, not required and not identity/content (Amended (13.E6)); FK `dataset_versions.dataset_version_id` `ON DELETE RESTRICT` when non-null, tenant-consistent. Unlike the removed required label-set FK, it does not assert that the validation items are a dataset row. |
| `item_count` | `INTEGER` NOT NULL | `CHECK (item_count >= 1)`; must equal `len(item_payload.items)` and `len(source_document_content_hashes)`. |
| `created_at` | `TIMESTAMPTZ` NOT NULL | Insert timestamp. |

**Canonical item-set hash (defined).** `content_hash` uses the existing canonical JSON rule (UTF-8, sorted keys, compact separators, no NaN/non-JSON constants; same rule as `evaluation/manifest.py:83-84` and `datasets/lifecycle.py:82-96`). The hashed object is:

```
{
  "schema_version": "validation-item-set/1",
  "items": [
    {
      "item_id": "<unique non-empty id>",
      "question": "<non-empty text>",
      "source_document": {
        "document_id": "<non-empty id>",
        "content_hash": "<SHA-256 hex of UTF-8 source_document.text>",
        "text": "<exact source document text>"
      },
      "answer": "<non-empty agent answer or planted bad answer text>",
      "answer_origin": "REAL_AGENT_OUTPUT" | "PLANTED_ERROR" | "SYNTHETIC_NO_PLANTED_ERROR",
      "claims": [{"claim_id": "<unique per item>", "text": "<non-empty claim text>"}]
    }
  ]
}
```

Items are sorted by `item_id` and each item's claims by `claim_id` before encoding; `item_id` and per-item `claim_id` must be unique; each item has at least one claim. `source_document.content_hash` is SHA-256 hex of the exact UTF-8 source document text bytes (no normalization). `item_set_content_hash = SHA-256(canonical_json(payload))`. `dataset_version_id` is provenance metadata excluded from this content hash. The risk level of each item is not part of this payload; it is the separately hashed risk assignment fixed at study registration (Corrected (14.F2), section 3.3). Repository and database trigger refuse duplicate `source_document_content_hash` in one set, so one validation set uses each source document at most once and answers do not share a source document; otherwise creation is refused.

Tenant and immutability guards: append-only trigger `BEFORE UPDATE OR DELETE` (`migrations/0013_identity_tenancy_foundation.sql:152-166`); tenant parent trigger for optional `dataset_version_id` (`migrations/0014_tenant_ownership.sql:112-151`, `:166-176`; `0020_statistical_gate_evidence.sql:24-30`); no update/delete repository method; content hash, item count and source uniqueness verified on create/read. Indexes: PK `item_set_id`; scope-aware unique index on `item_set_content_hash`; `tenant_id`; optional `dataset_version_id`; content hash.

### 3.2 `judge_validation_label_sets` (immutable human-label evidence; Amended (13.E5), (13.E6), (13.D2))

One row is one immutable, content-addressed human annotation set for one validation item set. The required `dataset_version_id` FK is removed and replaced by required `item_set_content_hash`, plus optional provenance `dataset_version_id` (Amended (13.E6)).

| Column | Type | Constraint / meaning |
|---|---|---|
| `label_set_id` | `VARCHAR(64)` PK | Deterministic id over tenant scope, `item_set_content_hash` and canonical label payload; not client-supplied. |
| `tenant_id` | `VARCHAR(64)` NULL | FK `tenants.tenant_id` `ON DELETE RESTRICT`, indexed; explicit scope, NULL means unowned not wildcard. |
| `item_set_content_hash` | `CHAR(64)` NOT NULL | **Required** (replaces required dataset FK, Amended (13.E6)); must match a tenant-consistent `judge_validation_item_sets` row and its canonical hash. |
| `dataset_version_id` | `VARCHAR(64)` NULL | **Optional provenance only** (Amended (13.E6)); FK `dataset_versions.dataset_version_id` `ON DELETE RESTRICT` when non-null; tenant guard; not part of item identity. |
| `label_content_hash` | `CHAR(64)` NOT NULL | SHA-256 of canonical label payload bound to `item_set_content_hash` and schema version; separately stored for integrity verification. |
| `schema_version` | `VARCHAR(64)` NOT NULL | Accepted label schema version, `validation-labels/1`; new schema is new version. |
| `label_payload` | `JSON` NOT NULL | Canonical per-claim human annotation evidence: `item_id`, `claim_id`, each human annotator's raw label (`supported`/`contradicted`/`not_mentioned`/`unclear`), final resolved claim label, per-claim disagreement flag, resolution method/reference, then derived per-answer label `GOOD`/`BAD`/`EXCLUDED_UNCLEAR`. Stores claim labels, not only answer labels (Amended (13.E5)). Ground truth is human-only; no `expected_answer`, model output, judge output or generator field is accepted as a label source. |
| `label_origin` | `VARCHAR(16)` NOT NULL | `CHECK (label_origin = 'human')`. |
| `annotator_count` | `INTEGER` NOT NULL | `CHECK (annotator_count >= 2)`; at least two independent human annotators (Amended (13.D2)). |
| `annotation_isolation_attested` | `BOOLEAN` NOT NULL | `CHECK (annotation_isolation_attested = TRUE)`; recorded attestation that annotators were independent and blind to the judge and to each other (Amended (13.D2)). Honesty remains attestation-limited. |
| `percent_agreement` | `DOUBLE PRECISION` NOT NULL | Finite fraction in `[0, 1]` (displayed as a percentage times 100); recorded for the annotation set (Amended (13.D2)). No minimum value check for now (D2). |
| `cohen_kappa` | `DOUBLE PRECISION` NULL | Cohen's kappa in `[-1, 1]` when `cohen_kappa_status = 'DEFINED'`; `NULL` exactly when `cohen_kappa_status = 'UNDEFINED_EXPECTED_AGREEMENT_ONE'` (Corrected (14.F1)). An undefined kappa is not an error. No minimum value check for now (D2). |
| `cohen_kappa_status` | `VARCHAR(40)` NOT NULL | `CHECK IN ('DEFINED', 'UNDEFINED_EXPECTED_AGREEMENT_ONE')`; undefined exactly when expected agreement equals 1, so no division is performed (Corrected (14.F1)). |
| `disagreement_count` | `INTEGER` NOT NULL | `CHECK (disagreement_count >= 0)`; count of per-claim disagreements requiring resolution. |
| `resolution_method` | `VARCHAR(32)` NOT NULL | `CHECK IN ('NOT_NEEDED', 'DISCUSSION', 'ADJUDICATION')`; zero disagreements requires `NOT_NEEDED`; positive disagreements requires a human resolution method. |
| `resolution_ref` | `VARCHAR(255)` NULL | Human resolver/adjudicator reference or immutable adjudication record reference; required when `disagreement_count > 0` (every disagreement needs recorded human resolution, Amended (13.D2)); no secret material. |
| `created_at` | `TIMESTAMPTZ` NOT NULL | Insert timestamp. |

Constraints and guards:

- `UNIQUE` within tenant scope on `label_content_hash` (scope-aware partial/expression unique index so NULL tenants are distinct); identical replay returns same row after hash verification, conflicting payload for same scope/hash is refused.
- `CHECK` positive disagreement count has non-empty resolution method/reference; zero disagreements has `NOT_NEEDED`; finite percentage; `cohen_kappa` finite in `[-1, 1]` iff status `DEFINED` and `NULL` iff status `UNDEFINED_EXPECTED_AGREEMENT_ONE` (Corrected (14.F1)); `label_origin='human'`; annotator count >=2 and isolation attested.
- Repository and SQL checks verify every item/claim in the item set has a final claim label and raw annotations; only allowed human label words; answer label is derived exactly by E5 (`GOOD` iff all final claim labels `supported`; `BAD` if any `contradicted` or `not_mentioned`; otherwise `EXCLUDED_UNCLEAR`); all resolutions present; agreement values present; no forbidden source fields.
- Tenant parent trigger verifies `item_set_content_hash` points to a matching same-tenant (or explicitly unowned) item set, and optional `dataset_version_id` is tenant-consistent.
- Append-only trigger `BEFORE UPDATE OR DELETE`; repository has no update/delete method.

Indexes: PK `label_set_id`; scope-aware unique index on `label_content_hash`; `tenant_id`; `item_set_content_hash`; optional `dataset_version_id`; `label_content_hash`.

### 3.3 `judge_validation_studies` (pre-registration before results — new; Amended (13.E7), (13.E4))

One row is one immutable, pre-registered study attempt. Registration happens before its judge results exist and uses identity, item set hash, limits and planned size. Every registered study stays visible even if abandoned; rows are never updated or deleted.

| Column | Type | Constraint / meaning |
|---|---|---|
| `study_id` | `VARCHAR(64)` PK | Deterministic id over tenant scope, canonical registration fields and `attempt_ordinal`; unique per registration. |
| `tenant_id` | `VARCHAR(64)` NULL | Existing nullable tenant FK/index pattern; explicit scope, NULL means unowned only. |
| `manifest_hash` | `CHAR(64)` NOT NULL | FK `evaluator_manifests.manifest_hash` `ON DELETE RESTRICT`; exact judge identity. |
| `metric_name` | `VARCHAR(100)` NOT NULL | Exact metric identity component; repository verifies against manifest payload. |
| `risk_assignment` | `JSON` NOT NULL | Canonical object `{item_id: 'HIGH' \| 'MEDIUM' \| 'LOW'}` with exactly one level for every item of the item set, fixed at registration (Corrected (14.F2)). One registered study (one judge run) may cover all three levels (Corrected (14.F3)). Replaces the single `risk_level` column of the study. |
| `risk_assignment_content_hash` | `CHAR(64)` NOT NULL | SHA-256 of `canonical_json({"schema_version": "validation-risk-assignment/1", "item_set_content_hash": ..., "levels": risk_assignment})`; its own hash, separate from the item-set hash, so per-level rates can be verified (Corrected (14.F2)). |
| `item_set_content_hash` | `CHAR(64)` NOT NULL | Required item set hash; must match an existing tenant-consistent item set (or item set supplied at registration and verified). |
| `planned_answer_count` | `INTEGER` NOT NULL | `CHECK (planned_answer_count >= 1)`; registered planned size before results exist; equals the item count of the risk assignment (Corrected (14.F2)). |
| `confidence_level` | `DOUBLE PRECISION` NOT NULL | `CHECK (confidence_level = 0.95)`; owner decision D1, passed explicitly. |
| `false_accept_limits` | `JSON` NOT NULL | Checked equal to `{"HIGH": 0.05, "MEDIUM": 0.10, "LOW": 0.15}` (Corrected (14.F3): one study covers every level, so the limits are stored per level). |
| `false_reject_limit` | `DOUBLE PRECISION` NOT NULL | `CHECK (false_reject_limit = 0.15)`. |
| `attempt_ordinal` | `INTEGER` NOT NULL | `CHECK (attempt_ordinal >= 1)`; ordinal of this registration among studies on the same tenant-scoped item set (computed under lock); unique with tenant scope and `item_set_content_hash`. |
| `earlier_attempt_count` | `INTEGER` NOT NULL | `CHECK (earlier_attempt_count = attempt_ordinal - 1 AND earlier_attempt_count >= 0)`; copies to the record so earlier attempts are shown (E7). |
| `registered_by` | `VARCHAR(255)` NOT NULL | Operator/service actor reference; no secret. |
| `registered_at` | `TIMESTAMPTZ` NOT NULL | Registration timestamp; precedes any results exposure for this study. |

Guards: append-only trigger; no update/delete; unique `(tenant scope, item_set_content_hash, attempt_ordinal)` and scope-aware unique `study_id`; repository registration and results import are separate commands/steps, and the results exposure trigger requires an existing registered study whose identity/item set/limits/planned size match the package; registration never stores judge results. A study with no results exposure remains visible as an abandoned/unfinished registration. Indexes: PK `study_id`; `tenant_id`; `(tenant_id, item_set_content_hash, attempt_ordinal)`; `manifest_hash`; `item_set_content_hash`.

### 3.4 `judge_validation_item_set_exposures` (every manifest tested on an item set — new; Amended (13.E7), (13.E4))

One append-only row records that judge results for a registered study on an item set were observed. It makes prior results visible and makes the item set count as tuning data for every later judge version once any results were seen.

| Column | Type | Constraint / meaning |
|---|---|---|
| `exposure_id` | `VARCHAR(64)` PK | Deterministic id over tenant scope, `study_id`, `judge_outputs_content_hash` and seen event; not client-supplied. |
| `tenant_id` | `VARCHAR(64)` NULL | Existing nullable tenant FK/index; explicit scope. |
| `study_id` | `VARCHAR(64)` NOT NULL | FK `judge_validation_studies.study_id` `ON DELETE RESTRICT`; registered before results. |
| `item_set_content_hash` | `CHAR(64)` NOT NULL | Must equal the registered study's item set hash (trigger/repository verifies). |
| `manifest_hash` | `CHAR(64)` NOT NULL | Must equal the registered study's manifest hash; stores the manifest tested on this item set. |
| `judge_outputs_content_hash` | `CHAR(64)` NOT NULL | SHA-256 of the observed results artifact/package; unique per study and output hash. |
| `unresolved_error_count` | `INTEGER` NOT NULL | `CHECK (unresolved_error_count >= 0)`; positive means study incomplete and no validation record may be created yet (E4). Resumed calls remain the same study/manifest. |
| `seen_at` | `TIMESTAMPTZ` NOT NULL | Time results were observed; must be at/after study registration. |

Guards: append-only trigger; trigger checks study exists and tenant/identity/item-set match; repository refuses an exposure without pre-registered study or with mismatched tenant; unique `(study_id, judge_outputs_content_hash)`. For each item set, taking all exposures yields the set of every manifest already tested on it. Prior exposure is defined per study (Corrected (14.F3)): the exposure rows of the same registered study, which may cover all three risk levels, never count as prior exposure of each other's levels; an exposure from any other study on the same item set does, whatever its manifest or levels. Indexes: PK `exposure_id`; `tenant_id`; `study_id`; `(tenant_id, item_set_content_hash)`; `manifest_hash`; unique `(study_id, judge_outputs_content_hash)`.

### 3.5 `judge_validation_records` (immutable validation/pilot/correction/revocation records; Amended (13.D1)–(13.D4), (13.E1)–(13.E8))

One row is one immutable registry record. Correction, revocation and revalidation are new rows pointing at the previous row; no row is edited.

| Column | Type | Constraint / meaning |
|---|---|---|
| `validation_record_id` | `VARCHAR(64)` PK | Deterministic content-addressed id over tenant scope and canonical record payload including `prior_record_id`; same content idempotent, conflicting content refused. |
| `tenant_id` | `VARCHAR(64)` NULL | Existing nullable tenant FK/index; explicit scope, NULL unowned not wildcard. |
| `record_type` | `VARCHAR(16)` NOT NULL | `CHECK IN ('PILOT', 'VALIDATION', 'CORRECTION', 'REVOCATION')`. |
| `status` | `VARCHAR(24)` NOT NULL | `CHECK IN ('PILOT_REJECTED', 'PILOT_INCONCLUSIVE', 'VALIDATED', 'REJECTED', 'INCONCLUSIVE', 'REVOKED')`; stored status never changes. |
| `prior_record_id` | `VARCHAR(64)` NULL | Self FK `judge_validation_records.validation_record_id` `ON DELETE RESTRICT`; NULL only first in chain, otherwise immediate preceding tip. |
| `study_id` | `VARCHAR(64)` NULL | FK `judge_validation_studies.study_id` `ON DELETE RESTRICT`; required for `PILOT`, `VALIDATION` and `CORRECTION`; NULL only for `REVOCATION`. A correction references the same study as its prior record unless it is a new validation study; the trigger enforces allowed transitions. |
| `item_set_content_hash` | `CHAR(64)` NOT NULL | Item set hash for the record; copied from study/label set, and from prior for revocation. |
| `earlier_attempt_count` | `INTEGER` NOT NULL | `CHECK (earlier_attempt_count >= 0)`; count of earlier registered studies on same tenant-scoped item set, shown in record (Amended (13.E7)). For revocation copies prior. |
| `prior_tested_manifest_hashes` | `JSON` NOT NULL | Canonical sorted unique array of manifest hashes already exposed on this item set by other studies at record creation (Amended (13.E7)); revocation copies prior. |
| `item_set_had_prior_results` | `BOOLEAN` NOT NULL | True if any other study had results observed on this item set before this record's results; if true this record cannot be `VALIDATED` (Amended (13.E7)). The records of the other risk levels of the same registered study are not prior results (Corrected (14.F3)). |
| `manifest_hash` | `CHAR(64)` NOT NULL | FK `evaluator_manifests.manifest_hash` `ON DELETE RESTRICT`; exact identity component. |
| `metric_name` | `VARCHAR(100)` NOT NULL | Exact identity component; repository verifies against manifest (`evaluation/manifest.py:133-151`). |
| `risk_level` | `VARCHAR(8)` NOT NULL | `CHECK IN ('HIGH', 'MEDIUM', 'LOW')`; first stratum. Rates use only the items whose level in the study's risk assignment equals this value (Corrected (14.F2)). |
| `risk_assignment_content_hash` | `CHAR(64)` NOT NULL | Copied from the study; verified against the recomputed risk-assignment hash (Corrected (14.F2)). |
| `label_set_id` | `VARCHAR(64)` NULL | FK `judge_validation_label_sets.label_set_id` `ON DELETE RESTRICT`; required non-revocation, NULL only revocation. |
| **Cross-check rule (not a column)** | — | `PILOT` and its corrections use pilot statuses; `VALIDATION` and confirmatory corrections use confirmatory statuses; `REVOCATION` is always `REVOKED`; a pilot correction can never yield `VALIDATED`. |
| `model_binding_kind` | `VARCHAR(32)` NOT NULL | `CHECK IN ('IMMUTABLE_MODEL_ID', 'PINNED_PROVIDER_REVISION', 'LOCAL_WEIGHTS_DIGEST', 'MUTABLE_ALIAS')` (Amended (13.D4)). `VALIDATED` requires the first three; `MUTABLE_ALIAS` never validates; open-weight on third-party host without documented fixed revision is classified `MUTABLE_ALIAS`. |
| `model_binding_reference` | `VARCHAR(255)` NOT NULL | Non-empty binding reference: immutable model id, pinned provider revision/snapshot reference, 64-hex local-weights digest, or observed alias for `MUTABLE_ALIAS`; no secret. |
| `tuning_content_hashes` | `JSON` NOT NULL | Canonical sorted unique SHA-256 hashes declared as used to tune prompt/evaluator, covering datasets/item sets by content hash (Amended (13.E6), (13.E7)); repository rejects any intersection with this record's `item_set_content_hash`. |
| `provenance_attestation` | `TEXT` NULL | Required non-empty for non-revocation records; explicit operator attestation that declared tuning lists/provenance are complete; accepted for now by D6 with limitation documented (Amended (13.D6)). |
| `confidence_level` | `DOUBLE PRECISION` NULL | Required non-revocation: `CHECK (confidence_level = 0.95)` (Amended (13.D1)); NULL only revocation. |
| `false_accept_count` | `INTEGER` NULL | Count of human-BAD answers with outcome `ACCEPT`; non-revocation required `>=0`, `<=` denominators. |
| `false_accept_denominator` | `INTEGER` NULL | All human-BAD answers (primary FA denominator); includes every outcome including UNREADABLE/ABSTAIN (Amended (13.E3)); `>=0`. |
| `false_accept_lower` | `DOUBLE PRECISION` NULL | Wilson lower bound for primary FA; `NULL` exactly when denominator zero, else `[0,1]`. |
| `false_accept_upper` | `DOUBLE PRECISION` NULL | Wilson upper bound for primary FA; `NULL` exactly when denominator zero, else `[0,1]`. |
| `false_accept_limit` | `DOUBLE PRECISION` NULL | Recorded approved limit: 0.05 HIGH, 0.10 MEDIUM, 0.15 LOW; `CHECK` in `(0,1)`. |
| `false_accept_sensitivity_denominator` | `INTEGER` NULL | Second FA denominator: bad answers excluding those whose outcome is `UNREADABLE` or reserved `ABSTAIN` (Amended (13.E3)); `>=0`. |
| `false_accept_sensitivity_lower` | `DOUBLE PRECISION` NULL | Wilson lower bound for sensitivity FA calculation; `NULL` when denominator zero else `[0,1]`. |
| `false_accept_sensitivity_upper` | `DOUBLE PRECISION` NULL | Wilson upper bound for sensitivity FA calculation; `NULL` when denominator zero else `[0,1]`. |
| `false_reject_count` | `INTEGER` NULL | Count of human-GOOD answers not accepted: outcomes `REJECT`, `AMBIGUOUS`, reserved `ABSTAIN`, or `UNREADABLE` (Amended (13.E2)); `>=0`, `<=` denominator. |
| `false_reject_denominator` | `INTEGER` NULL | Count of human-GOOD answers (`>=0`); EXCLUDED_UNCLEAR are not included. |
| `false_reject_lower` | `DOUBLE PRECISION` NULL | Wilson lower bound for FR; `NULL` when denominator zero else `[0,1]`. |
| `false_reject_upper` | `DOUBLE PRECISION` NULL | Wilson upper bound for FR; `NULL` when denominator zero else `[0,1]`. |
| `false_reject_limit` | `DOUBLE PRECISION` NULL | Recorded approved limit: `0.15` every risk level. |
| `excluded_unclear_count` | `INTEGER` NULL | Human-labelled answers `EXCLUDED_UNCLEAR`; counted/shown, in neither denominator (Amended (13.E5)); `>=0`. |
| `sample_answer_count` | `INTEGER` NULL | `>=0`; must equal `false_accept_denominator + false_reject_denominator + excluded_unclear_count` (Amended (13.E5)). |
| `unresolved_judge_error_count` | `INTEGER` NULL | Must be `0` for any record; unresolved ERROR blocks creation (Amended (13.E4)). |
| `resolved_judge_error_count` | `INTEGER` NULL | Count of call errors/timeouts/rate limits that were resolved by completing missing calls under the same manifest; shown, not a judge result outcome; `>=0`. |
| `unreadable_reply_count` | `INTEGER` NULL | Total replies that failed strict parser/schema for all answers; `>=0`. |
| `abstention_count` | `INTEGER` NULL | Total reserved explicit `ABSTAIN` outcomes; `>=0`; the live claim-support engine has no abstention output so this count is 0 for it; kept as reserved registry value (Amended (13.E9)). |
| `ambiguous_answer_count` | `INTEGER` NULL | Answer-level outcomes `AMBIGUOUS` (no rejecting verdict, at least one `AMBIGUOUS` claim verdict); `>=0`. |
| `ambiguous_verdict_count` | `INTEGER` NULL | Individual `AMBIGUOUS` claim verdicts, including on answers that also reject; detail count, never a substitute for answer-level counts. |
| `outcome_counts_by_label` | `JSON` NULL | Canonical breakdown by human label `GOOD`/`BAD`/`EXCLUDED_UNCLEAR` and outcome `ACCEPT`/`REJECT`/`AMBIGUOUS`/`UNREADABLE`/`ABSTAIN`; each category stored and shown separately (Amended (13.E2), (13.E3), (13.E5)); recomputed and verified. |
| `real_bad_answer_count` | `INTEGER` NULL | Count of human-BAD answers whose item `answer_origin` is `REAL_AGENT_OUTPUT` (Amended (13.E8)); `>=0`. |
| `planted_bad_answer_count` | `INTEGER` NULL | Count of human-BAD answers whose item `answer_origin` is `PLANTED_ERROR` (Amended (13.E8)); `>=0`. A record based only on planted errors cannot be `VALIDATED`. |
| `synthetic_bad_answer_count` | `INTEGER` NULL | Count of human-BAD answers whose item `answer_origin` is `SYNTHETIC_NO_PLANTED_ERROR` (Corrected (14.F4)); `>=0`. Real + planted + synthetic must sum to `false_accept_denominator`. Fail-closed reading (14.F4): `VALIDATED` needs `real_bad_answer_count >= 1`. |
| `evidence_payload` | `JSON` NULL | Canonical evidence: item-set and label-set hashes, study registration/id and exposures snapshot, source file hashes, judge-output artifact hash, per-answer receipts (item/answer id, per-claim labels, answer label, `answer_origin`, judge outcome, per-claim verdicts, raw-reply hash, error attempts), tuning hashes, outcome breakdown, and `eligibility_findings` list recording non-breach validation blockers such as `PLANTED_ONLY_BAD_ANSWERS` with reason (E8). Required non-revocation; revocation carries reason/prior reference. |
| `reason` | `TEXT` NULL | Required non-empty for `CORRECTION` and `REVOCATION`; explains change or withdrawal. |
| `recorded_by` | `VARCHAR(255)` NOT NULL | Operator/service actor reference; no secret. |
| `valid_from` | `TIMESTAMPTZ` NOT NULL | Start of validity interval for `VALIDATED`; stored explicitly. |
| `valid_until` | `TIMESTAMPTZ` NULL | Required exactly for `VALIDATED`, with `valid_until > valid_from` and `valid_until <= valid_from + INTERVAL '180 days'` (Amended (13.D3), owner judgment not researched); half-open `[valid_from, valid_until)`. |
| `content_hash` | `CHAR(64)` NOT NULL | SHA-256 canonical record payload excluding hash; verified at insert/read. |
| `created_at` | `TIMESTAMPTZ` NOT NULL | Insert timestamp. |

Constraints and guards:

- Status/type cross-checks: `status='REVOKED'` iff `record_type='REVOCATION'`; `PILOT_*` only for pilot class (`PILOT`/pilot `CORRECTION`); `VALIDATED` only for confirmatory class (`VALIDATION`/confirmatory `CORRECTION`); `VALIDATION` cannot produce pilot statuses; `REVOCATION` has `label_set_id IS NULL` and evidence/count fields NULL; non-revocation records have non-null study/label set/item set, statistics, confidence 0.95, evidence, provenance attestation, outcome breakdown and counts satisfying nonnegativity, count ≤ denominator, sum rules (`sample_answer_count = bad + good + excluded_unclear`; real+planted+synthetic bad = bad denominator (Corrected (14.F4)); sensitivity denominator = bad denominator minus bad UNREADABLE minus bad ABSTAIN outcomes; FR count = good answers minus accepted good; unresolved error count = 0).
- `CHECK (status <> 'VALIDATED' OR (valid_until IS NOT NULL AND valid_until > valid_from AND valid_until <= valid_from + INTERVAL '180 days' AND model_binding_kind IN ('IMMUTABLE_MODEL_ID','PINNED_PROVIDER_REVISION','LOCAL_WEIGHTS_DIGEST') AND item_set_had_prior_results = FALSE AND real_bad_answer_count >= 1 AND confidence_level = 0.95 AND false_accept_upper <= false_accept_limit AND false_accept_sensitivity_upper <= false_accept_limit AND false_reject_upper <= false_reject_limit))`; `CHECK (status = 'VALIDATED' OR valid_until IS NULL)`. Repository/derivation additionally verify label/annotator/resolution, item-set/study integrity, minima and recomputed Wilson bounds.
- Identity/tip constraints: unique partial index one root per tenant scope × `manifest_hash` × `metric_name` × `risk_level`; unique index on `prior_record_id` prevents branching; lineage trigger requires successor tenant (IS NOT DISTINCT FROM), manifest, metric, risk and item-set chain consistency, predecessor is current tip, transition allowed, and revocation copies item set/earlier count from prior.
- Tenant parent trigger on `label_set_id` (when non-null) and `study_id` (when non-null) using `enforce_tenant_parent` patterns (`0014_tenant_ownership.sql:112-176`; `0020_statistical_gate_evidence.sql:24-30`), plus lineage trigger refuses cross-tenant supersession.
- Insert-only: `BEFORE UPDATE OR DELETE` trigger raises (`0013_identity_tenancy_foundation.sql:152-166`). No repository update/delete.
- Content integrity: repository recomputes canonical record hash, label-set hash, item-set hash, dataset provenance hashes, model binding reference/digest and evidence artifact hashes on create/read; manifest hash/payload/metric equality as in `EvaluatorManifestRepository` (`storage/repositories.py:4444-4508`). Any stored mismatch is fail-closed integrity mismatch (section 6), never validated.
- Idempotency: exact replay returns existing verified row; same deterministic id with different canonical content raises integrity error (pattern `StatisticalGateEvidenceRepository` at `repositories.py:4511-4605`).

Indexes: PK `validation_record_id`; `tenant_id`; scope/identity lookup `(tenant_id, manifest_hash, metric_name, risk_level)`; `manifest_hash`; `study_id`; `label_set_id`; `item_set_content_hash`; status/type lookup; scope-aware unique root partial index; unique `prior_record_id`; content hash.

### 3.6 Tenant and immutability invariants

- A registry query never queries without an explicit tenant scope or explicit unowned flag. Repository resolution uses `_tenant_scope` (`repositories.py:135-151`) and returns no record for another tenant; the pure derivation still checks tenant equality defensively.
- Every new registry row is written with an explicit verified tenant scope from its item set/study/parent; unowned new writes are not exposed by public writer APIs.
- No update/delete exists at ORM, repository or API level. PostgreSQL triggers are the database backstop; SQLite model/repository tests verify the same insert-only API and hash refusal, while trigger execution is verified only on PostgreSQL with `DATABASE_URL`.

---

## 4. Statuses and allowed transitions

### 4.1 Stored statuses (immutable on a row; Amended (13.E1), (13.E3), (13.E5), (13.E7), (13.E8), (13.D4))

| Stored status | Meaning |
|---|---|
| `PILOT_REJECTED` | Pilot evidence valid enough to evaluate and at least one of the three measured rates has a BREACH (`lower > limit`), using the E1 trichotomy and E3 two FA calculations; rejects a poor judge and never grants validation. |
| `PILOT_INCONCLUSIVE` | Pilot record with no BREACH that is not all-PASS or has another eligibility failure, including when all three rates PASS and all denominators are sufficient: a pilot is categorically never `VALIDATED` (requirement 9). |
| `VALIDATED` | Confirmatory record where all three rates PASS (`upper <= limit` for false accept with all bad answers, false accept excluding bad UNREADABLE/ABSTAIN, and false reject), both FA denominators and the FR denominator meet the minima, and every other eligibility rule passes: per-claim human labels and resolution, at least two blind annotators with percentage agreement and Cohen's kappa, canonical item set with one source document per set, no prior results exposure on the item set/tuning intersection, not based only on planted bad errors, approved model binding, confidence 0.95, registered study, explicit future `valid_until` no later than 180 days, immutable integrity. Only status that resolves true. |
| `REJECTED` | Confirmatory record with at least one BREACH (`lower > limit`) in any of the three rates. Any breach rejects regardless of other denominator or eligibility sufficiency; not validated. |
| `INCONCLUSIVE` | Confirmatory record that is neither validated nor rejected: at least one rate is UNDECIDED (`lower <= limit < upper`), denominator below minimum or zero, or another non-breach eligibility failure (for example mutable alias, prior results exposure/tuning contamination, planted-only bad answers) prevents validation. Not validated. |
| `REVOKED` | Revocation record withdrawing trust from the prior tip. Not validated; never edited back. |

### 4.2 Effective resolution states (derived, never stored as a mutation)

- `EFFECTIVE_VALIDATED`: current tip has stored `VALIDATED`, integrity/label/item-set/study/manifest/model-binding checks pass, and `valid_from <= now < valid_until` within the 180-day maximum.
- `EXPIRED`: current tip has stored `VALIDATED` and `now >= valid_until` (no more than 180 days after `valid_from`). Resolves not validated; no row changes and no scheduled job is required.
- `NOT_VALIDATED` with a reason code: missing record, identity mismatch, tenant mismatch, integrity mismatch, superseded/non-tip, revoked, pilot-only, rejected, inconclusive, manifest/model-binding failure, tuning/prior-exposure ineligibility, planted-only ineligibility, or expiry.
- `SUPERSEDED`: historical row with a successor; kept for audit and for past decisions that cite it. Not the resolution candidate for new decisions.

### 4.3 Allowed append transitions

No transition edits a prior row. "Current tip" means the unique record in the tenant scope × identity chain with no successor. A new row must reference the current tip (or be the first row) and, for pilot/validation/correction evidence, the pre-registered study (Amended (13.E7)). A validation attempt on an item set that already has results from another study may still be recorded, but it cannot become `VALIDATED`; it is `REJECTED` on any BREACH or `INCONCLUSIVE` otherwise.

| Current tip (or effective state) | Allowed new `record_type` and resulting stored status |
|---|---|
| None | First `PILOT` → `PILOT_REJECTED` / `PILOT_INCONCLUSIVE`; first `VALIDATION` → `VALIDATED` / `REJECTED` / `INCONCLUSIVE` (subject to pre-registered study). |
| `PILOT_REJECTED` or `PILOT_INCONCLUSIVE` | `PILOT` or `CORRECTION` → pilot statuses only; `VALIDATION` (fresh confirmatory study and fresh item set with no prior results on it) → confirmatory statuses; `REVOCATION` → `REVOKED`. A correction of a pilot stays pilot class and can never yield `VALIDATED`. |
| `VALIDATED` | `CORRECTION` (corrected confirmatory evidence) → `VALIDATED` / `REJECTED` / `INCONCLUSIVE`; fresh `VALIDATION` → any confirmatory status (latest tip controls, so new inconclusive/rejected study fail-closes); `REVOCATION` → `REVOKED`. A new pilot cannot supersede confirmatory evidence. |
| `REJECTED` or `INCONCLUSIVE` | Same confirmatory corrections/revalidation as `VALIDATED`, or `REVOCATION` → `REVOKED`; new `VALIDATION` requires fresh study/evidence. |
| Effective `EXPIRED` (stored tip still `VALIDATED`) | Fresh `VALIDATION` → confirmatory statuses (new study/evidence; renewal is a new record, Amended (13.D3)); `CORRECTION` → confirmatory statuses; `REVOCATION` → `REVOKED`. No pilot supersession. |
| `REVOKED` | Only a fresh `VALIDATION` → confirmatory statuses, using a pre-registered study and a different item-set/label-set content hash from the revoked record with fresh human evidence and no prior results exposure (otherwise duplicate/cosmetic revalidation is refused). `CORRECTION`, `REVOCATION` on already revoked tip, and new pilots are disallowed. The revoked record remains. |

Integrity or persistence failures never append a status transition: duplicate conflicting content, bad hashes, cross-tenant lineage, missing manifest or pre-registered study, illegal transition is refused and leaves chain unchanged. Structural package failures (non-human or unresolved labels, duplicate source document, unresolved ERROR) refuse record creation (section 7.2).

### 4.4 Status derivation precedence for a valid new study (Amended (13.E1), (13.E2), (13.E3), (13.E4), (13.E7), (13.E8), (13.D4))

1. Structural/integrity checks must pass before a record is created: registered study existed before results, canonical item/label/record hashes, per-claim human labels and resolutions complete, one source document per item set, strict parser output, and `unresolved_judge_error_count = 0` (E4). Failure refuses creation and leaves any study registration visible; nothing is silently dropped.
2. Compute the three rates and their Wilson intervals with `C = 0.95` explicit: (a) false accept with all human-BAD answers; (b) false accept with human-BAD answers excluding `UNREADABLE` and reserved `ABSTAIN` outcomes; (c) false reject counting every human-GOOD answer not `ACCEPT` (REJECT, AMBIGUOUS, reserved ABSTAIN, UNREADABLE). Classify each rate: `PASS` if `upper <= limit`; `BREACH` if `lower > limit`; otherwise `UNDECIDED` (E1).
3. If **any BREACH** exists in any of the three rates → `PILOT_REJECTED` (pilot class) or `REJECTED` (confirmatory), even if other rates/denominators/eligibility are incomplete (E1). (`ERROR` is not a rate; unresolved ERROR already blocks step 1.)
4. Else if all three rates are `PASS`, both FA denominators meet their risk minimum, FR denominator meets its minimum, and every other eligibility check passes (human labels, item set uniqueness, no prior results exposure/tuning overlap, not planted-only bad errors, approved model binding, 0.95 confidence, explicit validity <=180 days and other section 6 checks):
   - confirmatory record → `VALIDATED` with explicit future `valid_until` no later than 180 days after `valid_from`;
   - pilot record → `PILOT_INCONCLUSIVE`, **never `VALIDATED`**.
5. Else (all other cases: any `UNDECIDED`, denominator below minimum/zero, mutable alias, prior results exposure/tuning contamination, planted-only bad errors, or other non-breach eligibility failure) → `PILOT_INCONCLUSIVE` (pilot) or `INCONCLUSIVE` (confirmatory). The record states which condition blocked validation; planted-only bad errors are `INCONCLUSIVE` unless a breach makes them `REJECTED`/`PILOT_REJECTED` (E8).

---

## 5. Statistics

All formulas below are exact definitions. Arithmetic values were recalculated with `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe` using Python standard-library arithmetic only; no script file was written. They are **INSPECTED ONLY** calculations for this plan, not observed validation data and not a test run. Owner decision D1 fixes confidence at 0.95, passed explicitly; requirement 4 fixes the approved limits; all numeric recomputations below use `C = 0.95` (Amended (13.D1)).

### 5.1 Unit: one answer, not one claim (Amended (13.E5), (13.E6), (13.E9))

The unit is the **answer** (one validation item: question + source document + answer + claims, Amended (13.E6)). Each item has per-claim human labels rolled up to exactly one answer-level human label: `GOOD`, `BAD`, or `EXCLUDED_UNCLEAR` (Amended (13.E5)). Only `GOOD` and `BAD` answers enter error-rate denominators; `EXCLUDED_UNCLEAR` answers are counted and shown separately and are in neither denominator.

Justification: the live per-claim judge returns verdicts for all claims of one answer in one call on shared question, answer and context (`evaluation/engines/claim_support_judge.py:266-307`, model call at `:305`; `ClaimSupportResult` at `:138-145`). Claims of one answer are not independent: an unreadable reply, context truncation, prompt misunderstanding or model error affects all claims together. Treating claims as Bernoulli trials would inflate denominators and narrow Wilson intervals, creating pseudoreplication; the design notes nested claims as a clustering risk (`docs/analysis_remediation_design.md:46`, `:248`, `:287`). Claim verdicts and per-claim human labels are stored and reported as detail (`ambiguous_verdict_count` and label payload), but every answer contributes at most once to an error-rate denominator. One validation set uses each source document at most once (E6), so answers do not share a source document and are treated as independent answer units.

### 5.2 Answer-level judge outcomes and non-ACCEPT categories (Amended (13.E2), (13.E3), (13.E4), (13.E9))

For each human-labelled `GOOD` or `BAD` answer, apply this deterministic classification to the final completed judge result. `ERROR` is not a judge result (E4).

| Answer-level outcome | Definition | If human label `BAD` (false accept counting) | If human label `GOOD` (false reject counting, E2) |
|---|---|---|---|
| `ACCEPT` | Valid complete readable verdict set, every claim `SUPPORTED` (the only accepting outcome). | Counts in FA numerator; in both FA denominators. | Not a false reject (accepted good answer). |
| `REJECT` | Valid complete readable verdict set containing at least one `CONTRADICTED` or `NOT_SUPPORTED`. Extra `AMBIGUOUS` verdicts are counted in `ambiguous_verdict_count`; answer outcome remains `REJECT` (consistent with trusted-failure priority in `cases/outcomes.py:243-245`). | Not FA numerator; in both FA denominators. | Counts in FR numerator. |
| `AMBIGUOUS` | Valid complete readable verdict set with no rejecting verdict and at least one `AMBIGUOUS` verdict (all other claims `SUPPORTED`). | Not FA numerator; in both FA denominators (E3 excludes only `UNREADABLE` and `ABSTAIN`). | Counts in FR numerator (E2). |
| `UNREADABLE` | Reply exists but the live strict parser rejects it as unreadable: no text/blank text, malformed fence, invalid JSON, duplicate keys/constants, non-object, missing/unknown claim ids, missing/extra entry fields, verdict outside `SUPPORTED`/`CONTRADICTED`/`NOT_SUPPORTED`/`AMBIGUOUS`, or quote rule violation (`claim_support_judge.py:409-477`; `ClaimSupportJudgeError` at `:109-121`). | Not FA numerator; included in primary FA denominator; **excluded** from sensitivity FA denominator (E3). | Counts in FR numerator (E2). |
| `ABSTAIN` (reserved value) | Explicit abstention. The live `claim_support` judge has no abstention output (`ClaimSupportVerdict` only four values at `:93-97`; parser verdict check at `:459-463`); an abstention string is rejected as invalid verdict and classified `UNREADABLE`. `ABSTAIN` is kept only as a reserved registry/package vocabulary value for forward compatibility; no live claim-support writer or parser emits it (E9). | Not FA numerator; included in primary FA denominator; excluded from sensitivity FA denominator (E3). | Counts in FR numerator (E2) if a future accepted judge emits it. |
| `ERROR` | Transport failure, timeout, rate limit, exception or no response: **not a judge result**. A study with an unresolved ERROR is incomplete and cannot create a record; missing calls are completed under the same manifest and resolved error attempts are stored in evidence (`resolved_judge_error_count`), not as final outcomes (E4). | Not an outcome in a complete record; unresolved blocks record creation. | Not an outcome; unresolved blocks record creation. |

No answer is dropped silently: every item has a human label; `GOOD`/`BAD` answers have one final outcome among `ACCEPT`, `REJECT`, `AMBIGUOUS`, `UNREADABLE` or reserved `ABSTAIN`; `EXCLUDED_UNCLEAR` answers are counted and shown in neither denominator (E5). E2/E3 govern counting without any exclusion threshold: false-reject counts every non-accepted good answer; false-accept is calculated twice (all bad answers, and bad answers excluding `UNREADABLE` and reserved `ABSTAIN`); each outcome category is stored and shown separately in `outcome_counts_by_label` and count fields. A mixed outcome string or extra/missing claim verdict is `UNREADABLE`, never filtered.

### 5.3 Human labels (Amended (13.E5), (13.D2))

Ground truth is human annotation per claim. For every item and every claim, annotators assign one of `supported`, `contradicted`, `not_mentioned`, `unclear` (E5). After resolving disagreements, final claim labels are stored, not only answer labels. Roll-up rule (E5):

- answer is `GOOD` only if **all** final claim labels are `supported`;
- answer is `BAD` if **any** final claim label is `contradicted` or `not_mentioned`;
- otherwise answer is `EXCLUDED_UNCLEAR` (for example some labels `unclear` and none `contradicted`/`not_mentioned`).

`EXCLUDED_UNCLEAR` answers are counted and shown and are in neither denominator; `sample_answer_count = bad + good + excluded_unclear` (E5).

Annotation rules (D2): at least two independent human annotators, blind to the judge and to each other; every per-claim disagreement needs a recorded human resolution (`DISCUSSION` or `ADJUDICATION` with resolver reference); agreement is recorded as percentage agreement and Cohen's kappa; kappa is nullable with an explicit status and an undefined kappa (expected agreement 1) is not an error (Corrected (14.F1)); **no minimum agreement value** is required for now. `annotation_isolation_attested` and human provenance are recorded attestations; a hash cannot prove human identity or blindness. Ground truth may never come from another model/judge, the data generator's intended/expected answer, or the agent answer itself. The label set stores raw annotator labels, final per-claim labels, derived per-answer labels, agreement values and resolution details in `label_payload` with `label_origin='human'`.

### 5.4 Error-rate definitions (Amended (13.E2), (13.E3), (13.E5))

Let, for one exact identity stratum (manifest hash × metric × risk level):

- `D_FA_all` = number of human-`BAD` answers (all outcomes included, including `UNREADABLE` and reserved `ABSTAIN`);
- `D_FA_sens` = number of human-`BAD` answers **excluding** those whose judge outcome is `UNREADABLE` or reserved `ABSTAIN`; `D_FA_sens = D_FA_all - bad_unreadable - bad_abstain`, includes `ACCEPT`, `REJECT` and `AMBIGUOUS` bad answers;
- `FA` = number of human-`BAD` answers with answer-level outcome `ACCEPT` (same numerator for both FA calculations);
- `D_FR` = number of human-`GOOD` answers (all outcomes; `EXCLUDED_UNCLEAR` not included);
- `FR` = number of human-`GOOD` answers whose answer-level outcome is **not** `ACCEPT`: `REJECT`, `AMBIGUOUS`, reserved `ABSTAIN`, or `UNREADABLE` (E2); equivalently `FR = D_FR - count(GOOD and ACCEPT)`;
- `EXCLUDED_UNCLEAR` and `ERROR` are not in any denominator; unresolved `ERROR` blocks record creation; excluded count is shown.

Then:

- **False accept (primary):** `p_FA_all = FA / D_FA_all`;
- **False accept (sensitivity):** `p_FA_sens = FA / D_FA_sens`;
- **False reject:** `p_FR = FR / D_FR`.

Each rate stores its count, denominator and Wilson interval. A zero denominator makes that interval undefined and cannot pass. For `VALIDATED`, **both** FA calculations must PASS and both FA denominators must meet the risk minimum; a BREACH in either rejects; FR must PASS and its denominator meet the minimum. `D_FA_all`, `D_FA_sens`, `D_FR` and all counts are per exact identity stratum; validation for one risk level cannot validate another.

### 5.5 Wilson interval and comparison rule (Amended (13.D1), (13.E1))

Confidence is fixed by owner decision D1 at `C = 0.95`, passed explicitly as a parameter to the registry formula (the existing helper also defaults to 0.95 at `statistics/confidence.py:46`, but registry logic must not rely on an implicit default). For count `k`, denominator `n > 0`:

\[
z = \Phi^{-1}\left(1 - \frac{1-C}{2}\right)
\]

\[
\hat p = \frac{k}{n},\qquad
D = 1 + \frac{z^2}{n}
\]

\[
\text{center} = \frac{\hat p + \frac{z^2}{2n}}{D},\qquad
\text{half-width} = \frac{z\sqrt{\frac{\hat p(1-\hat p)}{n} + \frac{z^2}{4n^2}}}{D}
\]

\[
\text{lower} = \min(\max(0, \text{center} - \text{half-width}), \hat p),\qquad
\text{upper} = \max(\min(1, \text{center} + \text{half-width}), \hat p)
\]

This matches existing two-sided `wilson_interval` (`statistics/confidence.py:43-84`). Compare interval ends, never the point estimate, with no rounding before comparison. Per rate (applied separately to primary FA, sensitivity FA and FR):

- **PASS:** `upper <= limit`;
- **BREACH:** `lower > limit`;
- **UNDECIDED:** otherwise (`lower <= limit < upper`).

Limits are requirement-4 owner limits: false accept `0.05` HIGH, `0.10` MEDIUM, `0.15` LOW; false reject `0.15` for every level. Any BREACH in any of the three rates gives `REJECTED`/`PILOT_REJECTED`; `VALIDATED` requires all three PASS plus all other eligibility checks; everything else is `INCONCLUSIVE`/`PILOT_INCONCLUSIVE` (E1).

Worked arithmetic uses fixed `C = 0.95`, giving `z = 1.9599639845400536` and `z² = 3.8414588206941236` from the approved Python calculation. D1 fixes `C`; a future change would be a new owner decision and new records, never a mutation.

### 5.6 Minimum number of answers with zero errors (Amended (13.E1), (13.E3), (13.D1))

For zero numerator (`k = 0`), the Wilson upper bound simplifies to:

\[
U(0,n) = \frac{z^2}{n + z^2}
\]

Requiring `U(0,n) <= L`:

\[
\frac{z^2}{n + z^2} \le L
\iff n \ge \frac{z^2(1-L)}{L}
\]

\[
n_{\min}(L,C) = \left\lceil \frac{z^2(1-L)}{L} \right\rceil
\]

This is the smallest denominator with zero errors whose interval upper bound does not exceed limit `L`. It is also a necessary lower bound for any passing rate: for fixed `n`, `k = 0` minimizes the Wilson upper bound, so no smaller denominator can pass even with zero errors. With nonzero errors, evaluate the full interval and require PASS.

At fixed `C = 0.95`:

| Risk level | Rate / limit `L` | `z²(1-L)/L` | Smallest `n` | Upper at `n` | Upper at `n-1` |
|---|---:|---:|---:|---:|---:|
| HIGH | False accept, `L = 0.05` | 72.987717593188 | **73** | 0.049992007956 (passes) | 0.050651172596 (fails) |
| MEDIUM | False accept, `L = 0.10` | 34.573129386247 | **35** | 0.098900992324 (passes) | 0.101514554153 (fails) |
| LOW | False accept, `L = 0.15` | 21.768266650600 | **22** | 0.148654874609 (passes) | 0.154639018925 (fails) |
| All levels | False reject, `L = 0.15` | 21.768266650600 | **22** | 0.148654874609 (passes) | 0.154639018925 (fails) |

Thus, for a passing zero-error study at 95% confidence, the minimum **bad** human-labelled answers are 73 (HIGH), 35 (MEDIUM), 22 (LOW), and the minimum **good** human-labelled answers are 22 for every risk level. These minima apply independently to the primary FA denominator (`D_FA_all`), the sensitivity FA denominator (`D_FA_sens`), and the FR denominator (`D_FR`) for `VALIDATED` (Amended (13.E3)); if any bad answers are `UNREADABLE` or reserved `ABSTAIN`, `D_FA_all` must be large enough that `D_FA_sens` still meets the minimum. `EXCLUDED_UNCLEAR` answers do not count toward these minima. These are minimum answers, not claims.

### 5.7 Worked examples per risk level (Amended (13.E1))

All examples use fixed `C = 0.95`, 100 bad and 100 good human-labelled answers (no `EXCLUDED_UNCLEAR`), no `UNREADABLE`/reserved `ABSTAIN` outcomes so sensitivity FA equals primary FA, valid human labels and all other eligibility checks assumed to pass unless stated. They are illustrative arithmetic, not collected data. Lower and upper bounds are shown to six decimals for readability; comparison is on exact values.

#### 5.7.1 No-breach examples (updated statuses)

| Risk | Human-BAD / FA | FA point, lower, upper | FA limit classification (both FA calcs same) | Human-GOOD / FR | FR point, lower, upper | FR limit classification | Confirmatory result |
|---|---|---|---:|---|---:|---|---|
| **HIGH** | `D_FA_all = D_FA_sens = 100`, `FA = 2` | `p = 0.02`, lower 0.005502, upper **0.070012** | lower <= 0.05 < upper → **UNDECIDED** | `D_FR = 100`, `FR = 5` | `p = 0.05`, lower 0.021544, upper 0.111750 | upper <= 0.15 → **PASS** | No breach, not all PASS → **INCONCLUSIVE** |
| **MEDIUM** | `D_FA_all = D_FA_sens = 100`, `FA = 4` | `p = 0.04`, lower 0.015663, upper 0.098371 | upper <= 0.10 → **PASS** | `D_FR = 100`, `FR = 10` | `p = 0.10`, lower 0.055229, upper 0.174366 | lower 0.055229 <= 0.15 < upper → **UNDECIDED** | No breach, not all PASS → **INCONCLUSIVE** |
| **LOW** | `D_FA_all = D_FA_sens = 100`, `FA = 7` | `p = 0.07`, lower 0.034319, upper 0.137495 | upper <= 0.15 → **PASS** | `D_FR = 100`, `FR = 5` | `p = 0.05`, lower 0.021544, upper 0.111750 | upper <= 0.15 → **PASS** | All three rates PASS, denominators >= minima (100 >= 22) → **VALIDATED** only if every other eligibility check passes |

The HIGH example has upper 0.070012 > 0.05 but lower 0.005502 <= 0.05: it is `UNDECIDED`, not rejected, so the result is `INCONCLUSIVE`. The MEDIUM example is likewise `UNDECIDED` at FR because lower 0.055229 <= 0.15 < upper 0.174366, so it is `INCONCLUSIVE`, not rejected. The LOW example has all three rates PASS and denominators above minima; a pilot with these numbers is still only `PILOT_INCONCLUSIVE`, never `VALIDATED` (requirement 9), and a confirmatory record must also pass identity, human-label, item-set uniqueness, no prior results exposure/tuning overlap, not planted-only, model-binding, pre-registered study, validity <=180 days, and immutability checks.

#### 5.7.2 Real REJECTED examples with lower-bound BREACH (one per risk level, calculated)

| Risk | Human-BAD / FA | FA point, lower, upper | FA limit check | Human-GOOD / FR | FR point, lower, upper | FR check | Confirmatory result |
|---|---|---:|---|---:|---:|---|---|
| **HIGH** | `D_FA_all = D_FA_sens = 100`, `FA = 17` | `p = 0.17`, lower **0.108936**, upper 0.255480 | lower 0.108936 > 0.05 → **BREACH** | `D_FR = 100`, `FR = 5` | `p = 0.05`, lower 0.021544, upper 0.111750 | upper <= 0.15 → PASS | **REJECTED** |
| **MEDIUM** | `D_FA_all = D_FA_sens = 100`, `FA = 16` | `p = 0.16`, lower **0.100953**, upper 0.244203 | lower 0.100953 > 0.10 → **BREACH** | `D_FR = 100`, `FR = 5` | `p = 0.05`, lower 0.021544, upper 0.111750 | upper <= 0.15 → PASS | **REJECTED** |
| **LOW** | `D_FA_all = D_FA_sens = 100`, `FA = 25` | `p = 0.25`, lower **0.175452**, upper 0.343045 | lower 0.175452 > 0.15 → **BREACH** | `D_FR = 100`, `FR = 5` | `p = 0.05`, lower 0.021544, upper 0.111750 | upper <= 0.15 → PASS | **REJECTED** |

In each example a single rate BREACH (`lower > limit`) makes the confirmatory record `REJECTED` and the same pilot counts `PILOT_REJECTED`, regardless of the other rate passing. The same counts with pilot record type never validate.

Counting rules applied to all examples: false accept uses all bad answers and excludes only bad `UNREADABLE`/reserved `ABSTAIN` in the sensitivity calculation; false reject counts every good answer not accepted (REJECT, AMBIGUOUS, reserved ABSTAIN, UNREADABLE); `EXCLUDED_UNCLEAR` answers are neither denominator; unresolved ERROR blocks record creation; prior item-set results exposure/tuning contamination, planted-only bad answers, or a mutable alias prevents `VALIDATED` and yields `INCONCLUSIVE` unless a BREACH makes it `REJECTED`; all categories are counted and shown, never silently dropped.

---

## 6. Pure `judge_validated` derivation

The derivation is a pure function/package (`validation/derivation.py` in a later slice), with no database, file, environment, network or implicit clock access. The caller/resolver reads persisted records in an explicit tenant scope and passes immutable input views; the pure function returns a decision and proof fields. The existing `CaseEvidence.judge_validated: bool` and `derive_case_outcome` (`cases/outcomes.py:165`, `:231`) need no change now: a later 4.0.0 adapter will call this derivation and store the decision proof alongside the bool.

### 6.1 Inputs (Amended (13.D1)–(13.D4), (13.D6), (13.E1)–(13.E9))

- `JudgeValidationRequest`:
  - `manifest_hash` (exact 64-hex string);
  - `metric_name` (non-empty exact metric);
  - `risk_level` (`HIGH`/`MEDIUM`/`LOW` from `cases/classification.py:20-24`);
  - `tenant_id` (`str` for a tenant, or `None` meaning explicitly unowned; never a wildcard);
  - `now` (timezone-aware UTC timestamp injected by caller).
- `ManifestView | None`:
  - `manifest_hash`, canonical manifest payload (or canonical payload hash proof), `metric_name`;
  - `model_binding_kind` and `model_binding_reference`, verified from the manifest and supplied binding evidence. The existing manifest schema has only `model_id`/`provider_host` (`evaluation/manifest.py:46-47`), so binding evidence must be supplied through the future manifest-schema extension or registry evidence; `LOCAL_WEIGHTS_DIGEST` requires a 64-hex weight digest reference, and an open-weight model on a third-party host without a documented fixed revision is `MUTABLE_ALIAS` (D4).
- `ValidationRecordView | None`:
  - `record_id`, `record_type`, `status`, `prior_record_id`, `tenant_id`;
  - identity fields `manifest_hash`, `metric_name`, `risk_level`;
  - `study_id`, `item_set_id`, `item_set_content_hash`, `recomputed_item_set_content_hash`, `risk_assignment_content_hash`, `recomputed_risk_assignment_content_hash` (Corrected (14.F2)); optional `dataset_version_id` provenance pointer and its verified provenance status;
  - `label_set_id`, `label_content_hash`, `recomputed_label_content_hash`;
  - human-label summary from the claim-level label set: `label_origin`, `annotator_count`, `annotation_isolation_attested`, `percent_agreement`, `cohen_kappa` (nullable), `cohen_kappa_status` (Corrected (14.F1)), `disagreement_count`, `resolution_method`, `resolution_ref`, `excluded_unclear_count`, and derived `GOOD`/`BAD`/`EXCLUDED_UNCLEAR` answer counts; raw per-claim labels and final per-claim labels are verified in the label payload;
  - `study_registered_before_results`, `study_planned_answer_count`, `earlier_attempt_count`, `prior_tested_manifest_hashes`, `item_set_had_prior_results`, and exposure rows;
  - `tuning_content_hashes`, `tuning_disjoint`, including item-set hashes;
  - `model_binding_kind`, `model_binding_reference`;
  - `confidence_level` (must equal `0.95`), counts, denominators, lower and upper bounds, limits, outcome counts by label, `unresolved_judge_error_count` (must be `0`), `resolved_judge_error_count`, `real_bad_answer_count`, `planted_bad_answer_count`, `synthetic_bad_answer_count` (Corrected (14.F4)), `abstention_count`, `unreadable_reply_count`, `ambiguous_answer_count`, `ambiguous_verdict_count` and `sample_answer_count` as stored in section 3;
  - `valid_from`, `valid_until`;
  - `content_hash`, `recomputed_content_hash`, and `is_current_tip` (computed by the scoped resolver; the pure function rechecks the passed flag and identity fields).
- Owner-approved policy values passed explicitly, not hidden defaults: `confidence_level = 0.95` (D1), risk-specific false-accept/false-reject limits, minimum zero-error denominators derived from section 5.6, annotator minimum `2` with no minimum agreement value (D2), maximum validity `180 days` (D3), allowed model binding kinds (D4), provenance-attestation acceptance with documented limitation (D6), and E1/E2/E3/E7/E8 eligibility rules. Approved requirement-4 limits are fixed `0.05/0.10/0.15` false accept by HIGH/MEDIUM/LOW and `0.15` false reject.

### 6.2 Pure decision output

```
JudgeValidationDecision(
  validated: bool,
  reason_code: str,                 # closed reason-code enum
  record_id: str | None,
  record_content_hash: str | None,
  manifest_hash: str,
  metric_name: str,
  risk_level: str,
)
```

On success include `record_id` and `record_content_hash`. Future 4.0.0 decision evidence must copy both, not only the bool, so a past release decision keeps the exact record it used even after a later correction, revocation or expiry (requirement 8).

### 6.3 Order of checks and reason codes

First failing check returns `validated = False` with its reason code. The order is deterministic and fail-closed; a later check never overrides an earlier failure.

| Order | Check | Failure reason code |
|---:|---|---|
| 1 | Strict request typing: exact hex/hash shape, non-empty metric, known risk, explicit tenant scope or unowned, timezone-aware `now`. | `REQUEST_INVALID` |
| 2 | Manifest must exist in the authoritative manifest store; canonical payload hash must equal declared hash; manifest metric must equal requested metric. | `MANIFEST_MISSING`, `MANIFEST_HASH_MISMATCH`, `MANIFEST_METRIC_MISMATCH` |
| 3 | Model binding must be `IMMUTABLE_MODEL_ID`, `PINNED_PROVIDER_REVISION` or `LOCAL_WEIGHTS_DIGEST` with a non-empty matching reference (local weights require a 64-hex digest); `MUTABLE_ALIAS` and an open-weight third-party host without a documented fixed revision fail. | `MODEL_BINDING_UNPINNED` |
| 4 | A candidate record must exist in the requested tenant scope (the scoped resolver returns none for missing/other-tenant records). If a record view is supplied, its tenant must equal the request scope with NULL meaning unowned only. | `RECORD_MISSING`, `RECORD_TENANT_MISMATCH` |
| 5 | Recompute canonical record content hash; it must equal stored `content_hash`; recomputed canonical item-set hash must equal `item_set_content_hash`; canonical label payload hash must equal label hash when a label set is referenced; recomputed risk-assignment hash must equal `risk_assignment_content_hash` (Corrected (14.F2)). | `RECORD_CONTENT_HASH_MISMATCH`, `ITEM_SET_HASH_MISMATCH`, `RECORD_LABEL_SET_HASH_MISMATCH`, `RISK_ASSIGNMENT_HASH_MISMATCH` |
| 6 | Record manifest hash, metric and risk stratum must exactly equal the request. | `RECORD_IDENTITY_MISMATCH` |
| 7 | Record must be the current tip; a historical superseded row cannot validate new decisions. | `RECORD_SUPERSEDED` |
| 8 | Record status/type terminal states: revoked, pilot, rejected and inconclusive all fail closed. Unknown status/type combinations fail closed. | `RECORD_REVOKED`, `PILOT_REJECTED`, `PILOT_INCONCLUSIVE`, `RECORD_REJECTED`, `RECORD_INCONCLUSIVE`, `RECORD_INVALID` |
| 9 | For a `VALIDATED` record, study and item-set evidence must verify: a pre-registered study existed before results with matching identity/item-set hash/limits/planned size; no unresolved `ERROR`; item set uses each source document at most once; optional dataset provenance hash matches when present; no prior results exposure on this item set by another study (`item_set_had_prior_results = FALSE`; the other risk levels of the same registered study do not count, Corrected (14.F3)); `earlier_attempt_count` and prior tested manifest list match stored registrations/exposures; item-set hash and prior tested manifests do not overlap tuning content hashes. | `STUDY_REGISTRATION_INVALID`, `ITEM_SET_HASH_MISMATCH`, `PROVENANCE_HASH_MISMATCH`, `PRIOR_ITEM_SET_EXPOSURE`, `TUNING_OVERLAP` |
| 10 | For a `VALIDATED` record, linked claim-level human label evidence must verify: label set exists for the same tenant; every item and claim has raw annotator labels and a resolved final label in `supported`/`contradicted`/`not_mentioned`/`unclear`; answer roll-up is exactly `GOOD` iff all `supported`, `BAD` iff any `contradicted` or `not_mentioned`, otherwise `EXCLUDED_UNCLEAR`; `annotator_count >= 2`; isolation attested; percentage agreement is a recorded finite value and Cohen's kappa is recorded with its status, finite when `DEFINED` and null when `UNDEFINED_EXPECTED_AGREEMENT_ONE`, which is not a failure (Corrected (14.F1)), with no minimum threshold; every disagreement has a recorded human resolution; excluded answers are counted separately; human-only origin. | `LABEL_EVIDENCE_INVALID` |
| 11 | Stored statistics must be internally consistent and eligible: `sample_answer_count = bad + good + excluded_unclear`; counts in range; stored confidence equals `0.95`; stored limits equal approved risk limits; stored lower and upper bounds equal Wilson bounds from counts with `C = 0.95` passed explicitly; primary FA, sensitivity FA and FR classifications are computed per E1; all three must be `PASS` and all denominators meet section 5.6 minima; FR counts every non-`ACCEPT` good answer per E2; primary FA uses all bad answers and sensitivity FA excludes bad `UNREADABLE`/reserved `ABSTAIN` per E3; a record whose bad answers are only `PLANTED_ERROR` cannot be `VALIDATED` per E8, and under the fail-closed reading of 14.F4 neither can a record without any `REAL_AGENT_OUTPUT` bad answer; every category count and outcome breakdown is stored and accounted for. | `RECORD_STATISTICS_INCONSISTENT`, `PLANTED_ONLY_BAD_ANSWERS`, `RECORD_INELIGIBLE` |
| 12 | Validity window: half-open `[valid_from, valid_until)`. `valid_until` must be present, later than `valid_from`, and no later than `valid_from + 180 days` (D3); `now < valid_from` fails as not yet valid; `now >= valid_until` fails as expired. | `VALIDITY_PERIOD_INVALID`, `RECORD_NOT_YET_VALID`, `RECORD_EXPIRED` |
| 13 | All checks passed: return `validated = True` with `reason_code = VALIDATED` and exact record id/content hash. | `VALIDATED` |

The closed reason-code vocabulary for this plan is: `VALIDATED`, `REQUEST_INVALID`, `MANIFEST_MISSING`, `MANIFEST_HASH_MISMATCH`, `MANIFEST_METRIC_MISMATCH`, `MODEL_BINDING_UNPINNED`, `RECORD_MISSING`, `RECORD_TENANT_MISMATCH`, `RECORD_CONTENT_HASH_MISMATCH`, `ITEM_SET_HASH_MISMATCH`, `RECORD_LABEL_SET_HASH_MISMATCH`, `RISK_ASSIGNMENT_HASH_MISMATCH` (Corrected (14.F2)), `RECORD_IDENTITY_MISMATCH`, `RECORD_SUPERSEDED`, `RECORD_REVOKED`, `PILOT_REJECTED`, `PILOT_INCONCLUSIVE`, `RECORD_REJECTED`, `RECORD_INCONCLUSIVE`, `RECORD_INVALID`, `STUDY_REGISTRATION_INVALID`, `PROVENANCE_HASH_MISMATCH`, `PRIOR_ITEM_SET_EXPOSURE`, `TUNING_OVERLAP`, `LABEL_EVIDENCE_INVALID`, `RECORD_STATISTICS_INCONSISTENT`, `PLANTED_ONLY_BAD_ANSWERS`, `RECORD_INELIGIBLE`, `VALIDITY_PERIOD_INVALID`, `RECORD_NOT_YET_VALID`, `RECORD_EXPIRED`. Any future code addition is a reviewable contract change, not an ad hoc string.

Ordering note: `RECORD_REVOKED` is checked before linked evidence; an expired record still fails even if it previously validated. Every failure returns `validated = False`; there is no path where missing, expired, revoked, superseded, tenant-mismatched, identity-mismatched or hash-mismatched evidence yields true.

---

## 7. How pilot files become a registry record

### 7.1 Validation package format (proposed, strict; Amended (13.D1)–(13.D6), (13.E1)–(13.E10))

A validation package is a strict, versioned, canonical bundle plus a pre-registered study. Unknown/extra fields are rejected; values are normalized before hashing. The writer is a separate operator-only console script (D5) with no API, worker or background job.

1. `study_registration.json` (`schema_version = "judge-validation-registration/1"`), submitted **before any judge results exist** (E7):
   - `study_kind`: `PILOT` or `CONFIRMATORY`;
   - exact identity: `manifest_hash`, `metric_name`; one registration may cover all three risk levels (Corrected (14.F3));
   - `item_set_content_hash` (canonical hash defined in section 3.1);
   - `risk_assignment` with a level for every item and its `risk_assignment_content_hash`, fixed at registration (Corrected (14.F2));
   - `planned_answer_count`, `confidence_level = 0.95` (D1), false-accept limits per level and the false-reject limit;
   - `model_binding_kind`, `model_binding_reference` (including a 64-hex local-weights digest for `LOCAL_WEIGHTS_DIGEST`; open-weight on a third-party host without a documented fixed revision is `MUTABLE_ALIAS`);
   - explicit tuning content-hash list (datasets and item sets) plus an operator provenance attestation accepted for now with documented limitation (D6);
   - no secret material, no credentials, no provider key.
   - Registration writes the immutable `judge_validation_studies` row; it remains visible even if abandoned and never stores judge results (E7).
2. `items.json` (`schema_version = "validation-item-set/1"`):
   - one validation item per question + source document + answer + claims (E6), with `item_id`, `question`, `source_document` (`document_id`, `content_hash`, `text`), `answer`, `answer_origin` (`REAL_AGENT_OUTPUT`, `PLANTED_ERROR` or `SYNTHETIC_NO_PLANTED_ERROR`, Corrected (14.F4)), and per-item `claims` (`claim_id`, `text`); `answer_origin` and the risk level are never part of any annotator view or judge prompt (Corrected (14.F4));
   - the canonical hash over sorted items/claims must equal the registered `item_set_content_hash`;
   - each source document content hash may appear at most once in the set; creation is refused on any duplicate source document (E6).
   - Optional `dataset_version_id` for provenance only; it is never required and does not replace `item_set_content_hash` (E6).
3. `labels.json` (`schema_version = "validation-labels/1"`, canonical claim-level human annotation evidence):
   - one entry for every item and claim in `items.json`;
   - `label_origin = "human"`, `annotator_count >= 2`, `annotation_isolation_attested = true` (blind to judge and each other), each human annotator's raw label in `supported`/`contradicted`/`not_mentioned`/`unclear`, final resolved claim label, per-claim disagreement flag, `percent_agreement`, `cohen_kappa` with `cohen_kappa_status` (nullable kappa, Corrected (14.F1)), and `resolution_method` (`NOT_NEEDED`/`DISCUSSION`/`ADJUDICATION`) plus resolver reference wherever there is disagreement (D2, E5);
   - derived answer label exactly: `GOOD` only if all final claim labels are `supported`; `BAD` if any is `contradicted` or `not_mentioned`; otherwise `EXCLUDED_UNCLEAR` (E5);
   - rejected if resolution is missing for any disagreement, ids are missing/duplicated, labels are model/generator/judge-derived, annotator count is below 2, isolation attestation is absent/false, or percentage agreement or the kappa status is absent; an undefined kappa with status `UNDEFINED_EXPECTED_AGREEMENT_ONE` is accepted (Corrected (14.F1); no minimum agreement threshold is applied, D2).
4. `judge_outputs.json` (canonical per-answer judge evidence):
   - exactly one record for each item id in `items.json`, with raw reply or explicit call-attempt/error record; no item omitted;
   - for each final reply, the writer parses through the live accepted `ClaimSupportJudge` strict parser (`src/ai_eval_platform/evaluation/engines/claim_support_judge.py:409-477`, `ClaimSupportJudgeError` at `:109-121`) and accepted verdict vocabulary (`SUPPORTED`, `CONTRADICTED`, `NOT_SUPPORTED`, `AMBIGUOUS` at `:93-97`; parser check at `:459-463`);
   - malformed/unreadable/schema-invalid replies are `UNREADABLE`; `ERROR` (transport failure, timeout, rate limit) is not a judge result, an unresolved `ERROR` makes the study incomplete and blocks record creation, and missing calls are completed under the same manifest (E4);
   - `ABSTAIN` is retained only as a reserved registry/package value; the live `claim_support` engine has no abstention output and never emits it, and a reply with that string is rejected as `UNREADABLE` (E9);
   - all outcomes remain recorded exactly as section 5.2, never dropped; bad-answer origin `REAL_AGENT_OUTPUT`, `PLANTED_ERROR` or `SYNTHETIC_NO_PLANTED_ERROR` is stored per item (E8, Corrected (14.F4)).

### 7.2 Conversion steps (Amended (13.E1)–(13.E10))

1. **Pre-register the study before results.** Parse `study_registration.json` strictly and reject unknown/invalid fields or bad hashes. Verify the item set is canonical and its source documents unique, compute `item_set_content_hash`, load the evaluator manifest and verify payload hash/metric (`evaluation/manifest.py:133-151`; `storage/repositories.py:4444-4508`). Under a tenant-scoped lock compute `attempt_ordinal`/`earlier_attempt_count` and insert `judge_validation_studies`; this is the only registration path and it stores no judge results (E7). Registering a second manifest or repeating a study on the same item set is allowed to be recorded but makes the item set tuning data for every later judge version.
2. **Record results exposure and enforce completeness.** On results import, verify the pre-registered study matches exact identity, item-set hash, limits, planned size and `confidence_level = 0.95`. Record every manifest already tested on the item set and append an exposure row for this study/manifest/output hash (`judge_validation_item_set_exposures`). If any item has an unresolved `ERROR`, persist/keep the incomplete exposure/study visible and refuse record creation; missing calls are completed and re-imported under the same manifest and study until `unresolved_judge_error_count = 0` (E4). Once any results were seen on an item set, mark that item set as tuning data for every later judge version (E7).
3. **Verify human ground truth.** Verify every item/claim has human labels, at least two independent annotators, isolation attestation, percentage agreement and Cohen's kappa (no minimum threshold), complete recorded resolutions for every disagreement, and no forbidden source field. Derive answer labels per E5, including `EXCLUDED_UNCLEAR`; refuse the package if anything is missing or non-human; never infer a label from `expected_answer` (`storage/models.py:630-644`).
4. **Verify identity, model binding, provenance and planted-error limits.** Require an allowed model binding (`IMMUTABLE_MODEL_ID`, `PINNED_PROVIDER_REVISION`, or `LOCAL_WEIGHTS_DIGEST`; `MUTABLE_ALIAS` and unpinned open-weight third-party hosting fail validation; D4). Verify tuning content hashes are explicit and disjoint from this `item_set_content_hash` and every prior tested manifest/item-set exposure; a confirmatory study with prior results on the item set cannot be `VALIDATED` (E7). Record the accepted provenance attestation and its limitation (D6). Store `real_bad_answer_count`, `planted_bad_answer_count` and `synthetic_bad_answer_count`; a record based only on planted errors is never `VALIDATED` (E8), and under the fail-closed reading of 14.F4 a record without any real agent bad answer is never `VALIDATED`.
5. **Derive judge outcomes and counts.** Pair each item's resolved human label (`GOOD`/`BAD`/`EXCLUDED_UNCLEAR`) with the final parsed judge outcome from `judge_outputs.json`. `ACCEPT` only if every claim is `SUPPORTED`; any `CONTRADICTED`/`NOT_SUPPORTED` is `REJECT`; no reject plus at least one `AMBIGUOUS` is `AMBIGUOUS`; parser/schema failure is `UNREADABLE`; reserved `ABSTAIN` is stored separately only if a future accepted judge emits it. Compute `D_FA_all`, `D_FA_sens`, `FA`, `D_FR`, `FR`, `excluded_unclear_count`, outcome counts by label, intervals and lower/upper bounds with explicit `C = 0.95` and approved limits. Never trust submitted summary counts instead of recomputing. Check `sample_answer_count = bad + good + excluded_unclear` (E5).
6. **Derive record status.** Classify each of the three rates as `PASS` (`upper <= limit`), `BREACH` (`lower > limit`) or `UNDECIDED`; any `BREACH` makes a pilot `PILOT_REJECTED` or confirmatory record `REJECTED`. For `PILOT`, every non-breach result is `PILOT_INCONCLUSIVE` and never `VALIDATED`. For `CONFIRMATORY`, all three `PASS` plus denominator minima and every other eligibility check produce `VALIDATED`; everything else is `INCONCLUSIVE` (E1). Planted-only bad answers yield `INCONCLUSIVE` unless a rate breaches, in which case `REJECTED`, and the record stores `PLANTED_ONLY_BAD_ANSWERS` in `eligibility_findings` to state why (E8).
7. **Persist immutably and idempotently through the operator console script.** In one tenant scope, insert the verified item set (if not already present), the verified claim-level `judge_validation_label_sets` row (or return an identical existing row), and append one `judge_validation_records` row with `prior_record_id` equal to the current tip for that scope/identity if one exists. Use content hashes and conflict refusal; exact replay returns the same record, while different content under the same deterministic id or an illegal transition is refused. Only the separate operator-only console script writes records (D5); no API route, worker or background job is added (`CLAUDE.md`).
8. **Audit and preserve past decisions.** Every record retains its item set, claim-level label set, evidence payload, source hashes, counts for both FA calculations and FR, lower/upper bounds, limits, explicit confidence 0.95, outcome breakdown by label, annotator/agreement/resolution summary, tuning hashes, prior tested manifests, earlier attempt count, planted/real bad-answer counts, model binding and prior link. Later revocation/correction/revalidation appends a row; an earlier decision citing the old record id/content hash keeps that proof.

### 7.3 Statuses a pilot can reach (Amended (13.E1), (13.E8), (13.E9))

- Stored: `PILOT_REJECTED` or `PILOT_INCONCLUSIVE` only. Effective resolution: not validated with reason `PILOT_REJECTED` / `PILOT_INCONCLUSIVE` (never `EFFECTIVE_VALIDATED`).
- A correction of a pilot stays in the pilot class and can only produce a pilot status; it cannot become `VALIDATED`.
- A revocation appended to a pilot chain can produce `REVOKED` (then not validated).
- A new confirmatory `VALIDATION` record with fresh, disjoint human evidence and no prior results exposure on its item set may follow a pilot; the pilot row itself remains immutable and never becomes validation evidence.
- Pilot records have no expiry interval; they are never trusted and therefore need no `valid_until`. Any numerical `PASS` in a pilot changes only its displayed counts, not eligibility to validate. `EXCLUDED_UNCLEAR`, planted-only bad errors and reserved `ABSTAIN` are counted and shown but never make a pilot validated.
- If the current tip is already confirmatory (`VALIDATED`/`REJECTED`/`INCONCLUSIVE` or effective `EXPIRED`), a new pilot cannot supersede it; the append is refused by the transition rule.

---

## 8. Tests to write first

These are proposed tests for later implementation slices; none was created or run in this plan. **Amended (13.D1)–(13.D6), (13.E1)–(13.E10)** Write them failing first, then implement only enough to pass. Stateful PostgreSQL trigger tests require `DATABASE_URL` and are skipped when it is absent; CI fails on skips, per `CLAUDE.md`. SQLite tests do not execute PL/pgSQL triggers and must not be treated as proof of trigger behavior.

### 8.1 Pure tests (no database)

1. **`tests/validation/test_statistics_limits.py`**
   - Wilson formula matches existing `statistics.confidence.wilson_interval` for representative counts and clamping edge cases (`k=0`, `k=n`, `n=1`, p near endpoints). Registry calls pass `C = 0.95` explicitly (D1); no hidden default.
   - Uses interval ends, never point estimate; exact equality at limit passes (`upper <= limit`); no rounding before comparison. Per-rate classification is `PASS` when `upper <= limit`, `BREACH` when `lower > limit`, otherwise `UNDECIDED`; zero errors on small `n` is `UNDECIDED`, never rejected (E1).
   - Minimum zero-error denominators at `C = 0.95` are exactly 73 HIGH false accept, 35 MEDIUM, 22 LOW, and 22 false reject; `n_min - 1` upper bounds exceed limits; formula ceiling and raw values match section 5.6. Both FA denominators and the FR denominator must independently meet the corresponding minimum (E3).
   - Zero denominator yields undefined/ineligible, never pass; changing confidence changes the computed interval but the registry requires 0.95.
   - Section 5.7 examples produce the stated statuses: HIGH/MEDIUM `INCONCLUSIVE`; LOW eligible for `VALIDATED` at the rate stage; calculated HIGH `FA=17`, MEDIUM `FA=16`, LOW `FA=25` examples each `REJECTED` by `lower > limit`.
   - E3 sensitivity example: bad answers containing `UNREADABLE` or reserved `ABSTAIN` make primary FA denominator differ from sensitivity FA denominator; both must pass and a breach in either rejects. E2 example: good answer with `REJECT`, `AMBIGUOUS`, reserved `ABSTAIN` or `UNREADABLE` counts in FR numerator.
   - E8 example: all bad answers `PLANTED_ERROR` cannot yield `VALIDATED`; it yields `INCONCLUSIVE`, or `REJECTED` on a breach. D3 example: requested validity over 180 days is invalid, and expiry at exactly `valid_until` is expired.
2. **`tests/validation/test_answer_outcomes.py`**
   - One test per answer-level outcome rule: `ACCEPT`, `REJECT`, `AMBIGUOUS`, `ABSTAIN` (reserved), `UNREADABLE`; `ERROR` is tested as not a judge result (E4).
   - `ACCEPT` only when every claim is `SUPPORTED`; mixed `AMBIGUOUS` + `NOT_SUPPORTED`/`CONTRADICTED` is `REJECT` and still increments `ambiguous_verdict_count`; missing verdict for a claim is `UNREADABLE`; live parser rejects an abstention string (`claim_support_judge.py:459-463`) and never emits `ABSTAIN` (`:93-97`).
   - Every `GOOD`/`BAD` answer stays in the appropriate denominator; `ERROR` unresolved makes the study incomplete and blocks record creation; `EXCLUDED_UNCLEAR` is counted/shown and in neither denominator; counts satisfy `sample_answer_count = bad + good + excluded_unclear` (E4, E5).
   - FA counts only human-`BAD` + `ACCEPT`; FR counts every human-`GOOD` answer not `ACCEPT` (`REJECT`, `AMBIGUOUS`, reserved `ABSTAIN`, `UNREADABLE`) (E2); outcome categories are stored separately; claims of one answer count once.
   - Unit justification regression: multi-claim answers contribute one denominator observation, not one per claim.
3. **`tests/validation/test_label_provenance.py`**
   - Accepts strictly typed claim-level human label evidence with at least two annotators, blind-isolation attestation, percentage agreement, Cohen's kappa (no minimum threshold, D2), resolved disagreement (`DISCUSSION`/`ADJUDICATION` plus reference), and final per-claim labels `supported`/`contradicted`/`not_mentioned`/`unclear` (E5).
   - Rejects missing/extra item or claim ids, model labels, generator-intended answers, judge-output-derived labels, unresolved disagreement, annotator count below 2, missing isolation attestation, missing percentage agreement or kappa status (an undefined kappa is accepted, Corrected (14.F1)), invalid resolution method, and wrong answer roll-up.
   - Verifies E5 roll-up: all `supported` → `GOOD`; any `contradicted`/`not_mentioned` → `BAD`; otherwise `EXCLUDED_UNCLEAR`.
   - Verifies canonical item-set hash binds question, source document, answer, origin and claims; duplicate source-document content hash in one set is refused; optional `dataset_version_id` is provenance only and never required (E6).
   - Rejects tuning hash overlap (including item-set hashes), missing/duplicate tuning hashes, prior item-set results exposure, `MUTABLE_ALIAS`, unpinned open-weight third-party host, and uses allowed `LOCAL_WEIGHTS_DIGEST` with 64-hex digest (E7, D4). Provenance attestation is accepted and recorded with its limitation (D6).
   - Hashes are canonical and deterministic; changing any item, label, annotation, resolution or hash changes identity/hash.
4. **`tests/validation/test_pure_derivation.py`**
   - Each ordered check in section 6.3 has a failing test and its exact reason code, including new item-set hash, study registration, prior exposure, planted-only and validity-period codes.
   - Missing manifest, manifest hash mismatch, metric mismatch, mutable alias/unpinned open-weight host/missing reference, missing record, cross-tenant/unowned mismatch, record content hash mismatch, item-set hash mismatch, label-set hash mismatch, record identity mismatch, superseded row, revoked, pilot-rejected/inconclusive, confirmatory rejected/inconclusive, label/dataset mismatch, prior exposure, tuning overlap, planted-only bad answers, inconsistent statistics, invalid validity period, not-yet-valid and expired all return `validated=False`.
   - Exact validity boundary: `now == valid_from` is valid start; `now == valid_until` is expired; one microsecond before `valid_until` is valid; `valid_until > valid_from + 180 days` is invalid (D3).
   - Only the complete valid path returns true with exact `record_id` and `record_content_hash`.
   - Pure function has no clock/DB/file access: tests pass explicit `now` and canonical primitive views only.
   - Past-decision proof test: decision capturing old record id/hash still identifies that record after a later append; later revocation/correction does not mutate old proof.
5. **`tests/validation/test_pilot_package.py`**
   - Strict package parser rejects unknown fields, bad hashes, missing files, duplicate ids, duplicate source documents, incomplete items/labels and missing pre-registration (E6, E7).
   - Recomputes both FA calculations, FR and bounds from raw per-answer outputs; rejects inconsistent summary counts; respects E2 non-ACCEPT FR counting, E3 sensitivity denominator, E5 excluded unclear, E8 planted-origin counts.
   - Judge outputs are parsed with the live `ClaimSupportJudge` strict parser (`claim_support_judge.py:409-477`) and verdict vocabulary (`:93-97`); `ABSTAIN` is reserved and never emitted by the live judge (`:459-463`); `ERROR` unresolved blocks record creation, resolved calls under the same manifest are recorded (E4, E9).
   - A poor pilot with a lower-bound `BREACH` reaches `PILOT_REJECTED`; otherwise only `PILOT_INCONCLUSIVE`, never `VALIDATED`; correction of pilot stays pilot class.
   - A pilot import cannot supersede a confirmatory tip; a fresh confirmatory validation with disjoint evidence and no prior item-set exposure can follow a pilot.
   - Confirmatory package reaches `VALIDATED` only after every eligibility check; LOW example with all checks passes; planted-only, mutable alias, prior exposure, missing evidence or expired validity does not.
   - The writer path is the separate operator-only console script only; no API/worker/background path exists (D5).

### 8.2 Storage, migration and trigger tests

6. **`tests/storage/test_judge_validation_registry_repository.py`**
   - ORM models/tables match SQL definitions (SQLite metadata parity) for item sets, claim-level label sets, pre-registered studies, exposures and records.
   - Repository exposes create/get/list-current/tip helpers and no update/delete; conflicting content for same id refused; exact replay returns identical row.
   - Tenant scoping: tenant A cannot read/append tenant B's chain; unowned rows require explicit unowned path; parent trigger/repository refuses tenant mismatch; cross-tenant supersession refused.
   - One root and one successor per scope/identity chain; linear tip resolution independent of timestamps; revocation/correction append new rows and keep old rows.
   - Item-set canonical hash recomputed and verified; duplicate source-document content hash refused at creation; optional provenance dataset tenant/hash verified when present (E6).
   - Human label constraints enforce per-claim labels, annotator count >=2, isolation attestation, percentage agreement and nullable Cohen's kappa with status (Corrected (14.F1)), disagreement resolution, derived `GOOD`/`BAD`/`EXCLUDED_UNCLEAR`, and `sample_answer_count = bad + good + excluded_unclear` (E5, D2).
   - Studies must exist before exposures/results; abandoned study stays visible; every manifest tested on an item set is retained; `attempt_ordinal`/`earlier_attempt_count` enforced; item-set prior results exposure prevents `VALIDATED`; tuning overlap including item-set hashes refused (E7).
   - Records store both FA denominators, resolved/unresolved ERROR counts, planted/real bad counts, explicit confidence 0.95, allowed model binding kinds including local digest, and `valid_until <= valid_from + 180 days`; validation refuses unresolved ERROR, planted-only validation and invalid validity period (D1–D4, E1–E8).
7. **`tests/migrations/test_judge_validation_registry_migration.py`**
   - Migration is present with version at least `0022` and after reserved `0021` (E10); filename, checksum and expected objects match `expectations.json` (inspect `tests/migrations/test_statistical_gate_evidence_migration.py` pattern).
   - SQL declares all five tables, checks, unique/partial indexes, append-only triggers, tenant parent triggers, lineage/transition trigger, source-document uniqueness and validity-period check; no existing table altered.
   - Migration discovery/runner tests cover the new file; SQL script rejects malformed migration as existing runner tests do.
8. **`tests/integration/test_judge_validation_registry_postgres.py`** (requires `DATABASE_URL`; otherwise skips, so run it in CI with PostgreSQL)
   - Apply migrations `0000`–new through the runner on disposable PostgreSQL (after `0021` exists).
   - UPDATE/DELETE on item sets, label sets, studies, exposures and records raises append-only exception.
   - Cross-tenant/unowned item-set/study/label-set parent is refused by triggers; duplicate source document and invalid validity period are refused.
   - Cross-tenant/wrong-identity/branching lineage insert is refused; illegal status transition is refused; allowed transition inserts succeed.
   - Exposure cannot be inserted before its study registration; unresolved ERROR exposure stays visible while record creation is refused; prior exposure blocks later validation.
   - Content-hash/tenant scope verification on real PostgreSQL; rollback leaves no partial rows on refusal.

### 8.3 Regression and boundary tests (must pass before and after)

9. **Decision-semantics boundary test (new or extended existing policy tests, e.g. `tests/policy/test_registry_boundary.py`)**
   - `SUPPORTED_DECISION_SEMANTICS_VERSIONS` still includes only 1.0.0/2.0.0/3.0.0; `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` still `{2.0.0, 3.0.0}`; `decision_semantics_version_for` still returns only 2.0.0 or 3.0.0; no 4.0.0 catalog exists.
   - Phase 3 modules do not change release/policy output: no runtime import of the registry from API/worker/release/policy in Phase 3 (or if a module is placed in `validation` only, import isolation test); existing 2.0.0/3.0.0 decision tests and golden files unchanged.
   - Import check includes any new package module in the built wheel (see `tools.packaging.import_check`).

### 8.4 Verification commands (to run in later implementation slices, not now)

- Targeted pure tests: `python -m pytest -q tests/validation/test_statistics_limits.py tests/validation/test_answer_outcomes.py tests/validation/test_label_provenance.py tests/validation/test_pure_derivation.py tests/validation/test_pilot_package.py --tb=short -rs`
- Targeted storage/migration tests on SQLite: `python -m pytest -q tests/storage/test_judge_validation_registry_repository.py tests/migrations/test_judge_validation_registry_migration.py --tb=short -rs`
- PostgreSQL integration (requires safely provided `DATABASE_URL`; never echo secrets): `python -m pytest -q tests/integration/test_judge_validation_registry_postgres.py --tb=short -rs`
- Full suite: `python -m pytest -q --tb=short -rs`
- Wheel import check: `python -m tools.packaging.import_check`
- Pending schema check (requires `DATABASE_URL`): `ai-eval-platform-migrate --check`

No command in this subsection was executed for this plan. All planned test outcomes are **NOT VERIFIED**.

---

## 9. Small slices (files, verification commands, dependencies)

Slices are ordered so each has a failing test first and does not wire anything into 2.0.0/3.0.0. Paths are proposed; no source or test file is created by this plan. Slices 1–3 are pure and can start now; Slice 4 waits for migration `0021` (Amended (13.E10)). Every slice is **NOT VERIFIED** until implemented and run.

### Slice 1 — Pure rate and answer-outcome rules

- **Files:** new `src/ai_eval_platform/validation/__init__.py`, `validation/rates.py`, `validation/judge_outcomes.py`; new `tests/validation/test_statistics_limits.py`, `tests/validation/test_answer_outcomes.py`. No existing runtime file changed.
- **Dependencies:** D1 (`C = 0.95` explicit) and E1/E2/E3/E4 outcome/rate/trichotomy rules; pure and can start now. Reuse/parity with `statistics/confidence.py:43-84`; no change to that module.
- **Verification commands:**
  - `python -m pytest -q tests/validation/test_statistics_limits.py tests/validation/test_answer_outcomes.py --tb=short -rs`
  - `python -m pytest -q tests/statistics tests/cases --tb=short -rs` (regression of existing statistics and case functions)

### Slice 2 — Human-label/item-set/provenance validation and package builder

- **Files:** new `src/ai_eval_platform/validation/labels.py`, `src/ai_eval_platform/validation/item_set.py`, `src/ai_eval_platform/validation/pilot.py`; new `tests/validation/test_label_provenance.py`, `tests/validation/test_pilot_package.py`.
- **Dependencies:** Slice 1; D2/D4/D6 and E5/E6/E7/E8; live accepted `claim_support_judge` strict parser/verdict contract (`src/ai_eval_platform/evaluation/engines/claim_support_judge.py:93-97`, `:409-477`, `:459-463`). Pure and can start now; no adapter is faked and the engine itself is unchanged.
- **Verification commands:**
  - `python -m pytest -q tests/validation/test_label_provenance.py tests/validation/test_pilot_package.py --tb=short -rs`
  - `python -m pytest -q tests/datasets tests/cases --tb=short -rs`

### Slice 3 — Pure `judge_validated` derivation and status precedence

- **Files:** new `src/ai_eval_platform/validation/derivation.py`; new `tests/validation/test_pure_derivation.py`. No database/release/policy import.
- **Dependencies:** Slices 1–2; D1–D6 and E1–E9 passed explicitly as parameters/inputs (confidence 0.95, annotator >=2, 180-day maximum, binding kinds, provenance attestation, trichotomy, non-ACCEPT FR, both FA denominators, unresolved ERROR, excluded unclear, pre-registration/exposure/planted rules). No hidden defaults. Pure and can start now.
- **Verification commands:**
  - `python -m pytest -q tests/validation/test_pure_derivation.py --tb=short -rs`
  - `python -m pytest -q tests/validation --tb=short -rs`

### Slice 4 — Immutable storage models, repositories and migration `0022` or later

- **Files:** modify `src/ai_eval_platform/storage/models.py` and `src/ai_eval_platform/storage/repositories.py` (new models/repos for item sets, label sets, studies, exposures and records only, existing models unchanged); add `src/ai_eval_platform/migrations/0022_judge_validation_registry.sql` (or next free ≥0022 after `0021` exists) and its `src/ai_eval_platform/migrations/expectations.json` entry; new `tests/storage/test_judge_validation_registry_repository.py`, `tests/migrations/test_judge_validation_registry_migration.py`, `tests/integration/test_judge_validation_registry_postgres.py`.
- **Dependencies:** **blocking:** migration `0021` must exist in the live packaged chain before adding `0022` (requirement 10, E10). Slices 1–3 for deterministic id/hash/evidence validation helpers; approved data model, tenant, immutability and indexes. No existing table altered.
- **Verification commands (SQLite first; PostgreSQL requires safely provided `DATABASE_URL` and never prints secrets):**
  - `python -m pytest -q tests/storage/test_judge_validation_registry_repository.py tests/migrations/test_judge_validation_registry_migration.py --tb=short -rs`
  - `python -m pytest -q tests/integration/test_judge_validation_registry_postgres.py --tb=short -rs`
  - `ai-eval-platform-migrate --check`

### Slice 5 — Operator-only validation console script

- **Files:** new `src/ai_eval_platform/validation/importer.py` (or `writer.py`) for study registration/package verification/item-set and label-set storage/record append; add `src/ai_eval_platform/entrypoints/validation_admin.py` and its packaging console-script entry point per D5; extend `tests/validation/test_pilot_package.py` and storage integration tests. No API route, worker or background thread.
- **Dependencies:** Slices 2–4; D5 requires the separate operator-only console script (no API/worker/background job); live `ClaimSupportJudge` strict parser for raw judge-output parsing; explicit tenant scope from the item set/study; fixed values `C = 0.95`, 180-day maximum, annotator >=2 and approved risk limits.
- **Verification commands:**
  - `python -m pytest -q tests/validation/test_pilot_package.py tests/storage/test_judge_validation_registry_repository.py --tb=short -rs`
  - `python -m pytest -q tests/integration/test_judge_validation_registry_postgres.py --tb=short -rs`

### Slice 6 — Boundary, packaging and documentation verification

- **Files:** new `tests/policy/test_registry_boundary.py` (or extension of existing policy boundary test); new `docs/cases/judge_validation_registry.md` documenting implemented contract (no code comments); packaging/config entry point for the D5 console script from Slice 5. No changes to `policy/`, `release/`, `api/`, `worker/`, or `cases/outcomes.py`.
- **Dependencies:** Slices 1–5; D1–D6/E1–E10 incorporated; PostgreSQL CI environment for stateful tests.
- **Verification commands:**
  - `python -m pytest -q --tb=short -rs`
  - `python -m tools.packaging.import_check`
  - `ai-eval-platform-migrate --check`

A slice may be deferred only by reporting it as **BLOCKED** with the exact unmet dependency; it must not be replaced by a fake parser, placeholder table, skipped test, or weakened assertion.

---

## 10. Risks and out of scope (Amended (13.D1)–(13.D6), (13.E1)–(13.E10))

### Risks and mitigations

1. **Mutable provider aliases silently change the served model.** The manifest records only `model_id`/`provider_host` strings (`evaluation/manifest.py:46-47`, `:113-119`). D4 decides the mitigation: only `IMMUTABLE_MODEL_ID`, `PINNED_PROVIDER_REVISION`, or `LOCAL_WEIGHTS_DIGEST` may reach `VALIDATED`; `MUTABLE_ALIAS` and an open-weight model on a third-party host without a documented fixed revision never validate. A canary/SPC job detects drift after the fact but cannot prove validation-time production binding; any manifest-schema extension to carry revision/digest evidence is future implementation work.
2. **Tuning provenance is attestation-limited.** Explicit tuning hashes (including item-set hashes) catch exact content overlap only; paraphrased, subset or derived tuning data cannot be detected by content hash. D6 accepts the operator provenance attestation for now with that limitation documented; E7 additionally records every manifest tested on an item set and counts prior results exposure as tuning data for every later judge version. Mitigation: require explicit hash list plus attested provenance, reject intersection and prior exposure for validation, record earlier attempt counts, and document the limitation.
3. **Human label quality and bias.** Labels can be copied from judge outputs, generated by models, or made by annotators who saw model answers or each other. D2 fixes the policy: at least two independent human annotators blind to the judge and each other, every disagreement resolved by a recorded human resolution, and percentage agreement plus Cohen's kappa recorded with no minimum threshold for now. Mitigation: schema requires human-only fields, per-claim labels, isolation attestation and resolution evidence; writer rejects model/generator labels; these remain attestation-backed because a hash cannot prove who typed a label or that blinding occurred.
4. **Live per-claim judge remains engine-only.** `evaluation/engines/claim_support_judge.py` now exists and is accepted (E9), with a strict parser (`:409-477`), four verdicts (`:93-97`), and no abstention output (`:459-463`). It is not wired into any evaluator, metric, plan executor, policy or release path, and its accuracy is NOT TESTED (`docs/evaluation/claim_support_judge.md:5-7`). Phase 3 uses the accepted strict contract without modifying or wiring the judge; `ABSTAIN` stays reserved and a reply carrying it is `UNREADABLE`.
5. **Claim independence / clustering.** The answer is the unit; claims are detail only. E6 requires each source document at most once per validation set so answers do not share a source document; there may still be dependence through repeated templates or other structure, and the plan does not cluster answers. Confidence intervals for a gating decision need a future case-level clustering review if such data are used.
6. **Repeated attempts can game validation.** E7 requires pre-registration before judge results exist with identity, item-set hash, limits and planned size; every registered study stays visible even if abandoned; every manifest tested on an item set is stored; prior results make the item set tuning data for every later judge version; and the record shows the number of earlier attempts. A later validation attempt exposed to prior results cannot become `VALIDATED`.
7. **Planted errors may overstate real-world judge quality.** E8 requires bad-answer origin `REAL_AGENT_OUTPUT`, `PLANTED_ERROR` or `SYNTHETIC_NO_PLANTED_ERROR` (Corrected (14.F4)) and stores all three counts. A record based only on planted errors cannot be `VALIDATED`; it may be `REJECTED` or `INCONCLUSIVE`, with the reason shown.
8. **Migration order and concurrent edits.** Live chain ends at `0020`; `0021` is reserved and absent. E10: Slices 1–3 are pure and can start now; Slice 4 waits for migration `0021`, then uses `0022` or later. Another agent may change line numbers/source while this plan is implemented; re-inspect before each slice.
9. **Tenant guard only partly tested without PostgreSQL.** SQLite cannot execute PL/pgSQL triggers. Repository scoping and pure tenant checks are still required, and PostgreSQL integration tests with `DATABASE_URL` are mandatory to prove triggers; skipped stateful tests are not acceptable evidence in CI (`CLAUDE.md`).
10. **Expiry has no background scheduler.** D3 limits a `VALIDATED` record to at most 180 days (owner judgment, not researched); expiry is derived at decision time from `valid_until`; no scheduler or API background thread is added (project invariant). A stale record resolves `EXPIRED` without any mutation; renewal needs a new validation record.
11. **Accidental wiring into 2.0.0/3.0.0.** Adding a registry lookup to `release/statistical_gate.py` or the policy engine would change existing decisions and violate requirement 10. Mitigation: Phase 3 adds no such imports/routes; boundary tests assert deployable versions remain 2.0.0/3.0.0 and existing golden/decision tests stay unchanged. Reading the registry is future 4.0.0 work with separate approval.
12. **Record rollback/proof loss if bool-only integration is used.** `CaseEvidence.judge_validated` is only a bool (`cases/outcomes.py:165`). Mitigation: future 4.0.0 decision evidence must store `record_id` and `record_content_hash` returned by the derivation; immutability plus that proof preserves past decisions. The plan does not change 2.0.0/3.0.0 decision storage.
13. **Error and unreadable outcomes must not be hidden or abused.** E2 counts every non-`ACCEPT` good answer in FR; E3 calculates FA twice (all bad answers, and bad answers excluding `UNREADABLE` and reserved `ABSTAIN`) and requires both to pass and meet minima; E4 treats `ERROR` as not a judge result and blocks an incomplete study; E5 counts and shows `EXCLUDED_UNCLEAR` outside both denominators. E1 separates `UNDECIDED` from `BREACH` so a small zero-error study is inconclusive rather than wrongly rejected.

### Out of scope for Phase 3 and this plan

- Implementing any code, migration, test, schema or CLI in this task (plan only).
- Decision semantics `4.0.0` engine, catalog, policy rules, release-service wiring, per-risk coverage minima, mixed-dataset refusal, or any change to `policy/`, `release/`, `api/`, `worker/`, `evaluation/plan_executor.py`, `evaluation/service.py` or `cases/outcomes.py`.
- Changing existing 2.0.0 or 3.0.0 decisions or the current 3.0.0 `judge_not_validated` handling (`release/statistical_gate.py:257-258`).
- Migration `0021` and the `case_outcomes` table; the Phase 4 review/reviewer lifecycle; changing review availability.
- Claim extraction, implementing or wiring `claim_support_judge.py`, or changing the existing groundedness judge/evaluator.
- Continuous canary/SPC drift monitoring, automatic revocation, provider API integration, model hosting, drift detectors, root-cause or relationship analysis.
- API endpoints, background threads, worker jobs or automated scheduled sweeps for validation/expiry; only the D5 operator-only console script writes records.
- Broad-scale data collection, choosing alternative confidence/agreement/validity values beyond D1–D3 without a new owner decision, or computing more than the 180-day maximum validity; D1–D6 and E1–E10 are the approved policy.
- Running tests, migrations, packaging checks, installs, Git commands or opening secret files in this plan task.

---

## 11. Owner decisions resolved on 2026-12-23 (Amended (13.D1)–(13.D6), (13.E1)–(13.E10))

The requirement-4 limits (false accept 5% HIGH / 10% MEDIUM / 15% LOW and false reject 15%) and the owner decisions D1–D6 and amendments E1–E10 in section 13 are approved and not open for recommendation. Section 13 is authoritative where anything else conflicts. The registry still fails closed (`not validated`) when a required record/evidence/check is missing or fails.

1. **Confidence (D1) — resolved: `0.95`, passed explicitly.** No hidden default is relied on; stored on every record and study registration. Changing it later would require a new owner decision and new records, never mutation of old records. Section 5 tables are computed at `C = 0.95`.
2. **Rejection rule and non-ACCEPT outcomes (E1, E2, E3, E4) — resolved.** Per rate: `PASS` when `upper <= limit`; `BREACH` when `lower > limit`; otherwise `UNDECIDED`. Any `BREACH` yields `REJECTED`/`PILOT_REJECTED`; all `PASS` plus all eligibility checks yields `VALIDATED` (confirmatory only); everything else yields `INCONCLUSIVE`/`PILOT_INCONCLUSIVE`. The judge accepts only when every claim is `SUPPORTED`; `REJECT`, `AMBIGUOUS`, reserved `ABSTAIN` and `UNREADABLE` on a good answer all count in FR numerator. FA is calculated twice (all bad answers; bad answers excluding `UNREADABLE` and reserved `ABSTAIN`), both must pass and both denominators meet minima, and a breach in either rejects. `ERROR` is not a judge result; unresolved ERROR means the study is incomplete and no record may be created; missing calls are completed under the same manifest. Non-ACCEPT outcomes are counted as above; each outcome category is stored and shown separately.
3. **Validity period and renewal (D3) — resolved: at most 180 days, owner judgment not researched.** Every `VALIDATED` record has explicit `valid_from` and `valid_until` with `valid_until > valid_from` and `valid_until <= valid_from + 180 days`; expiry resolves fail-closed without a scheduler; renewal requires a new validation record.
4. **Human annotation policy (D2) — resolved.** At least two independent human annotators, blind to the judge and to each other (attested); every disagreement needs a recorded human resolution; percentage agreement and Cohen's kappa are both recorded; no minimum agreement value is required for now. Per-claim human labels are `supported`/`contradicted`/`not_mentioned`/`unclear`; roll-up is `GOOD` only if all `supported`, `BAD` if any `contradicted`/`not_mentioned`, otherwise `EXCLUDED_UNCLEAR` (E5). Excluded answers are counted/shown and in neither denominator; `sample_answer_count = bad + good + excluded_unclear`.
5. **Model binding (D4) — resolved.** Only `IMMUTABLE_MODEL_ID`, `PINNED_PROVIDER_REVISION`, or `LOCAL_WEIGHTS_DIGEST` (local weights identified by a digest) can reach `VALIDATED`; `MUTABLE_ALIAS` never validates. An open-weight model on a third-party host without a documented fixed revision counts as `MUTABLE_ALIAS`. Any manifest-schema extension needed to carry binding/revision/digest evidence is future implementation work; the registry stores and verifies the binding kind/reference now.
6. **Tuning provenance, item sets and repeated attempts (D6, E5–E8) — resolved.** The provenance attestation is accepted for now with its limitation documented (exact hash/prior-exposure checks cannot detect paraphrased/subset/derived tuning). Validation item is question + source document + answer + claims; required `dataset_version_id` is replaced by required canonical `item_set_content_hash` plus optional provenance `dataset_version_id`; each source document appears at most once per set or creation is refused. Study is registered before judge results exist with identity, item-set hash, limits and planned size; every registered study stays visible even if abandoned; every manifest tested on an item set is stored; prior results exposure counts the item set as tuning data for every later judge version; the record shows earlier attempt count. Bad-answer origin is stored (`REAL_AGENT_OUTPUT` vs `PLANTED_ERROR`); a record based only on planted errors cannot be `VALIDATED`, only `REJECTED` or `INCONCLUSIVE`, with reason stated.
7. **Operator-only writer (D5) — resolved.** A separate operator-only console script writes records (proposed `src/ai_eval_platform/entrypoints/validation_admin.py` and packaging entry point in Slice 5); no API route, worker job or background thread writes records. The script is never imported by API, worker, release or policy.
8. **Judge identity and abstention (E9) — resolved from live code.** `src/ai_eval_platform/evaluation/engines/claim_support_judge.py` exists and is accepted; live file:line evidence is in section 1.3 (`:26-29`, `:93-103`, `:109-121`, `:231-261`, `:266-340`, `:409-477`). `ABSTAIN` is retained only as a reserved registry/package value; the live judge emits only `SUPPORTED`, `CONTRADICTED`, `NOT_SUPPORTED`, `AMBIGUOUS` (`:93-97`) and a reply containing an invalid/abstention string is parser-rejected as `UNREADABLE` (`:459-463`).
9. **Slice order (E10) — resolved.** Slices 1–3 are pure and can start now; Slice 4 waits for migration `0021` to exist in the live packaged chain before adding `0022` or later.
10. **Still future/separate approval (not an open Phase 3 numeric decision):** consuming the registry in decision semantics `4.0.0`, changing 2.0.0/3.0.0 decisions or the 3.0.0 `judge_not_validated` path, wiring `claim_support_judge` into an evaluator/metric, and any manifest-schema extension for provider revision or local digest binding evidence. Phase 3 implements only the pure rules/package/derivation, then storage after `0021`, and the D5 writer.

---

## 12. Verification table (Amended (13.D1)–(13.D6), (13.E1)–(13.E10))

Only the labels **INSPECTED ONLY** and **NOT VERIFIED** are used here, as required for this plan-only task. "INSPECTED ONLY" means read/arithmetic inspection, not an executed test; "NOT VERIFIED" means not implemented, not run, or dependent on a live/future interface or external environment.

| Important claim | Evidence / limitation | Label |
|---|---|---|
| `judge_validated` is a bool input to the pure case-outcome function and has no producer; unvalidated judge results are untrusted/INCONCLUSIVE. | Live code and doc citations in §1.1 (`cases/outcomes.py:165`, `:238`, `:287`; `docs/cases/case_outcomes.md:3`, `:65`); inspected directly, no test run. | INSPECTED ONLY |
| Evaluator identity is manifest hash × metric × stratum; manifests hash prompt/schema/decoding but only declared `model_id`/`provider_host`, not provider revision. | Live code in §1.2 (`evaluation/manifest.py:37-66`, `:113-119`, `:133-162`; `plan_executor.py:590`, `:846-847`); inspection only. | INSPECTED ONLY |
| Existing groundedness judge is scalar, records `passed=None`, and truncation retention defaults unknown; the live per-claim `claim_support_judge` now exists, is accepted and is engine-only with no abstention output. | Live citations §1.3 (`groundedness_judge.py:56-58`, `:107-127`, `:131-134`, `:174-195`; `evaluators/groundedness.py:140-152`; `evaluation/service.py:75-85`). Live `claim_support_judge.py:1-5`, `:26-29`, `:93-97`, `:109-121`, `:231-261`, `:266-340`, `:409-477`; `docs/evaluation/claim_support_judge.md:5-7` states engine-only, not wired, accuracy NOT TESTED. | INSPECTED ONLY |
| Existing Wilson helper/formula and statistical-gate/evidence state exist; current 3.0.0 gate marks all `llm_judge` unvalidated. | Live citations §1.4 (`statistics/confidence.py:43-84`; `policy/statistical_gate.py:18`, `:27-110`, `:151-168`; `release/statistical_gate.py:181-409`, `:257-258`; `storage/models.py:734-748`; `migrations/0020...sql:1-30`). | INSPECTED ONLY |
| Only decision semantics 1.0.0/2.0.0/3.0.0 are supported; no 4.0.0 exists; deployable set is {2.0.0, 3.0.0}. | Live code §1.5 (`policy/rule_catalog.py:68-74`; `policy/engine.py:804-807`, `:863-871`, `:1582`); design/Phase 2b references. | INSPECTED ONLY |
| Dataset content hashing/finalization immutability, tenant pattern and append-only trigger pattern exist; migration chain ends at 0020 and 0021 is absent. | Live citations §1.6 (`datasets/lifecycle.py:45-96`, `:179-247`; `storage/repositories.py:1714-1755`, `:4444-4608`; `storage/models.py:46-59`; `migrations/0014_tenant_ownership.sql:112-176`; `0013_identity_tenancy_foundation.sql:152-166`; live migrations directory listing and `expectations.json:2224`). | INSPECTED ONLY |
| Arithmetic minimum zero-error denominators at fixed `C = 0.95` (D1) are 73 HIGH false accept, 35 MEDIUM, 22 LOW, and 22 false reject; E1 examples and calculated REJECTED counts per risk. | Recalculated with `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe` using Python standard-library arithmetic; formulas and values in §5.5–5.7. Not an executed test suite; confidence 0.95 is owner decision D1. | INSPECTED ONLY |
| Proposed registry tables (item sets, claim-level label sets, pre-registered studies, exposures, records), columns, checks, tenant guards, indexes, immutable records and migration `0022`/later after `0021`. | Design in §3; no schema or SQL created or applied; migration order depends on reserved `0021` (E10). | NOT VERIFIED |
| Proposed statuses, effective states, append transitions, E1 trichotomy, E2 FR counting, E3 two FA calculations, E4 ERROR incompleteness, E5 excluded unclear and pilot status limitations. | Design in §4, §5 and §7.3; no implementation or transition trigger exists yet. | NOT VERIFIED |
| Proposed pure `judge_validated` derivation order, inputs, proof fields and reason codes with D1–D6/E1–E9 rules. | Design in §6; no module exists and no unit tests run. | NOT VERIFIED |
| Proposed validation package strict import (item set, per-claim human labels, live strict parser outputs, study registration/exposures), provenance/planted/tuning checks and D5 operator-only console script. | Design in §7; no importer/CLI exists; judge parser is live accepted code (`claim_support_judge.py:409-477`) but no registry integration exists. | NOT VERIFIED |
| Planned unit, property, storage, migration, PostgreSQL trigger and regression tests; test commands and pass results. | §8 design only; no tests written or executed; stateful PostgreSQL tests require `DATABASE_URL` and CI must not skip. | NOT VERIFIED |
| PostgreSQL append-only/tenant-parent/lineage triggers behave as designed on a real database. | SQL triggers are proposed only; SQLite cannot prove PL/pgSQL trigger behavior; no `DATABASE_URL` test run. | NOT VERIFIED |
| Future 4.0.0 integration reading the registry and preserving past record proof; no change to 2.0.0/3.0.0 decisions. | Boundary plan §1.5, §2.11, §9; 4.0.0 does not exist in live tree; no runtime wiring or evaluation performed. | NOT VERIFIED |
| This plan task changed no source/test/config/migration file; only `docs/reports/R10_phase3_plan.md` was edited, and no tests, installs, Git commands or secret-file access were performed. | Process record of this agent; another agent may edit other workspace files concurrently, so workspace-wide non-modification by others is not claimed. | INSPECTED ONLY |
| Owner decisions D1–D6 and amendments E1–E10 are incorporated as section 13, with amended sections 1–12 marked "Amended (13.x)" and stale old-rule/judge-interface wording checked. | This plan document inspection/edit record; section 13 is verbatim owner text; no runtime verification claimed. | INSPECTED ONLY |

---

## 13. Owner decisions and review amendments (2026-12-23)

DECISIONS

D1. Confidence level 0.95, passed explicitly.

D2. At least two independent human annotators, blind to the judge and to each other. Every disagreement needs a recorded human resolution. Agreement is recorded as percentage and Cohen's kappa. No minimum value for now.

D3. A VALIDATED record is valid for at most 180 days. This is the owner's judgement, not a researched number. Renewal needs a new validation record.

D4. Only an immutable model id, a pinned provider revision, or local weights identified by a digest can reach VALIDATED. An open-weight model on a third-party host without a documented fixed revision counts as MUTABLE_ALIAS.

D5. A separate operator-only console script writes records. No API, worker or background job.

D6. The provenance attestation is accepted for now, with its limitation documented.

AMENDMENTS

E1. REJECTION RULE. The plan rejects when upper > limit. That is wrong: a judge with zero errors on 10 bad answers would be rejected. Per rate: PASS when upper <= limit; BREACH when lower > limit; otherwise UNDECIDED. Any BREACH gives REJECTED or PILOT_REJECTED. All PASS plus every other eligibility check gives VALIDATED (confirmatory only). Everything else gives INCONCLUSIVE or PILOT_INCONCLUSIVE. Correct 4.1, 4.4, 5.7, 7.2 and the tests. In 5.7 the HIGH and MEDIUM examples become INCONCLUSIVE. Add one real REJECTED example per risk level, calculated.

E2. FALSE REJECT. The judge accepts an answer only if every claim is SUPPORTED. A good answer with any other readable or unreadable result (REJECT, AMBIGUOUS, ABSTAIN, UNREADABLE) was not accepted and counts in the false-reject numerator. This replaces the zero-tolerance rule of decision 2. Each category is still stored and shown separately.

E3. FALSE ACCEPT. Unreadable replies on bad answers must not make a judge look better. Calculate the false-accept rate twice: with all bad answers, and without the UNREADABLE and ABSTAIN ones. Both must PASS for VALIDATED. A BREACH in either one rejects. Both denominators must meet the minimum.

E4. ERROR (transport failure, timeout, rate limit) is not a judge result. A study with an unresolved ERROR is incomplete and cannot create a record. The missing calls are completed under the same manifest.

E5. UNCLEAR HUMAN LABELS. Human labels are given per claim: supported, contradicted, not_mentioned, unclear. An answer is GOOD only if all final labels are supported; BAD if any is contradicted or not_mentioned; otherwise EXCLUDED_UNCLEAR. Excluded answers are counted and shown, and are in neither denominator. sample_answer_count = bad + good + excluded_unclear. Store the claim labels, not only the answer label.

E6. WHAT IS LABELLED. A validation item is question + source document + answer + claims. That is not a dataset_versions row, which has no agent answer. Replace the required dataset_version_id foreign key with item_set_content_hash, plus an optional dataset_version_id for provenance. Define the canonical hash. One validation set uses each source document at most once, so that answers are independent; otherwise creation is refused.

E7. REPEATED ATTEMPTS. Someone could test many prompts or repeat studies until one passes. A study is registered before its judge results exist (identity, item set hash, limits, planned size), and every registered study stays visible even if it is abandoned. For each item set, store every manifest already tested on it. Once results of an item set were seen, it counts as tuning data for every later judge version. Show the number of earlier attempts in the record.

E8. ERROR SOURCE. Store how the bad answers arose: real agent output, or planted errors. Planted errors say less about real use. A record based only on planted errors cannot be VALIDATED; it can be REJECTED or INCONCLUSIVE. State why.

E9. evaluation/engines/claim_support_judge.py now exists and is accepted. Replace "expected" with file:line evidence from the live code. It has no abstention output; keep ABSTAIN only as a reserved value or remove it, and say which.

E10. ORDER. Slices 1 to 3 are pure and can start now. Slice 4 waits for migration 0021.

CHECK

Recalculate every number you change with the approved Python, using arithmetic only. Search the whole document for text that still says upper > limit means rejected, zero tolerance, dataset_version_id NOT NULL, or "expected" for the claim judge. Finish with the line count, the list of corrected sections and any requirement you could not reconcile. Then stop.

## 14. Review additions (2026-12-23)

These additions are accepted with the plan and win over any earlier text. The affected passages above are corrected in place and marked "Corrected (14.Fn)".

F1. Cohen's kappa is undefined when expected agreement is 1. Store it as nullable with an explicit status; an undefined value is not an error.

- `judge_validation_label_sets.cohen_kappa` becomes `DOUBLE PRECISION NULL`, and the new `cohen_kappa_status` column takes `DEFINED` or `UNDEFINED_EXPECTED_AGREEMENT_ONE`.
- Kappa is finite in `[-1, 1]` exactly when the status is `DEFINED`, and `NULL` exactly when it is undefined. No division is performed in that case.
- Package parsing, derivation check 10 and the tests accept an undefined kappa. They refuse only a missing status, or a value that contradicts its status.
- Corrected: 3.2 (columns and constraint), 5.3, 6.1, 6.3 row 10, 7.1 item 3, 8.1 test 3, 8.2.

F2. The item set needs a risk level for every item, fixed when the study is registered, with its own hash. Without it the per-level rates cannot be verified.

- **Study columns:** the study stores `risk_assignment` (`{item_id: HIGH | MEDIUM | LOW}`, exactly one level per item) and `risk_assignment_content_hash`.
- **Hash:** `SHA-256(canonical_json({"schema_version": "validation-risk-assignment/1", "item_set_content_hash": ..., "levels": ...}))`.
- **Separation:** the risk level is not part of the item-set payload or its hash.
- **Records:** each record copies the assignment hash, and its rates use only the items assigned to its `risk_level`. Derivation check 5 recomputes the hash; a mismatch gives the new reason code `RISK_ASSIGNMENT_HASH_MISMATCH`.
- Corrected: 3.1, 3.3, 3.5, 6.1, 6.3 (row 5 and vocabulary), 7.1 item 1.

F3. One judge run can cover all three risk levels. The levels of the same registered run do not count as prior exposure of each other. Any other run on the same item set does.

- **One study, all levels:** a registered study is no longer bound to a single `risk_level`. It covers the whole item set with its risk assignment and stores the false-accept limits per level (`false_accept_limits`). Records stay one per risk level.
- **Prior exposure:** prior exposure is evaluated per study. Exposure rows of the same study never count against its own levels. An exposure from any other study on the same item set sets `item_set_had_prior_results`, whatever its manifest or levels.
- Corrected: 3.3, 3.4, 3.5, 6.3 row 9, 7.1 item 1.

F4. answer_origin needs a third value, SYNTHETIC_NO_PLANTED_ERROR. The origin and the risk level must never appear in anything shown to annotators or sent to the judge.

- **Origin values:** `answer_origin` is `REAL_AGENT_OUTPUT`, `PLANTED_ERROR` or `SYNTHETIC_NO_PLANTED_ERROR`.
- **Counts:** records store `synthetic_bad_answer_count`. Real, planted and synthetic bad counts sum to the bad denominator.
- **Hidden fields:** annotator views and judge prompts never contain the origin or the risk level. The live judge prompt carries only question, answer, claims and context (`claim_support_judge.py`).
- **Decided by the owner (2026-12-23):** E8 blocks `VALIDATED` for planted-only bad answers. Synthetic answers are not real agent output either, so `VALIDATED` additionally requires `real_bad_answer_count >= 1`, at least one bad answer of origin `REAL_AGENT_OUTPUT`. This stricter reading is accepted and is the rule in 3.5 and 6.3 row 11.
- Corrected: 3.1 (payload and canonical schema), 3.5 (count, sum rule and `VALIDATED` check), 6.1, 6.3 row 11, 7.1 items 2 and 4, 7.2 step 4, 10 risk 7.
