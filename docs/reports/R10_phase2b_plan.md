# R10 Phase 2b — Step 0: case risk, verifiability and case-outcome plan

Date: 2026-12-22. Status: plan only. Label for this document: **INSPECTED ONLY**. No source, test, config, migration or other document was created or changed. No migration was run, nothing was installed, no test was run, and no Git command was run.

This copy lives in the live folder `/mnt/c/Users/user/ai-evaluation-platform` (copied 2026-12-23). All paths are now relative to the live root, and every `file:line` was re-checked against the live tree; see section 1.4. Sections 0.1 and 1.1 still describe how the original was written in the snapshot `/mnt/c/Users/user/ai-evaluation-platform-before-2c`. Paths beginning `src/ai_eval_platform/` are source paths; `migrations/...` means `src/ai_eval_platform/migrations/...`.

---

## 0. Copied requirements

These are the requirements as given for Phase 2b. They are copied first, before interpretation, so later sections can be checked against them.

### 0.1 Deliverable and process

- Produce an INSPECT ONLY plan document at `/mnt/c/Users/user/ai-evaluation-platform-before-2c/docs/reports/R10_phase2b_plan.md` covering case risk/verifiability classification and how measurement, judgment and review state become a case outcome and then a release decision.
- Work only inside `/mnt/c/Users/user/ai-evaluation-platform-before-2c`; never create, edit or delete anything in `/mnt/c/Users/user/ai-evaluation-platform`.
- Create exactly one file, using absolute paths: `/mnt/c/Users/user/ai-evaluation-platform-before-2c/docs/reports/R10_phase2b_plan.md`.
- Append in stages: sections 0–2, then 3–5, then 6–8, then 9, 10 and the verification table.
- Section 0 must contain copied requirements first; the document must contain sections 0–10 exactly as specified.
- State in section 1 that some earlier reading came from the live folder; re-confirm every cited line in the snapshot; mark facts existing only in the live folder as `LIVE, Phase 2c slice 1`.
- Lead section 2 with: groundedness returns a fractional score with `passed=None`, so an unsupported answer cannot FAIL a case today.
- For that finding, section 10 must compare at least: (a) new judge output with per-claim verdicts `SUPPORTED / CONTRADICTED / NOT_SUPPORTED / AMBIGUOUS` requiring a new output schema and evaluator manifest; (b) a cutoff on the existing score. Do not invent a cutoff value. State effects on evaluator identity, run reuse and past results.
- Explain what a `NOT_SUPPORTED` judgment from an unvalidated LLM judge may do to a release; make it an owner decision; do not silently let it block or allow.
- Keep the Phase 2c gate (`3.0.0`) unchanged; case classification needs its own later semantics version.
- Do not run tests, install anything, use Git, print secrets, implement code, or modify any other file.
- End by printing the absolute path and line count of the file, confirming nothing was written in the live folder, then stop.
- Before citing a line number, confirm it in the snapshot.

### 0.2 Given requirements to treat as given and challenge with evidence

1. Groundedness is not correctness; a claim absent from context is `NOT_SUPPORTED` and becomes FAIL, never INCONCLUSIVE; INCONCLUSIVE means measurement untrusted.
2. Static case fields `risk` (`LOW` / `MEDIUM` / `HIGH`), `reference_available`, `derivable`, `review_requirement` (`NONE` / `GENERAL` / `EXPERT`) are stored in `EvaluationCase.metadata_json`; verify that they are in the canonical dataset hash.
3. Dynamic conditions are `context_evidence` (`PRESENT` / `ABSENT` / `TRUNCATED_UNKNOWN`) and `reviewer_available`.
4. `measurement_status`, `judgment`, `verification_status` and `review_status` are separate axes, with a derived `case_outcome`; review `UNAVAILABLE` / `EXPIRED` is never PASS; measurement error is never PASS or FAIL.
5. Case outcomes are `PASS` / `FAIL` / `REVIEW_REQUIRED` / `INCONCLUSIVE`; execution precedence is `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED`.
6. HIGH risk always needs review; with no reviewer available the case is INCONCLUSIVE.
7. Classification never sees evaluator output; evaluators never see risk labels; no LLM classifies cases.
8. Unclassified legacy cases stay `unclassified` with current behaviour.

---

## 1. Scope, evidence basis and snapshot re-confirmation

### 1.1 Live-folder caveat and snapshot rule

Some earlier reading for this plan came from the live working folder `/mnt/c/Users/user/ai-evaluation-platform`. That folder may contain concurrent work and is not used as evidence here. Every line cited in this document was re-opened and confirmed in the snapshot `/mnt/c/Users/user/ai-evaluation-platform-before-2c` before being cited.

Any fact that exists only in the live folder is to be marked `LIVE, Phase 2c slice 1` and must not be relied on for implementation. At the time of writing, no fact relied on by this plan is live-only:

- The earlier concern that `MetricSemantics.scale` might exist only in the live folder is superseded. The snapshot contains `Scale = Literal["binary", "bounded_continuous", "unbounded"]`, `METRIC_SCALES`, the required `MetricSemantics.scale` field and the metric entries at `src/ai_eval_platform/evaluation/metric_semantics.py:41-43`, `:58`, `:64-69`, `:117`, `:133`, `:144`, `:158`, `:173`, `:187`, `:201`. The snapshot also contains the slice report `docs/reports/R10_phase2c_slice1.md`, which says this partial 3.0.0 work is already in place.
- The snapshot latest migration is `0019_decision_semantics_version.sql` (`src/ai_eval_platform/migrations/0019_decision_semantics_version.sql`; the migration listing contains `0000`–`0019`). Phase 2c reserves `0020_statistical_gate_evidence.sql` (`docs/reports/R10_phase2c_plan.md:309-316`). **Live (2026-12-23):** `0020_statistical_gate_evidence.sql` has shipped; the live chain is `0000`–`0020` and the next free number is `0021`.

### 1.2 Current state confirmed in the snapshot

| Claim | Snapshot evidence |
|---|---|
| Groundedness success is a clamped fractional score in `[0,1]` with `passed=None`. | `src/ai_eval_platform/evaluation/evaluators/groundedness.py:140-152` (`score = max(0.0, min(1.0, score))` at `:140`; `status=EvaluationStatus.SUCCESS`, `value=score`, `score=score`, `passed=None` at `:142-152`). |
| Groundedness errors and unavailable context are separate statuses, not scores. | `groundedness.py:44-75` (unavailable: missing output, missing context, missing context text) and `:95-138` (error: judge exception, non-numeric score, non-finite score). |
| The judge prompt asks for one number in `[0,1]`, not per-claim verdicts. | `src/ai_eval_platform/evaluation/engines/groundedness_judge.py:64-84`; score parsing at `:292-369`; `JudgeVerdict(score, raw_reply, truncation)` at `:130-134`; `judge()` returns it at `:202-244`. |
| The judge output schema is scalar. | `groundedness_judge.py:56-58` (`IMPLEMENTATION_VERSION = "groundedness/1"`, `TRUNCATION_POLICY_VERSION = "groundedness-truncation/1"`, `OUTPUT_SCHEMA_VERSION = "unit_interval_score/1"`); manifest at `:173-196`. |
| `TruncationReport.evidence_retained` is currently always the default `"unknown"`. | `groundedness_judge.py:106-127` (default `evidence_retained: str = "unknown"` at `:115`); `judge()` constructs the report at `:232-243` without passing `evidence_retained`. |
| A case fails only when a successful result explicitly has `passed is False`. | `src/ai_eval_platform/evaluation/service.py:71-85` (`any(result.passed is False for result in eligible)` at `:78-79`; unmeasured at `:80-81`; any `passed is True` at `:82-83`; otherwise `no_verdict_cases` at `:84-85`). |
| A case with a score-only metric lands in `no_verdict_cases`, not failed. | `service.py:84-85`; metric summaries count `result.passed is None` as `no_verdict` at `:112-119`. |
| Groundedness score is persisted with `passed=None`, score and manifest hash. | `src/ai_eval_platform/evaluation/result_mapper.py:38-50` metrics payload; `:53-84` maps `passed=measurement.passed`, `score=measurement.score`, `evaluator_manifest_hash`; `storage/models.py:668-716` result columns. |
| Static case fields are not present today; no classification keys are interpreted. | `src/ai_eval_platform/evaluation/domain.py:123-130` (`evaluation_criteria` is the only reserved metadata key; free-form metadata keys are never interpreted); `target_builder.py:182-199`; `storage/models.py:630-644` case columns. |
| Case metadata is already in the canonical dataset hash. | `src/ai_eval_platform/datasets/lifecycle.py:41-59` includes `metadata` in `_case_payload`; `:62-92` canonical JSON + SHA-256; finalize assigns hash at `:168-203`; verify recomputes and rejects mismatch at `:206-242`. |
| Finalized dataset cases are immutable. | `src/ai_eval_platform/storage/repositories.py:1719-1733` draft-parent check; `:1754-1776` allowed updates only on draft; `datasets/lifecycle.py:182-186` refuses re-finalization. |
| Evaluator identity is manifest-hash based and run reuse compares the evaluator set hash. | `src/ai_eval_platform/evaluation/manifest.py:37-70`, `:133-162`; `evaluation/plan_executor.py:583-599`, `:838-850`. |
| Policy outcomes and precedence already include `REVIEW` and `INCONCLUSIVE`. | `src/ai_eval_platform/policy/rule_catalog.py:10-14` (`ALLOWED`, `BLOCKED`, `REVIEW`, `INCONCLUSIVE`); `:76-81` precedence `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED`; `:1571-1572` in `policy/engine.py` selects by outcome precedence then priority. |
| Candidate case failures currently produce REVIEW, and pass-rate regression can BLOCK. | `policy/rule_catalog.py:120` (`CANDIDATE_CASE_FAILURES` → `REVIEW`, category `HUMAN_REVIEW`); `policy/engine.py:1359-1369`; pass-rate regression at `:1058-1072`; catalog `:107` (`PASS_RATE_REGRESSION` → `BLOCKED`). **Live:** in 3.0.0 `pass_rate_regression` is retired (`policy/rule_catalog.py:161`), and `candidate_case_failures` is governed by `PolicyRules.review_on_candidate_case_failure` (`policy/engine.py:135`, check at `:1359-1369`). |
| **Corrected (live):** the policy engine selects the semantics version from the pinned rules and stamps that version. | `policy/engine.py:804` (`decision_semantics_version_for(rules)`), used at `:863`; `:871` (`catalog_for_version(semantics_version)`); `:1582` (`decision_semantics_version=semantics_version`). Versions `1.0.0`, `2.0.0`, `3.0.0` at `policy/rule_catalog.py:68-70`; supported set `:71-73`; deployable set `:74`; catalogs `:176-180`. |
| The policy subject is built from persisted state in the release service, and decisions persist details under a content-hashed evidence snapshot. | `release/service.py:1989-2005` snapshot context; `:2456-2497` `PolicySubject`; `:2492-2497` policy evaluation; `:2548-2620` `PolicyDecision` row and details; `release/domain.py:60-117` `EvidenceSnapshot.create`/hash; `storage/models.py:1118-1151` bundle hash scope. |
| Release pass rates come from run counters, not per-case outcomes. | `release/service.py:2780-2803` `_metrics_for_version`; `_pass_rate` at `:3190-3194`; metric measurements from result rows at `:2821-2906`; case coverage at `:3021-3103`. |
| Review fields exist at decision level only. | `storage/models.py:559-598` (`decision_semantics_version` `:588`, `human_review_required` `:593`, `human_review_outcome` `:594`); `release/service.py:2563` sets `human_review_required` only when outcome is `review`; no per-case review status, reviewer availability or expiry fields exist. |
| **Corrected (live):** consumers accept `{2.0.0, 3.0.0}`. | `deployment/deployer.py:70-96` (`_require_current_semantics` refuses any version not in `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` at `:70-76`; the set is `policy/rule_catalog.py:74`); `api/release_routes.py:499-516` reports `allowed` only for `2.0.0`, or for `3.0.0` whose rule matches its own catalog (`:507-513`). A `4.0.0` decision is still refused by both. |
| Phase 2c plans `3.0.0` and reserves migration 0020. | `docs/reports/R10_phase2c_plan.md:202-238` (new 3.0.0 catalog and rule ids), `:309-316` (migration `0020_statistical_gate_evidence.sql`), `:489-518` (owner decisions and amendments). |

### 1.3 Verification label for this whole document

This plan is **INSPECTED ONLY**. No test, migration, import check or application was executed for it. All labels and verification items are in the table at the end of section 10.

### 1.4 Live re-check against the current tree (2026-12-23)

The plan was written against the pre-Phase 2c snapshot. Before implementation it was copied into the live folder, and every `file:line` it cites was checked against the live tree. The method:
- byte comparison of every cited file, snapshot against live;
- for each changed file, a line alignment (`difflib.SequenceMatcher` over both versions) that maps each cited old line to its live line;
- each mapped citation reviewed with its surrounding text and the content at the cited line.

**Unchanged, so every citation into them still holds** (byte-identical to the snapshot): `evaluation/evaluators/groundedness.py`, `evaluation/engines/groundedness_judge.py`, `evaluation/service.py`, `evaluation/result_mapper.py`, `evaluation/domain.py`, `evaluation/target_builder.py`, `evaluation/manifest.py`, `evaluation/plan_executor.py`, `evaluation/metric_semantics.py`, `datasets/lifecycle.py`, `release/domain.py`, `migrations/expectations.py`, `tenancy/context.py`, `tenancy/attestation.py`, `tests/ingestion/test_architecture.py`, `tests/datasets/test_dataset_lifecycle.py`, `tests/release/test_groundedness_satisfiable.py`, `tests/evaluation/test_plan_executor.py` and `docs/reports/R10_phase2a_plan.md`. These are all the files slices 1 and 2 rely on.

**Changed by Phase 2c and the PostgreSQL repair:** `storage/repositories.py`, `storage/models.py`, `policy/rule_catalog.py`, `policy/engine.py`, `release/service.py`, `deployment/deployer.py`, `api/release_routes.py`, `tests/integration/test_postgres_migration_bootstrap.py` and `docs/reports/R10_phase2c_plan.md`. Of 182 cited ranges, 65 still pointed at the same lines.
- **Moved lines:** 117 line numbers on 51 plan lines were rewritten in place to their live positions. One parser misattribution was corrected by hand: the `PASS_RATE_REGRESSION` catalog entry is `policy/rule_catalog.py:107`. Every `docs/reports/R10_phase2c_plan.md` citation still points at the same lines.
- **Changed meaning:** the corrections below are marked **Corrected (live)** or **Live** where they occur.
  - The engine no longer evaluates only the current catalog. It selects the semantics version from the pinned rules (`policy/engine.py:804`, `:863`), evaluates that catalog (`:871`) and stamps that version (`:1582`). Versions `1.0.0`/`2.0.0`/`3.0.0` are at `policy/rule_catalog.py:68-70`; the supported set is `:71-73`, the deployable set `:74`, and the catalogs `:176-180`.
  - The 3.0.0 catalog (`policy/rule_catalog.py:161-174`) retires `pass_rate_regression` and `statistical_metric_regression`.
  - `candidate_case_failures` is governed by `PolicyRules.review_on_candidate_case_failure` (`policy/engine.py:135`, `:1359-1369`). The environment can set it through `AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE` (`docs/reports/postgres_path_repair.md`).
  - Consumers accept `{2.0.0, 3.0.0}`: the deployer via `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` (`deployment/deployer.py:70-76`), and the release route for `2.0.0` and catalog-validated `3.0.0` (`api/release_routes.py:507-513`). `4.0.0` is refused by both.
  - Migration `0020_statistical_gate_evidence.sql` has shipped (ORM `storage/models.py:734`). The live chain is `0000`–`0020`, and `0021` is the next free number. The bootstrap list ends at `tests/integration/test_postgres_migration_bootstrap.py:358`.

**Slice numbering for the implementation of 2026-12-23:**
- The owner's "slice 1" is this plan's slice 1 (sections 3.1 and 3.2).
- The owner's "slice 2" is this plan's slice 3: the pure outcome function of section 4, as amended by section 11 B3–B5.
- This plan's slice 2 (the groundedness judgment contract) is not part of that request, and the groundedness judge is not changed.

---

## 2. Findings that change the brief

**Groundedness returns a fractional score with `passed=None`, so an unsupported answer cannot FAIL a case today.**

### 2.1 Lead finding: groundedness cannot FAIL a case today

Evidence:

- The judge prompt asks for a single number where `0` means not supported and `1` means every claim supported (`src/ai_eval_platform/evaluation/engines/groundedness_judge.py:64-84`). It asks for no claims and no per-claim verdicts.
- The parser accepts a finite number in `[0,1]` (`groundedness_judge.py:292-326`). The evaluator clamps it (`src/ai_eval_platform/evaluation/evaluators/groundedness.py:140`) and records `EvaluationStatus.SUCCESS` with `value=score`, `score=score` and **`passed=None`** (`:142-152`).
- The run summariser groups results by `(case_id, run_id)` and counts a case as failed only when a successful result has `passed is False` (`src/ai_eval_platform/evaluation/service.py:71-85`, condition at `:78-79`). A score-only successful result has `passed=None`, so it reaches `no_verdict_cases` (`:84-85`), not `failed_cases`.
- The existing groundedness release test explicitly accepts a partial score as recorded: `tests/release/test_groundedness_satisfiable.py:202-217` (`test_a_partial_judge_score_is_recorded_as_given`). Unreadable or non-finite judge output is `ERROR` (`groundedness.py:95-138`) and blocks completion as unmeasured, but an unsupported answer with a readable finite score (including `0.0`) is a successful measurement with no verdict.
- Release decisions use `failed_cases` from run counters (`release/service.py:2780-2803`). `candidate_case_failures` matches only when `failed_cases > 0` (`policy/engine.py:1359-1369`). `pass_rate_regression` compares pass rates computed from `passed_cases / total_cases` (`release/service.py:3190-3194`, `policy/engine.py:1058-1072`); a score-only groundedness case contributes neither passed nor failed.

Consequences for requirement 1:

- Requirement 1 says a claim absent from context is `NOT_SUPPORTED` and becomes FAIL, never INCONCLUSIVE. The current contract cannot represent this: there is no claim list, no `NOT_SUPPORTED` value, no judge output schema for verdicts, and no case-level failure emitted by groundedness.
- A low or zero groundedness score is indistinguishable from "measured, no verdict" under the case aggregator. It does not fail a case, and if every result on the case is score-only the case is not counted as failed.
- Adding a `passed=False` decision inside the current evaluator from a scalar score would require a cutoff value that no requirement supplies and that would conflate "one claim in a long answer is absent" with "the whole answer is unsupported". Section 10 compares this cutoff option against a new per-claim judge contract and forbids inventing a cutoff value.
- The fix is a judgment contract change plus a case-outcome layer, not a change inside the existing scalar score path. It changes evaluator identity (new output schema and manifest) and therefore run reuse and past results; see sections 3, 4, 6 and 10.

### 2.2 Requirement 1 and requirement 6 conflict for HIGH-risk cases with a trusted failure

Requirements 1 and 6 can produce contradictory outcomes for the same case:

- A HIGH-risk case has a trustworthy `NOT_SUPPORTED` judgment and no reviewer is available.
- Requirement 1 says `NOT_SUPPORTED` becomes FAIL, never INCONCLUSIVE.
- Requirement 6 says HIGH risk always needs review, and with no reviewer available the case is INCONCLUSIVE.

Both cannot be the derived `case_outcome` at once. Section 10 records this as an owner decision with explicit options. The recommended interpretation is: a trusted failure (for example `NOT_SUPPORTED` or `CONTRADICTED`) is a FAIL without needing a reviewer to confirm a block; the review requirement gates PASS (and review-required cases that would otherwise pass), so no reviewer on an otherwise passing HIGH-risk case gives INCONCLUSIVE. Under that reading HIGH risk "always needs review" means always before PASS/release, not before FAIL. This reading is not assumed silently; it needs the owner's decision because a literal reading of requirement 6 also covers failed cases.

### 2.3 Requirement 1 and the "unvalidated LLM judge" question

Requirement 1 says `NOT_SUPPORTED` becomes FAIL and that INCONCLUSIVE means measurement untrusted. Groundedness is currently judged by an external LLM (`groundedness_judge.py:173-196`, `engine_kind="llm_judge"` at `:180`), and the Phase 2c plan records that there is no judge validation registry yet; its owner decision 6 makes a gated LLM-judge metric UNMEASURABLE (`judge_not_validated`) before Phase 3 (`docs/reports/R10_phase2c_plan.md:357-359`, `:466`, `:497`).

Therefore a `NOT_SUPPORTED` verdict from an unvalidated LLM judge is itself an untrusted measurement under requirement 1's own definition of INCONCLUSIVE. The plan does not let it silently block (as FAIL) or silently allow (by ignoring it). Section 10 makes this an explicit owner decision with options and release effects.

### 2.4 Dynamic `TRUNCATED_UNKNOWN` cannot be derived from the current truncation report as-is

Requirement 3 needs `context_evidence` in `PRESENT / ABSENT / TRUNCATED_UNKNOWN`. The existing `TruncationReport` sets `evidence_retained` to default `"unknown"` (`groundedness_judge.py:115`) and `judge()` never overrides it (`:232-243`). Reading `evidence_retained == "unknown"` naively would mark every groundedness context as `TRUNCATED_UNKNOWN`, including untruncated context.

Design consequence: either the judge sets an explicit retention value when `truncated is False` (for example `PRESENT`) or the case-outcome derivation defines `TRUNCATED_UNKNOWN` from `truncated is True` plus any context whose retention is not positively established. The latter is fail-closed but must not treat the current always-`"unknown"` default as evidence of truncation. This is a source change to `TruncationReport` production or an explicit derivation rule; either way it needs a test that untruncated context is `PRESENT`, absent/identifier-only context is `ABSENT`, and truncated or retention-unknown context is `TRUNCATED_UNKNOWN`.

### 2.5 Requirement 3 dynamic conditions must not enter `metadata_json`

Static fields (requirement 2) belong in `EvaluationCase.metadata_json` and are already covered by the canonical dataset hash (`datasets/lifecycle.py:41-59`, `:78-92`). Dynamic conditions (`context_evidence`, `reviewer_available`) are per run/review, not per case authoring, and writing them into `metadata_json` would change the dataset content hash and violate finalized dataset immutability (`repositories.py:1719-1733`, `lifecycle.py:182-186`, `:206-242`). They must be snapshotted in the per-run case outcome record and, where they affect a release decision, included in the decision evidence context/hash. The decision snapshot already hashes its context (`release/domain.py:60-117`, `storage/models.py:1118-1151`) and release service builds that context at `release/service.py:1989-2005`.

### 2.6 Requirement 2 is already structurally supported by the hash; the gaps are validation and legacy handling

- `metadata_json` is included verbatim in `_case_payload` (`datasets/lifecycle.py:41-59`) and therefore in `compute_content_hash` (`:62-92`). Adding the static classification keys changes the hash and requires a new dataset version; it cannot be changed in place on a finalized dataset (`repositories.py:1719-1733`, `:1754-1776`; `lifecycle.py:206-242`).
- Existing finalized legacy datasets without the new keys keep their current hashes, because their metadata is unchanged. No migration rewrites historical case metadata.
- Validation does not exist yet for a classification object. The existing criteria parser validates only the reserved `evaluation_criteria` object and ignores arbitrary metadata keys (`evaluation/domain.py:123-130`, `:249-280`). The plan needs a separate reserved object with strict validation, and a rule for partially populated objects (recommended: reject malformed/partial classification; accept absent classification as legacy unclassified).
- Evaluator isolation (requirement 7) is already aided by the fact that only `evaluation_criteria` is read for evaluators (`target_builder.py:182-199`; `domain.py:238-241`, `:249-252`). The new classification object must remain outside `_CASE_CRITERIA_FIELDS` and outside `EvaluationCriteria`.

### 2.7 Requirement 5 execution precedence already exists at policy level, but case-to-execution mapping requires a new semantics version

- `PolicyOutcome` already has the four values and precedence required by requirement 5: `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED` (`policy/rule_catalog.py:10-14`, `:76-81`); the engine selects the primary finding by `(outcome_precedence, priority)` (`policy/engine.py:1571-1572`). This aligns with requirement 5's execution ordering.
- Current 2.0.0 case handling is different from requirement 5's new case outcomes: failed cases trigger `REVIEW` via `candidate_case_failures` (`rule_catalog.py:120`, `engine.py:1359-1369`) and may also block through `pass_rate_regression` (`engine.py:1058-1072`), while INCONCLUSIVE is used for untrusted/insufficient measurement (`rule_catalog.py:124-145`, `:147-159`). Replacing this mapping changes decision meaning.
- **Corrected (live):** the engine selects the catalog from the pinned rules (`policy/engine.py:804`, `:863`, `:871`) and stamps that version (`:1582`). Phase 2c's `3.0.0` catalog and statistical gate must not be changed by Phase 2b (`docs/reports/R10_phase2c_plan.md:202-238`, `:442`, `:498`). Case classification and derived case outcomes therefore need their own later decision semantics version, proposed as `4.0.0` subject to owner confirmation. It must be built on top of the semantics-version selection that Phase 2c introduced (`decision_semantics_version_for`), so 2.0.0 and 3.0.0 policies keep producing their own decisions.
- **Corrected (live):** Phase 2c owner decision 9 (`R10_phase2c_plan.md:469`, `:500`) has shipped. The deployer accepts `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS = {2.0.0, 3.0.0}` (`deployment/deployer.py:70-76`; `policy/rule_catalog.py:74`), and the release route accepts `allowed` for `2.0.0` and for catalog-validated `3.0.0` (`api/release_routes.py:507-513`). A later `4.0.0` needs its own owner decision and consumer update, otherwise a `4.0.0` ALLOWED decision is not deployable/readable; this plan does not change Phase 2c's 3.0.0 gate.

### 2.8 Requirement 4 has no persistence model today

- `EvaluationResult` stores one row per `(evaluation_run_id, case_id, metric_name)` with `passed`, `score`, `metrics` JSON and manifest hash (`storage/models.py:668-720`; natural key at `storage/repositories.py:1979`; upsert updates the same key at `:1993-2037`). It has no fields for `measurement_status`, `judgment`, `verification_status`, `review_status` or `case_outcome`, and its upsert would overwrite rather than preserve outcome history.
- `PolicyDecision` has `human_review_required` and `human_review_outcome` (`storage/models.py:591-594`), and `release/service.py:2563` sets the boolean only for a policy `review` outcome. There is no per-case review request, reviewer identity/availability, expiry or review outcome model, and no reviewer/user table appears among the storage models (`storage/models.py:559-720` covers decision, dataset, case, run, result, manifest).
- A new migration is therefore needed for per-case outcome records and review state. The plan proposes `0021_case_outcomes.sql` after Phase 2c's `0020_statistical_gate_evidence.sql`, which has shipped (live re-check 2026-12-23: `0021` is the next free number).

### 2.9 Requirement 8 legacy behaviour is the current four-bucket summary and must remain untouched

Current behaviour for an unclassified legacy case is:

- group by `(case_id, run_id)`; any successful `passed is False` → failed; else any non-success result → unmeasured; else any successful `passed is True` → passed; else no verdict (`evaluation/service.py:55-85`);
- run counters `total_cases`, `passed_cases`, `failed_cases` are written at finalization (`evaluation/service.py:300-331`; `storage/models.py:647-662`); pass rate is `passed / total` (`release/service.py:3190-3194`).

Requirement 8 says unclassified legacy cases keep this behaviour. The new outcome layer must therefore be opt-in by classification presence and must not rewrite existing run counters or historical results. What happens in a mixed dataset or a policy that expects classification while some cases are unclassified is an owner decision (section 10).

### 2.10 Requirement 7 needs enforceable module boundaries, not just convention

No classification module or risk field exists today (the inspected domain, result, storage and policy paths contain no `risk`, `verifiability`, `case_outcome` or per-axis status fields). Requirement 7 is therefore a design constraint to enforce from the first slice:

- classification reads only static case metadata at dataset authoring/finalization time and never reads results/runs/evaluator output;
- evaluators and `EvaluationTarget`/`EvaluationCriteria` never receive risk labels; only `evaluation_criteria` is passed (`target_builder.py:182-199`; `domain.py:225-280`);
- no LLM classifies cases: the classification module imports no model client, judge, evaluator or engine.

This is testable with AST import-graph tests following the existing pattern in `tests/ingestion/test_architecture.py:27-69` (`imported_modules` parses AST imports and asserts forbidden dependencies). Section 7 specifies those tests.

---

## 3. Static classification, dynamic conditions and schema (migration 0021)

### 3.1 Static case classification in `EvaluationCase.metadata_json`

Requirement 2 fixes the field names and allowed values. The plan stores them in one reserved object alongside the existing reserved `evaluation_criteria` object (`evaluation/domain.py:123-130`, `:249-280`):

```json
{
  "case_classification": {
    "risk": "LOW" | "MEDIUM" | "HIGH",
    "reference_available": true | false,
    "derivable": true | false,
    "review_requirement": "NONE" | "GENERAL" | "EXPERT"
  }
}
```

The wrapper key `case_classification` is a proposed name; the owner confirms it in section 10. The four field names and value vocabularies are the ones required by requirement 2. No fifth field is required by the brief; a schema/version indicator should be added only if the owner wants future evolution, and it must change the dataset hash like every other metadata key.

Validation rules, applied at dataset finalization:

- Absent `case_classification` key means **UNCLASSIFIED**. It is valid and keeps legacy current behaviour (requirement 8). It is not an error.
- If the key is present, it must be a JSON object with exactly the four required fields. Unknown fields, missing fields, wrong types, wrong-case strings or values outside the fixed vocabularies are rejected. Booleans must be JSON booleans, not strings, integers or coercible values. This matches the strict, no-coercion style of `EvaluationCriteria.from_case_metadata` (`evaluation/domain.py:225-280`).
- A partially populated classification object (for example `risk` only) is malformed and rejected at finalization; it must not degrade to `UNCLASSIFIED`.
- Validation runs in `_validate_case` / `validate_cases_for_finalization` (`datasets/lifecycle.py:95-165`), next to the existing `EvaluationCriteria` validation at `:124-136`. The classifier module itself is pure and static; it is called during dataset authoring/finalization, never during evaluation of an LLM output.
- `HIGH` risk forces a review requirement regardless of the declared `review_requirement` (requirement 6). If `review_requirement` is `NONE` with `HIGH`, the effective requirement is at least `GENERAL`; the default level for that combination is an owner decision in section 10.
- `review_requirement` is honoured for `LOW` and `MEDIUM` when it is `GENERAL` or `EXPERT`.

Hash consequences, confirmed against the snapshot:

- `_case_payload` includes all of `metadata_json` (`datasets/lifecycle.py:41-59`, `metadata` at `:58`), and `compute_content_hash` hashes it deterministically (`:62-92`). Therefore adding or changing any of the four fields changes the dataset content hash.
- Finalized dataset versions reject re-finalization and case mutation (`datasets/lifecycle.py:182-186`; `storage/repositories.py:1719-1733`, `:1754-1776`). Changing a risk label or any static field therefore requires a new dataset version, and a new run; it cannot be done in place on a finalized dataset.
- Existing finalized datasets whose cases have no `case_classification` key keep their existing hash, because the canonical payload of existing cases is byte-for-byte unchanged. No historical dataset or case row is rewritten by this plan.
- `verify_finalized` recomputes the hash and rejects an out-of-band metadata mutation (`datasets/lifecycle.py:206-242`). Release coverage already calls it for dataset-backed runs (`release/service.py:3062-3063`), so a changed label without a new version remains detectable.

### 3.2 Evaluator isolation for the static fields

Requirement 7 says evaluators never see risk labels. The current target builder passes only `EvaluationCriteria` built from the reserved `evaluation_criteria` object (`evaluation/target_builder.py:182-199`; `evaluation/domain.py:238-241`, `:249-252`). The plan keeps it that way:

- `case_classification` is not added to `_CASE_CRITERIA_FIELDS` (`evaluation/domain.py:129+`) or to `EvaluationCriteria`.
- `EvaluationTargetBuilder.criteria_from_case` and `EvaluationTarget` never receive classification values.
- Classification is parsed only by the new pure module `src/ai_eval_platform/cases/classification.py` (proposed package) and by case-outcome derivation; neither is called from evaluator construction or target building.
- AST tests in section 7 enforce both import-graph directions and verify that a classified case's built target/criteria contains no classification keys.

No LLM classifies cases: `cases/classification.py` accepts only the static JSON metadata mapping and contains no model/engine/transport imports or calls. The static labels are authored with the dataset, not predicted from outputs.

### 3.3 Dynamic conditions

Requirement 3 defines two dynamic conditions. Unlike static fields, they are snapshotted per run/review and never written into dataset metadata (section 2.5).

| Condition | Values | Source and derivation |
|---|---|---|
| `context_evidence` | `PRESENT` / `ABSENT` / `TRUNCATED_UNKNOWN` | Derived from the evaluated run's `EvaluationContext.context_source` and the judge truncation report. `ABSENT` when `context_source is None` or its `contents` tuple is empty (the same conditions under which `GroundednessEvaluator` reports unavailable context at `evaluation/evaluators/groundedness.py:52-75`). `TRUNCATED_UNKNOWN` when truncation occurred or the retained-evidence state is not positively known (`groundedness_judge.py:106-127`, `:232-243`), with the rule from section 2.4 so an untruncated context is `PRESENT` rather than inheriting the current always-`"unknown"` default. `PRESENT` when context text is present and untruncated. |
| `reviewer_available` | boolean | Snapshotted at case-outcome computation from the review assignment/availability state. `false` with a required review yields `UNAVAILABLE` (never PASS; HIGH risk with no reviewer is INCONCLUSIVE per requirement 6). If no review is required for the case, `false` does not by itself change the outcome. |

`context_evidence=ABSENT` means context-dependent measurements are unavailable (for example groundedness at `evaluation/evaluators/groundedness.py:66-75`), so the case cannot be measured for that requirement. `context_evidence=TRUNCATED_UNKNOWN` is not a trusted full-evidence measurement and must not yield PASS; it is treated as untrusted for support claims, yielding INCONCLUSIVE unless the owner classifies truncation as requiring a new review path.

### 3.4 Review state model

Requirement 4 requires `review_status` separate from the other axes and says review `UNAVAILABLE`/`EXPIRED` is never PASS. The proposal uses these `review_status` values for classified cases:

- `NOT_REQUIRED` — no review needed under the effective requirement.
- `PENDING` — review required, reviewer available, not completed.
- `COMPLETED_PASS` — required review completed and accepted the case.
- `COMPLETED_FAIL` — required review completed and rejected the case.
- `UNAVAILABLE` — review required and no reviewer available (requirement 6: case is INCONCLUSIVE).
- `EXPIRED` — review required but the review request expired without an accepted completion (never PASS; recommended INCONCLUSIVE; see section 10).

Review requests need actor and deadline data that do not exist today. The snapshot has no user/reviewer table among the storage models (`storage/models.py:559-720`), and tenancy carries an `Actor` context (`tenancy/context.py:29-30`; an example attestation actor is `tenancy/attestation.py:109`). The plan therefore stores reviewer identity as an actor label supplied by the owning tenancy context plus a required level (`GENERAL` / `EXPERT`), timestamps and an explicit expiry. The owner selects the identity source and expiry policy in section 10; the plan does not invent an SLA duration or a timeout value.

Review state is not derivable from evaluator output. It is a separate lifecycle: request creation, assignment/availability, completion with an outcome, or expiry. Historical completed reviews are evidence and are retained; transitions produce new review/outcome records rather than overwriting prior ones (section 3.5).

### 3.5 Persistence: migration 0021

No existing table can hold the four separate axes, the derived outcome, the per-claim judgment evidence and review lifecycle without overloading `EvaluationResult` or `PolicyDecision`:

- `EvaluationResult` has a natural key `(evaluation_run_id, case_id, metric_name)` (`storage/repositories.py:1979`) and upsert updates the same row (`:1993-2037`); it is a measurement store, not an outcome/review store.
- `PolicyDecision` is one row per decision with `human_review_required` and `human_review_outcome` (`storage/models.py:559-598`), not per case and not carrying reviewer availability or expiry.
- `0020_statistical_gate_evidence.sql` has shipped (`src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql`; ORM `StatisticalGateEvidenceRecord` at `storage/models.py:734`). The next available migration is therefore proposed as `src/ai_eval_platform/migrations/0021_case_outcomes.sql`. The number must be re-checked at implementation time; never reuse or renumber 0020.

Proposed schema (plain SQL following shipped migration style and the tenant convention of `0014_tenant_ownership.sql`):

**`case_outcomes`** — append-only, content-hashed per-case outcome snapshot for classified cases:

| Column | Purpose |
|---|---|
| `case_outcome_id` VARCHAR(64) PK | Stable identifier. |
| `tenant_id` VARCHAR(64) | Tenant ownership, per the migration convention. |
| `evaluation_run_id` VARCHAR(64) FK `evaluation_runs` | The run whose results are being judged. |
| `case_id` VARCHAR(64) FK `evaluation_cases` | The case. |
| `case_outcome_version` VARCHAR(32) NOT NULL | Version of the derivation rules that produced this snapshot; independent of the decision semantics version. |
| `revision` INTEGER NOT NULL | Monotonic per `(evaluation_run_id, case_id, case_outcome_version)` so a review completion or expiry can add a new snapshot without overwriting evidence. |
| `measurement_status` VARCHAR(32) NOT NULL | Axis value derived from result rows/manifests. |
| `judgment` VARCHAR(32) NOT NULL | Case-level judgment derived from per-claim/deterministic verdicts. |
| `verification_status` VARCHAR(32) NOT NULL | Axis value derived from static verifiability, context condition and verification outcome. |
| `review_status` VARCHAR(32) NOT NULL | Lifecycle value from section 3.4. |
| `case_outcome` VARCHAR(32) NOT NULL | One of `PASS`, `FAIL`, `REVIEW_REQUIRED`, `INCONCLUSIVE`. |
| `context_evidence` VARCHAR(32) NOT NULL | Dynamic condition snapshot (`PRESENT`/`ABSENT`/`TRUNCATED_UNKNOWN`). |
| `reviewer_available` BOOLEAN NOT NULL | Dynamic condition snapshot. |
| `reason_codes` JSON NOT NULL default `[]` | Deterministic reason codes from section 4. |
| `details` JSON NOT NULL default `{}` | Per-claim verdicts, metric/result references, evaluator manifest hashes, classification snapshot, dataset version/content hash, truncation report, review reference. |
| `content_hash` VARCHAR(64) NOT NULL | Hash over the canonical payload, so a reader can detect out-of-band mutation, following the evidence-bundle pattern (`storage/models.py:1118-1151`). |
| `computed_at` TIMESTAMP WITH TIME ZONE NOT NULL | When the snapshot was derived. |

Constraints/indexes: unique `(evaluation_run_id, case_id, case_outcome_version, revision)`; index on `(evaluation_run_id, case_id)`; FKs restrict deletion of the referenced evidence. No row is written for unclassified legacy cases; they stay on the current path (requirement 8).

**`case_review_requests`** — review lifecycle per required case:

| Column | Purpose |
|---|---|
| `review_request_id` VARCHAR(64) PK | Stable identifier. |
| `tenant_id` VARCHAR(64) | Tenant ownership. |
| `evaluation_run_id` VARCHAR(64) FK `evaluation_runs` | Run. |
| `case_id` VARCHAR(64) FK `evaluation_cases` | Case. |
| `required_level` VARCHAR(16) NOT NULL | `GENERAL` or `EXPERT`. |
| `status` VARCHAR(32) NOT NULL | `PENDING`, `COMPLETED`, `EXPIRED` or `UNAVAILABLE`. |
| `reviewer_actor` VARCHAR(255) NULL | Actor label from the tenancy context; null when unavailable/unassigned. |
| `requested_at`, `expires_at`, `completed_at` | Timestamps; expiry is recorded, never inferred from wall-clock at read time. |
| `review_outcome` VARCHAR(16) NULL | `PASS` or `FAIL` when completed; null otherwise. |
| `reason_codes` JSON NOT NULL default `[]` | Why the request was created or ended. |

A partial unique index should allow at most one open (`PENDING`) request per `(evaluation_run_id, case_id)`; completed/expired rows remain for audit. When review state changes, a new `case_outcomes.revision` is written (same `case_outcome_version`, incremented `revision`) so the decision always points at the exact outcome snapshot it consumed.

Migration requirements:

- Add the SQL file as package data and update the migration expectations manifest; `expectations.json` is generated from applying migrations to an empty PostgreSQL database (`src/ai_eval_platform/migrations/expectations.py:19-25`). Regeneration requires `DATABASE_URL` and is BLOCKED without it.
- Add 0021 to the migration bootstrap expectation (the live test list ends at `0020_statistical_gate_evidence.sql` at `tests/integration/test_postgres_migration_bootstrap.py:358`).
- The API does not apply migrations at startup; the migration runner does (project invariant; `ai-eval-platform-migrate --check` requires `DATABASE_URL`).
- Add ORM models with the same table names/columns and a SQLite parity test, following existing storage migration tests.
- Add repositories for insert-only outcome snapshots and review lifecycle updates.

---

## 4. Axes, derived `case_outcome` and reason codes

This section defines how the separate axes combine for a classified case. The four `case_outcome` values are fixed by requirement 5: `PASS`, `FAIL`, `REVIEW_REQUIRED`, `INCONCLUSIVE`. The axis vocabularies below are proposed names where the brief does not fix an enum; the fixed values `SUPPORTED / CONTRADICTED / NOT_SUPPORTED / AMBIGUOUS` from requirement 1 are used verbatim for per-claim judgments.

### 4.1 Axis vocabularies and derivation

**`measurement_status`** — whether the measurements needed for the case are trustworthy:

- `MEASURED` — every result the run produced for the case is a usable success measurement (for score metrics, finite and within declared bounds, matching `_measurement_is_usable` at `release/service.py:3197-3227`; result status read via `measurement_status` at `evaluation/domain.py:17-40`).
- `UNAVAILABLE` — a required input/metric is unavailable, missing or identifier-only (for example groundedness at `evaluation/evaluators/groundedness.py:44-75`), or the run has no result for the case.
- `ERROR` — any evaluator/judge error, non-numeric or non-finite output, malformed metrics payload, or invalid result status (`groundedness.py:95-138`; `evaluation/domain.py:17-40`).
- `PARTIAL` — some required metrics measured and at least one unavailable/error. It is not `MEASURED`; any of `UNAVAILABLE`, `ERROR`, `PARTIAL` is measurement untrusted.
- If multiple non-measured states occur, `ERROR` dominates `UNAVAILABLE` dominates `PARTIAL`, and any of them prevents PASS/FAIL (requirement 4: measurement error is never PASS/FAIL).

**`judgment`** — the evaluator's case-level verdict from trusted measurements:

- Per-claim values: `SUPPORTED`, `CONTRADICTED`, `NOT_SUPPORTED`, `AMBIGUOUS` (requirement 1). These come from the new judgment contract described in section 10 option (a); existing deterministic pass/fail metrics map to case-level `SUPPORTED` / `NOT_SUPPORTED` (or their own deterministic verdict recorded in details) as the owner confirms.
- Case-level aggregation: any claim `CONTRADICTED` or `NOT_SUPPORTED` → case-level failure judgment (both are failures; record all verdicts and both reason codes if both occur); else any claim `AMBIGUOUS` → case-level `AMBIGUOUS`; else all claims `SUPPORTED` → case-level `SUPPORTED`; no claim-level verdict and no deterministic result → `NONE`.
- **Groundedness ≠ correctness:** `SUPPORTED` only means the answer's claims are supported by the retrieved context, not that the answer is truthful or correct against the world. Correctness against a reference is the separate `verification_status` / deterministic metric axis; a supported answer can still fail verification.

**`verification_status`** — whether correctness was verified independently of the support judgment:

- `VERIFIED` — a reference or derivable check established the answer's correctness (for example an exact-match/reference check where `reference_available` or `derivable` is true and the check was run successfully).
- `NOT_VERIFIED` — verification was possible but no passing verification was established (including a deterministic mismatch or missing check result).
- `NOT_VERIFIABLE` — static `reference_available=false` and `derivable=false`, or the dynamic evidence needed for verification is `ABSENT` / `TRUNCATED_UNKNOWN`.
- `NOT_REQUIRED` — the case is not required to have independent correctness verification; only applies where the static classification and policy permit it (for example LOW risk, `review_requirement=NONE`, trusted support judgment enough to PASS). The exact conditions for `NOT_REQUIRED` are an owner confirmation item.
- Verification never sees evaluator output during classification; it is computed after measurement from static classification plus the verification result.

**`review_status`** — as defined in section 3.4: `NOT_REQUIRED`, `PENDING`, `COMPLETED_PASS`, `COMPLETED_FAIL`, `UNAVAILABLE`, `EXPIRED`.

**Static/dynamic inputs used**:

- `risk` and `review_requirement` determine whether review is required: effective review is required when `risk=HIGH` or `review_requirement in {GENERAL, EXPERT}`.
- `reference_available` and `derivable` determine whether verification is possible.
- `context_evidence` contributes to measurement trust (`ABSENT` causes context-dependent measurement unavailable; `TRUNCATED_UNKNOWN` makes support evidence untrusted) and verification availability.
- `reviewer_available` maps to review status `UNAVAILABLE` when review is required and no reviewer exists.
- `EVALUATION_RUN` / case results and evaluator manifests contribute measurement/judgment evidence only, never classification.

### 4.2 Full decision table

The table is ordered; the first matching row determines the derived `case_outcome` for a classified case. Each row's reason codes are persisted in `reason_codes` and traceable in decision details.

| Order | Condition (first match) | `case_outcome` | Reason codes |
|---|---|---|---|
| 1 | `measurement_status = ERROR` (including malformed/non-finite output) | `INCONCLUSIVE` | `measurement_error` |
| 2 | `measurement_status` is `UNAVAILABLE` or `PARTIAL` or missing result | `INCONCLUSIVE` | `measurement_unavailable` |
| 3 | `context_evidence = TRUNCATED_UNKNOWN` with no trusted full evidence | `INCONCLUSIVE` | `context_evidence_truncated_unknown`, `measurement_untrusted` |
| 4 | Judgment comes from an unvalidated LLM judge (recommended owner decision 2, option A) | `INCONCLUSIVE` | `judge_unvalidated`, `measurement_untrusted` |
| 5 | Trusted judgment has `CONTRADICTED` or `NOT_SUPPORTED` (and HIGH-risk conflict resolved per owner decision 3) | `FAIL` | `judgment_contradicted` / `judgment_not_supported` |
| 6 | `judgment = AMBIGUOUS` | `REVIEW_REQUIRED` if reviewer available; `INCONCLUSIVE` if reviewer unavailable/expired | `judgment_ambiguous`; plus `reviewer_unavailable` / `review_expired` |
| 7 | Verification required and `verification_status` is `NOT_VERIFIED` or `NOT_VERIFIABLE` (including context `ABSENT` or no reference/derivable path) | `REVIEW_REQUIRED` if review required and available; otherwise `INCONCLUSIVE` | `verification_not_verified` / `verification_not_verifiable`; `context_evidence_absent` when applicable |
| 8 | Review required (`risk=HIGH` or `review_requirement` GENERAL/EXPERT) and status `PENDING` | `REVIEW_REQUIRED` | `review_required_high_risk` / `review_required_general` / `review_required_expert`, `review_pending` |
| 9 | Review required and status `UNAVAILABLE` (no reviewer) | `INCONCLUSIVE` | `reviewer_unavailable` |
| 10 | Review required and status `EXPIRED` | `INCONCLUSIVE` (recommended; never PASS) | `review_expired` |
| 11 | Review required and status `COMPLETED_FAIL` | `FAIL` | `review_failed` |
| 12 | Measurement `MEASURED`, trusted judgment `SUPPORTED` (or deterministic pass), verification `VERIFIED` or `NOT_REQUIRED`, review `NOT_REQUIRED` or `COMPLETED_PASS` | `PASS` | `all_checks_passed` |
| 13 | Any remaining inconsistent state (for example unknown enum value at runtime) | `INCONCLUSIVE` | `case_outcome_indeterminate` |

Notes on the table:

- Rows 1–3 enforce requirement 4's "measurement error never PASS/FAIL" and requirement 1's "INCONCLUSIVE means measurement untrusted": untrusted measurement short-circuits to INCONCLUSIVE regardless of any review availability.
- Row 4 is the owner-decided handling of an unvalidated LLM judge (section 10 owner decision 2). If the owner chooses the literal-FAIL option, row 5 would take `NOT_SUPPORTED` from an unvalidated judge and the outcome becomes FAIL; that must be an explicit recorded owner decision, not a default.
- Row 5 implements requirement 1's `NOT_SUPPORTED` → FAIL for trusted judgments. The interaction with requirement 6 for HIGH risk is owner decision 3; the default table reflects the recommended reading that a trusted failure fails without needing a reviewer, while review remains required before PASS.
- Rows 6–11 enforce review availability and expiry: `UNAVAILABLE` and `EXPIRED` never PASS; `PENDING` is `REVIEW_REQUIRED`; completed PASS only proceeds to row 12 when all other axes pass.
- Requirement 4's axes remain separately readable in `case_outcomes` even when the derived outcome is the same; for example two `INCONCLUSIVE` cases can differ in `measurement_status=ERROR` versus `review_status=UNAVAILABLE`, and the reason codes preserve that difference.
- `unclassified` is not a fifth `case_outcome`. It is the absence of `case_classification`; such cases never enter this table and keep the legacy path (requirement 8; section 2.9).

### 4.3 Reason code contract

Reason codes are stable lowercase identifiers recorded in `case_outcomes.reason_codes` and copied into release decision details as evidence, not translated into free text only. The initial vocabulary is the union of the codes in the decision table; adding a code is a change to the outcome derivation version (`case_outcome_version`) and needs a test covering the affected row. The code list is closed in code/tests so an unknown code cannot be invented by a caller.

---

## 5. From case outcomes to an execution and release decision without changing Phase 2c 3.0.0

### 5.1 Where case outcomes are computed

- `cases/outcomes.py` (proposed) computes case axes and `case_outcome` for classified cases from persisted state only: the finalized case metadata (`EvaluationCase.metadata_json`, verified through the dataset hash), persisted `EvaluationResult` rows (`storage/models.py:668-720`), evaluator manifests (`evaluator_manifests` / `EvaluationResult.evaluator_manifest_hash`), snapshotted `context_evidence` and review state. It never calls an LLM or evaluator.
- The computation runs after an evaluation run can be read (for example when a run completes or when a decision needs the outcome; no new background thread is added to the API, consistent with project invariants). It writes an append-only `case_outcomes` snapshot with a content hash (section 3.5).
- A review completion or expiry writes a new `case_outcomes.revision` referencing the same measurements and classification; it does not rewrite the old snapshot. No retroactive rewriting of historical decisions happens.

### 5.2 Decision semantics version: keep 3.0.0 unchanged, introduce 4.0.0 later

Phase 2c's `3.0.0` gate is left exactly as planned: its catalog, statistical rules, thresholds and decision meaning are not changed by Phase 2b (`docs/reports/R10_phase2c_plan.md:202-238`, `:442`, `:489-518`). Case classification/outcome rules change decision meaning, so they need their own later decision semantics version. Proposed: **`4.0.0`**, subject to owner confirmation (section 10).

- **Corrected (live):** Phase 2c shipped the selection of the semantics version from the pinned rules (`policy/engine.py:804`, `:863`, `:871`, `:1582`; planned at `docs/reports/R10_phase2c_plan.md:39`, `:221-230`), so 2.0.0 policies keep producing 2.0.0 decisions. Phase 2b depends on that selection mechanism and does not implement a competing mechanism or alter 3.0.0 behavior.
- Add `4.0.0` only as a later catalog version (`policy/rule_catalog.py` pattern at `:176-180`; supported set at `:68-74`) (3.0.0 has shipped; its catalog is `:161-174`). Do not add case-outcome rules to 1.0.0, 2.0.0 or 3.0.0 catalogs.
- Decisions are stamped with the version selected from the pinned rules (`policy/engine.py:1582`), and decisions persist their version (`storage/models.py:588`; `release/service.py:2558`, `:2615`). Historical decisions remain readable under their original versions; no backfill or re-evaluation is planned.

### 5.3 Mapping case outcomes to execution precedence

Requirement 5 fixes both the case outcomes and the execution precedence `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED`. The existing engine already implements that precedence ordering for policy outcomes (`policy/rule_catalog.py:76-81`; `policy/engine.py:1571-1572`). In the proposed `4.0.0` catalog, add `4.0.0`-only rules (names are proposals; categories/priorities are owner-confirmable):

| Trigger from classified cases in the candidate execution | New 4.0.0 rule (proposed id) | Policy outcome | Precedence effect |
|---|---|---|---|
| At least one case `case_outcome = FAIL` | `case_outcome_failed` | `BLOCKED` | Highest; wins over REVIEW/INCONCLUSIVE/ALLOWED. |
| No FAIL, at least one case `REVIEW_REQUIRED` | `case_review_required` | `REVIEW` | Wins over INCONCLUSIVE/ALLOWED. |
| No FAIL/REVIEW_REQUIRED, at least one case `INCONCLUSIVE` | `case_outcome_inconclusive` | `INCONCLUSIVE` | Wins over ALLOWED. |
| No FAIL/REVIEW_REQUIRED/INCONCLUSIVE (all classified cases PASS) and all existing 3.0.0 gates satisfy | existing `all_requirements_satisfied` / 4.0.0 acceptance rule | `ALLOWED` | Only when no other rule matched. |

- `all_requirements_satisfied` already matches only when no other rule matched (`policy/engine.py:1549-1568`); adding the three rules preserves the "no other finding → ALLOWED" pattern.
- The result is deterministic precedence: any FAIL blocks; otherwise any review requirement yields REVIEW; otherwise any untrusted/inconclusive case yields INCONCLUSIVE; only all-PASS plus the other 3.0.0/4.0.0 gates yields ALLOWED. This satisfies requirement 5 without relying on run pass-rate counters.
- This changes the existing 2.0.0 mapping: therein failed cases are REVIEW (`candidate_case_failures` at `policy/rule_catalog.py:120`, `policy/engine.py:1359-1369`) and can also block via pass-rate regression (`:1058-1072`). Do not alter that behavior for 2.0.0 or 3.0.0; it exists only in the later 4.0.0 catalog.

### 5.4 Release service integration and evidence binding

The release decision path is the integration point, not a new side channel:

- `ReleaseEvaluationService` builds the candidate/baseline `PolicySubject` from persisted state (`release/service.py:2456-2497`) and calls `evaluate_release_policy` (`:2492-2497`). For a `4.0.0` decision, it reads verified `case_outcomes` snapshots for the candidate's classified cases (latest revision per `(run, case, outcome_version)`), verifies each content hash and the dataset content hash (`verify_finalized`), and adds case outcome summaries/digests to the subject and decision details.
- The evidence snapshot context is built at `release/service.py:1989-2005` and hashed (`release/domain.py:60-117`; bundle scope `storage/models.py:1118-1151`). The 4.0.0 path adds case-outcome evidence references and a deterministic digest to that context (in the same way `reliability_evidence_hash` is included at `:2002-2004`), so a decision is bound to the exact case classification/outcome evidence it used. Decision details (`:2564-2619`) record case outcome summaries, reason codes, review references, rule findings (`policy/rule_catalog.py:225-262`) and the 4.0.0 semantics version.
- On re-verification, the same integrity pattern as reliability evidence (`release/service.py:2226-2233`) applies: recompute/verify outcome rows against persisted results and classification metadata; refuse to decide if an outcome snapshot was altered or references a different dataset content hash/manifest.
- `PolicySubject` gains optional fields with empty/default values for old semantics (for example case outcome counts/digest and a tuple of outcome summaries), so 2.0.0/3.0.0 subjects are unchanged. Do not add new fields to `PolicyRules` without addressing hash preservation: `rules_content_hash` hashes the full `model_dump(mode="json")` (`policy/engine.py:800-801`), which the Phase 2c plan already flags as a compatibility hazard (`R10_phase2c_plan.md:38`). Any 4.0.0 configuration must be omitted from the dump when absent or confined to 4.0.0, with a test that existing policy hashes are unchanged.
- Run counters and metric aggregates remain as they are for old semantics: `_metrics_for_version` sums `total_cases/passed_cases/failed_cases` (`release/service.py:2780-2803`), pass rate is `passed/total` (`:3190-3194`), metric measurements come from result rows (`:2821-2906`), case coverage from result rows (`:3021-3103`). In 4.0.0, case outcome rules decide from persisted case outcomes, not from run counters; existing counters remain descriptive/compatibility data. Unclassified legacy cases continue to feed the current counters and current rules (requirement 8), subject to the mixed-dataset owner decision in section 10.

### 5.5 Review completion and decision recomputation

- A review request's `COMPLETED_PASS` / `COMPLETED_FAIL` / `EXPIRED` transition updates the review record and appends a new `case_outcomes.revision`. It does not mutate a `PolicyDecision` that was already stored (decisions are persisted at `release/service.py:2548-2620` and `PolicyDecision` rows carry `decided_at`; bundles are insert-only by design per `storage/models.py:1118-1126`).
- If a decision must be recomputed after review, it follows the existing decision identity rules: the unique constraint on `(evidence_bundle_id, policy_version_id)` (`storage/models.py:565-572`) means a new decision needs an appropriate new bundle or the existing idempotent/replay path, not in-place mutation. The plan does not add automatic re-decision; whether review completion triggers a new decision is an operational/owner decision recorded in section 10.
- Review expiry is evaluated from stored timestamps and produces a new snapshot with `review_status=EXPIRED` and outcome `INCONCLUSIVE` (never PASS), not a silent read-time reinterpretation.

---

## 6. Preservation: dataset hash, evaluator identity, run reuse, past results and decisions

### 6.1 Dataset hash and legacy data

- The canonical dataset hash already includes the whole `metadata_json` object (`datasets/lifecycle.py:41-59`, `:62-92`). No hash-format change is needed to cover `risk`, `reference_available`, `derivable` and `review_requirement`; storing them in the reserved object changes the hash and forces a new dataset version per requirement 2.
- A finalized dataset is immutable (`storage/repositories.py:1719-1733`, `:1754-1776`; `datasets/lifecycle.py:182-186`) and its hash is verified on read (`datasets/lifecycle.py:206-242`). Changing a risk label in place on a finalized version must fail; the only valid route is a new dataset version with a new hash. Existing release coverage already verifies finalized datasets (`release/service.py:3062-3063`).
- Legacy datasets without the new key remain `UNCLASSIFIED` and keep both their existing hashes and their existing behavior (requirement 8). No migration edits existing `metadata_json`.

### 6.2 Evaluator identity and run reuse under the chosen groundedness contract

The two groundedness options in section 10 affect identity and reuse differently:

- **Option (a): new per-claim output schema.** A new prompt/schema means a new `OUTPUT_SCHEMA_VERSION`, implementation version and prompt template hash in the evaluator manifest (`evaluation/engines/groundedness_judge.py:56-58`, `:173-196`). `EvaluatorManifest.manifest_hash` covers the canonical manifest payload (`evaluation/manifest.py:61-66`), and the evaluator set hash covers the per-metric manifest hashes (`manifest.py:154-162`). Therefore:
  - The evaluator is a new identity; its manifest hash and evaluator set hash change.
  - Existing runs were recorded with the old evaluator set hash (`EvaluationRun.evaluator_set_hash` at `storage/models.py:656`, set at `evaluation/plan_executor.py:590`). Resume/reuse requires an exact match (`evaluation/plan_executor.py:838-850`, comparison at `:846-847`), so old groundedness runs are not reused under the new contract. The existing test pattern for a changed evaluator set is `tests/evaluation/test_plan_executor.py:659-677`.
  - Old `EvaluationResult` rows stay under their original `evaluator_manifest_hash` (`storage/models.py:716`; `evaluation/result_mapper.py:53-84`). They carry a scalar score and `passed=None`; they cannot be reinterpreted as per-claim verdicts because the claims and verdicts were never recorded. New results require a new run with the new evaluator manifest.
  - Because `EvaluationResult` is unique on `(evaluation_run_id, case_id, metric_name)` (`storage/repositories.py:1979`, `:1993-2037`), the new contract must use a new evaluation run rather than overwrite old rows in place.
- **Option (b): cutoff on the existing score.** Keeping the same manifest while changing the meaning of a score would make the manifest hash claim identical semantics while behavior changed, so reuse could silently consume results produced under the old contract. A cutoff therefore needs either a new evaluator identity (same consequences as option (a) for reuse) or a separately versioned case-judgment/config layer that explicitly records the cutoff and treats existing score rows as re-judged under that new version. Re-judging old score rows does not create per-claim evidence and cannot satisfy requirement 1's per-claim distinction. It also cannot be done silently as a backfill.

### 6.3 Past results and past decisions

- Existing results, run counters (`evaluation_runs.total_cases/passed_cases/failed_cases`, `storage/models.py:659-662`), and metric summaries are left untouched. The new `case_outcomes` table is additive.
- Existing decisions keep their stored `decision_semantics_version` (`storage/models.py:588`; `release/service.py:2558`, `:2615`), rule ids and evidence bundle hashes (`release/service.py:2548-2620`; `storage/models.py:1118-1151`). They are not recomputed or relabeled. Phase 2a explicitly lists retroactive re-evaluation/backfill of historical decisions as out of scope (`docs/reports/R10_phase2a_plan.md:381`).
- Phase 2c `3.0.0` decisions and behavior are unchanged by Phase 2b. `4.0.0` decisions are produced only for policies pinned to 4.0.0 after the owner approves that version; all earlier semantics versions retain their original catalogs and meaning.
- Decision idempotency constraints remain: one decision per `(evidence_bundle_id, policy_version_id)` (`storage/models.py:565-572`), and release service compares existing decision semantics before reuse (`release/service.py:2510-2544`, `:2635-2660`). A new 4.0.0 path must preserve that behavior rather than mutating existing decision rows.
- Consumers: after 3.0.0 ships, Phase 2c owner decision 9 has the deployer and release route accept `{2.0.0, 3.0.0}` (`docs/reports/R10_phase2c_plan.md:469`, `:500`), which has shipped (`deployment/deployer.py:70-76`, `api/release_routes.py:507-513`). Adding `4.0.0` later requires a separate owner decision and explicit acceptance in those consumers; otherwise a 4.0.0 ALLOWED decision is reported as failed/refused deployment. This plan does not change the 3.0.0 gate or its consumer change.
- Policy content hashes: `rules_content_hash` hashes the full serialized `PolicyRules` (`policy/engine.py:800-801`). Any new rules/config for 4.0.0 must not change existing 2.0.0/3.0.0 rule hashes; add config only in a way that old serialized rules are byte-identical (for example fields defaulted and excluded when absent, as the Phase 2c plan notes at `R10_phase2c_plan.md:38`), with tests pinning existing hashes.

---

## 7. Tests (failing first) and architecture guards

All tests listed here are proposals to implement in later slices. They were not run for this plan. Every behavior test is written first and expected to fail against the current snapshot (typically a missing module/symbol or the current scalar judge behavior), then passes after the slice change. No existing test may be weakened, deleted or skipped.

### 7.1 Groundedness loophole and new judgment contract

Required failing-first tests:

1. **Prove the current loophole (characterization test).** With a stub judge returning a readable scalar for an unsupported answer (for example `0.0` and `0.4`, contexts present), `GroundednessEvaluator.evaluate` returns `SUCCESS` with `passed=None` (`evaluation/evaluators/groundedness.py:142-152`), `_summarize` puts the case in `no_verdict` with `failed_cases == 0` (`evaluation/service.py:71-85`), and a decision does not trigger `candidate_case_failures` (`policy/engine.py:1359-1369`). This test pins the exact gap in requirement 1.
2. **Per-claim verdict schema under option (a).** The judge returns claim-level verdicts `SUPPORTED`, `CONTRADICTED`, `NOT_SUPPORTED`, `AMBIGUOUS`; a scalar-only reply is rejected under the new schema; unknown/missing verdicts are errors; an unparseable reply stays `ERROR` (not PASS/FAIL). Manifest exposes a new output schema/implementation/prompt hash; the manifest hash differs from the old `unit_interval_score/1` manifest, and a run with the old evaluator set hash is not reused.
3. **Requirement 1 outcomes.** For a trusted judge, a claim absent from context (`NOT_SUPPORTED`) produces case `FAIL`, never `INCONCLUSIVE`, even if the scalar score would have been high or partial; `CONTRADICTED` also fails; all `SUPPORTED` does not by itself assert correctness against a reference (verification remains separate); `AMBIGUOUS` follows the owner-approved row of section 4.2.
4. **Unvalidated LLM judge decision.** If the owner chooses option A, an unvalidated judge's `NOT_SUPPORTED` yields measurement untrusted → `INCONCLUSIVE`, never `FAIL` and never `PASS`; if the owner chooses another option, the corresponding test pins that option and records the release effect. There must be no default behavior that silently blocks or allows.
5. **No invented cutoff.** If option (b) is chosen instead, tests must require the cutoff to be explicitly configured (no default constant silently added); no cutoff value is asserted or defined by this plan.
6. **Dynamic condition derivation.** Untruncated context with retained text gives `context_evidence=PRESENT` despite the current always-`"unknown"` `evidence_retained` default; missing/identifier-only context gives `ABSENT`; truncated or retention-unknown context gives `TRUNCATED_UNKNOWN` and cannot yield `PASS` (section 2.4).

### 7.2 Axes and decision table

Table-driven tests cover every row of section 4.2 and the required invariants:

- `measurement_status=ERROR` (and malformed/non-finite result) yields `INCONCLUSIVE`, never PASS or FAIL, whatever the other axes say.
- `UNAVAILABLE`/`PARTIAL`/missing measurement yields `INCONCLUSIVE`, never PASS or FAIL.
- `review_status=UNAVAILABLE` and `review_status=EXPIRED` never yield PASS.
- `HIGH` risk always requires review; with no reviewer available the outcome is `INCONCLUSIVE` (subject to owner decision 3 if the case is already a trusted FAIL); with a reviewer available and pending it is `REVIEW_REQUIRED`.
- `GENERAL` and `EXPERT` review requirements behave as configured; `COMPLETED_PASS` can proceed only through the final pass row; `COMPLETED_FAIL` yields `FAIL`.
- Static `reference_available`/`derivable` plus `verification_status` produce the expected verification outcomes; UNVERIFIED/NOT_VERIFIABLE cannot silently pass when verification is required.
- Unclassified cases never enter this table and keep the legacy path (requirement 8).

### 7.3 Dataset hash and immutability tests

Extend the existing dataset lifecycle tests (`tests/datasets/test_dataset_lifecycle.py:383-443` includes deterministic hash/change and mismatch tests):

- `compute_content_hash` changes when any of `risk`, `reference_available`, `derivable`, `review_requirement` changes.
- Adding `case_classification` to metadata changes the hash; a case with no key has exactly the same hash as before (legacy preservation).
- Finalization validates the classification object strictly: rejects unknown fields, missing fields, wrong types, unknown enum values and partial objects; accepts absent key as `UNCLASSIFIED`.
- A finalized dataset's case metadata cannot be updated; `verify_finalized` rejects a changed risk label on the old version; changing a label requires a new dataset version and produces a different hash.
- If the owner approves mixed datasets, test the chosen mixed behavior; otherwise test rejection/no-silent-mixing.

### 7.4 Requirement 7 architecture and isolation tests

Following the AST pattern in `tests/ingestion/test_architecture.py:27-69`:

- **Classification never sees evaluator output:** `cases/classification.py` must not import any module that holds evaluator output/results — forbid `ai_eval_platform.evaluation.engines`, `ai_eval_platform.evaluation.evaluators`, `ai_eval_platform.evaluation.service`, `ai_eval_platform.evaluation.result_mapper`, `ai_eval_platform.evaluation.plan_executor`, or result repositories. Its public API accepts only static metadata (test calling it with metadata only; no results parameter).
- **Evaluators never see risk labels:** forbid imports of the classification/cases-outcome package from `evaluation/evaluators/*.py`, `evaluation/engines/*.py`, `evaluation/target_builder.py` and `evaluation/domain.py`; at runtime build a target/criteria from a classified case and assert no classification key/value appears in `EvaluationCriteria`, `EvaluationTarget` or serialized target input. Only `evaluation_criteria` is read (`evaluation/domain.py:238-241`, `:249-252`; `target_builder.py:182-199`).
- **No LLM classifies cases:** classification/validation imports no LLM/model/HTTP/engine client and contains no call to a `generate`/model method; classification is a pure function of the static metadata mapping.
- **Outcome derivation reads results but does not leak into evaluators:** `cases/outcomes.py` may read persisted results/storage but must not be imported by evaluator modules or target builder; AST graph asserts the one-way direction.

### 7.5 Persistence, migration and release integration tests

- **Migration 0021:** SQL file present, checksum/expectations manifest entry, ORM parity, table/column/FK/unique constraints; applying on SQLite-backed unit migrations; PostgreSQL application requires `DATABASE_URL` and is otherwise NOT TESTED/BLOCKED (never faked).
- **Case outcome repository:** insert-only revision per `(run, case, version)`; content hash detects altered payload; latest revision selected deterministically; review request open-uniqueness; expiry transition writes new revision, not overwrite; historical rows remain readable.
- **Decision semantics:** 4.0.0 catalog only adds the proposed case-outcome rules and preserves `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED`; 2.0.0 and 3.0.0 golden behavior tests remain unchanged; unclassified legacy datasets produce the same decisions as before; `rules_content_hash` values for existing policies are unchanged; Phase 2c 3.0.0 tests unchanged.
- **Release evidence binding:** 4.0.0 decision reads verified case outcomes, includes their digest in the evidence snapshot context/hash and details, refuses tampered outcome rows or a dataset content mismatch, and does not derive case outcomes from run pass-rate counters.
- **Consumer semantics:** deployer/release route acceptance sets are asserted explicitly; 4.0.0 is accepted only after the owner decision and code change, and 3.0.0 behavior from Phase 2c is unchanged.

---

## 8. Small slices, files and verification commands

### 8.1 Proposed slices (none implemented here)

The owner decisions in section 10 gate the relevant slices. No slice may change the Phase 2c 3.0.0 gate.

| Slice | Scope | Files (proposed) | Focused verification (later, not run for this plan) |
|---|---|---|---|
| 1 | Static classification schema, strict validation, lifecycle integration, hash/immutability tests, classifier/evaluator isolation guards. | New `src/ai_eval_platform/cases/classification.py`; modify `datasets/lifecycle.py` validation call; tests `tests/cases/test_classification.py`, `tests/cases/test_classification_isolation.py`, `tests/datasets/test_dataset_lifecycle.py` additions. | `python -m pytest -q tests/cases tests/datasets` |
| 2 | Groundedness judgment contract per owner decision 1 (per-claim schema/manifest or explicitly chosen alternative), context `PRESENT/ABSENT/TRUNCATED_UNKNOWN` derivation, unvalidated-judge policy, manifest/identity/reuse tests. | Modify `evaluation/engines/groundedness_judge.py`, `evaluation/evaluators/groundedness.py`, possibly `evaluation/domain.py` / `evaluation/manifest.py`; tests `tests/evaluation/test_groundedness_judge.py`, `tests/evaluation/test_groundedness_prompt_template.py`, `tests/evaluation/test_plan_executor.py`, `tests/release/test_groundedness_satisfiable.py` additions. | `python -m pytest -q tests/evaluation tests/release/test_groundedness_satisfiable.py` |
| 3 | Pure axis derivation and decision table for classified cases (no persistence yet). | New `src/ai_eval_platform/cases/outcomes.py`; tests `tests/cases/test_case_outcomes.py`. | `python -m pytest -q tests/cases` |
| 4 | Migration 0021, ORM models/repositories, outcome snapshots/revisions, review lifecycle, expectations bootstrap. | New `src/ai_eval_platform/migrations/0021_case_outcomes.sql`; update `migrations/expectations.json`; `storage/models.py`, `storage/repositories.py`; update `tests/integration/test_postgres_migration_bootstrap.py`; storage/migration tests. | `python -m pytest -q tests/storage tests/migrations`; `ai-eval-platform-migrate --check` (needs `DATABASE_URL`) |
| 5 | 4.0.0 decision semantics after Phase 2c 3.0.0 and its version selection ship: catalog/rules, `PolicySubject`/engine wiring, release evidence snapshot/details binding, consumer acceptance after owner decision, docs. | `policy/rule_catalog.py`, `policy/engine.py`, `release/service.py`, `release/domain.py`, `api/release_routes.py`, `deployment/deployer.py` (owner-gated), `docs/policy/rules.md`, `docs/policy/semantics_changelog.md`, tests under `tests/policy`, `tests/release`, `tests/api`, `tests/deployment`. | `python -m pytest -q tests/policy tests/release tests/api tests/deployment` |
| 6 | Phase report with exact commands/labels and final full suite; no retroactive backfill. | `docs/reports/R10_phase2b_slice1.md` (later report, not this plan). | Full suite, import check, migration check. |

Slice ordering constraints:

- Slice 2 depends on owner decisions 1 and 2; slice 5 depends on Phase 2c's 3.0.0 semantics-version selection landing and on owner confirmation of `4.0.0` plus consumer acceptance. Do not implement slice 5 by editing 3.0.0.
- Migration 0021 is only needed for outcome/review persistence (slice 4); static classification itself requires no schema migration because it is stored in existing `metadata_json` and already hashed. Do not create a migration that rewrites case metadata.
- Keep code comment-free per project working agreement; explanations belong in documentation and tests have descriptive names/docstrings as in existing tests.
- No new locked event type is required by this plan; if any later design needs one, it must update `tests/contract/test_event_type_locking.py` explicitly (project invariant).

### 8.2 Verification commands and honest labels for later slices

Every slice must be reported in a later slice report with labels `TESTED AND PASSED`, `TESTED AND FAILED`, `INSPECTED ONLY`, `NOT TESTED` or `BLOCKED`, using outputs recorded after the final change:

- Focused suites listed in the slice table, then full suite: `python -m pytest -q --tb=short -rs`.
- Packaging import check after package/module changes: `python -m tools.packaging.import_check`.
- Migration check when 0021 exists: `ai-eval-platform-migrate --check` (requires `DATABASE_URL`; without it, state BLOCKED, never claim PostgreSQL migration behavior from SQLite tests).
- Stateful tests need `DATABASE_URL`; Kafka variables from `.env.example` are needed only for Kafka tests and are not required by this work, but the full suite must be reported honestly: tests that skip without env are not proof of PostgreSQL behavior and CI treats skips as failure.
- Optional static check used in recent slices: `ruff check --isolated --select F401,F821` on changed Python files, plus the new AST import-graph tests.
- Baselines and environment anomalies (for example the pre-existing timing benchmark noted in `docs/reports/R10_phase2c_slice1.md`) must be reported separately from failures caused by the change; never weaken a test to get green.

---

## 9. Risks, limitations and out of scope

### 9.1 Risks and mitigations

| Risk | Evidence / cause | Mitigation in the plan |
|---|---|---|
| Implementing case outcome rules before Phase 2c's semantics-version selection changes 2.0.0/3.0.0 decisions. | Before Phase 2c the engine always used the current catalog; live it selects from the pinned rules (`policy/engine.py:804`, `:871`, `:1582`). A 4.0.0 catalog must be added through the same selection. | Slice 5 explicitly depends on Phase 2c; all new catalog/rule/engine behavior is confined to 4.0.0; golden tests pin 2.0.0/3.0.0 unchanged. |
| An unvalidated LLM judge silently blocks or allows a release. | Groundedness is an `llm_judge` (`groundedness_judge.py:173-196`); no judge validation registry exists yet; Phase 2c owner decision 6 treats gated LLM-judge metrics as UNMEASURABLE (`R10_phase2c_plan.md:357-359`, `:466`, `:497`). | Owner decision 2 in section 10; default recommendation routes unvalidated judgments to INCONCLUSIVE, never PASS or BLOCKED from that judgment alone; tests pin the chosen option. |
| Requirements 1 and 6 produce conflicting outcomes for a HIGH-risk trusted failure with no reviewer. | Requirement 1: `NOT_SUPPORTED` → FAIL never INCONCLUSIVE; requirement 6: HIGH risk no reviewer → INCONCLUSIVE. | Owner decision 3 in section 10; recommended reading distinguishes failing (trusted FAIL stands) from allowing (review required before PASS); tests cover the exact scenario. |
| `TRUNCATED_UNKNOWN` misclassifies every groundedness context. | `TruncationReport.evidence_retained` defaults to `"unknown"` and `judge()` never sets it (`groundedness_judge.py:115`, `:232-243`). | Section 2.4 rule plus tests for PRESENT/ABSENT/TRUNCATED_UNKNOWN; never treat the default alone as proof of truncation. |
| A scalar cutoff is invented or silently changes the meaning of old scores. | No cutoff requirement exists; old groundedness rows have `passed=None` (`groundedness.py:142-152`) and scalar output schema `unit_interval_score/1` (`groundedness_judge.py:58`). | This plan explicitly invents no cutoff; section 10 compares options and requires an explicit owner cutoff/versioning if (b) is chosen; evaluator identity/run-reuse effects stated in sections 6 and 10. |
| Static labels or review state leak into evaluators or influence classification from outputs. | Requirement 7; currently only `evaluation_criteria` is passed (`target_builder.py:182-199`; `domain.py:238-241`). | Separate pure classification module, no LLM imports, evaluator target tests, AST import-graph tests in section 7.4. |
| Finalized dataset mutation or hash drift around classification labels. | Finalized versions/cases are immutable and hash-verified (`datasets/lifecycle.py:168-242`; `storage/repositories.py:1719-1733`). | Classification fields in `metadata_json` inside the existing hash; test changed risk label requires new dataset version; no rewrites of legacy metadata. |
| Migration 0021 lacks generated expectations or fails PostgreSQL checksum parity. | Expectations manifest is generated from a real PostgreSQL apply (`migrations/expectations.py:19-25`); latest snapshot is 0019 and Phase 2c reserves 0020. | Number re-checked at implementation; regenerate manifest with `DATABASE_URL`; if unavailable report BLOCKED; SQLite parity tests do not claim PostgreSQL verification. |
| Policy hash changes for existing 2.0.0/3.0.0 policies. | `rules_content_hash` hashes full model dump (`policy/engine.py:800-801`); Phase 2c plan flags this (`R10_phase2c_plan.md:38`). | Keep new config absent/omitted for old semantics; tests pin existing policy hashes and 3.0.0 gate. |
| Hardcoded consumer version checks hide or reject 4.0.0 decisions. | Deployer accepts only `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` = `{2.0.0, 3.0.0}` (`deployment/deployer.py:70-76`; `policy/rule_catalog.py:74`); release route accepts `allowed` only for 2.0.0 and catalog-validated 3.0.0 (`api/release_routes.py:507-513`). | Separate owner decision after Phase 2c's `{2.0.0, 3.0.0}` change; extend accepted set with catalog validation for 4.0.0; 3.0.0 unchanged. |
| Review state cannot be assigned or expired without a reviewer model/SLA. | No per-case review table or user model in storage (`storage/models.py:559-720`); tenancy exposes an Actor context (`tenancy/context.py:29-30`). | Owner decision on identity/expiry; store explicit actor label/timestamps/status; never infer expiry as a silent default. |
| Mixed classified/unclassified datasets under 4.0.0 behave unpredictably. | Requirement 8 preserves legacy behavior; current summary uses four buckets (`evaluation/service.py:55-85`). | Owner decision on mixed handling; default recommendation rejects silent mixing; all-unclassified datasets keep current behaviour. |
| Review completion mutates or duplicates historical decisions incorrectly. | Decision unique on `(evidence_bundle_id, policy_version_id)` (`storage/models.py:565-572`); decisions/bundles are persisted evidence. | Append-only outcome revisions; historical decisions untouched; no automatic re-decision; review completion path follows explicit owner decision and existing unique constraints. |
| Groundedness is treated as correctness. | Judge grades support by context (`groundedness_judge.py:64-84`); requirement 1 explicitly says groundedness ≠ correctness. | Separate `judgment` (support) from `verification_status` (reference/derivable correctness); PASS requires both policy-relevant axes; tests assert supported-but-unverified is not silently correct. |

### 9.2 Limits of this plan

- This is **INSPECTED ONLY**: no code, tests, migrations, expectations, or docs other than this file were changed; no command that mutates the environment was run.
- New enum/vocabulary names not fixed by the brief (measurement/verification/review axis values, reason codes, wrapper key, rule ids) are proposals and require the owner confirmations in section 10.
- Semantics version `4.0.0` and migration number `0021` are proposals/dependencies; Phase 2c's `3.0.0` gate and its reserved `0020` migration are not modified.
- PostgreSQL and Kafka behavior are NOT TESTED. Any migration expectations regeneration or migration application is BLOCKED without `DATABASE_URL`.
- Exact release behavior of an unvalidated LLM judge and of the requirement-1/requirement-6 conflict is not decided here; section 10 presents options and recommendations and requires owner choices before implementation.

### 9.3 Out of scope

- Any implementation code, tests, migration, config change or other document edit.
- Running tests, applying migrations, installing packages, using Git, reading Git metadata, or printing secrets.
- Changing the Phase 2c statistical gate or any Phase 2c `3.0.0` behavior/catalog/rule.
- Retroactive re-evaluation, relabeling, or backfilling of historical decisions, results, run counters, or dataset metadata.
- Building an LLM judge validation registry (Phase 3), reviewer UI, user/identity system, SLA enforcement background job, or automatic deployment/re-decision workflow.
- Adding new locked event types or changing Kafka event payloads; changing the canonical dataset hash format; changing existing pass-rate/metric aggregation rules for 2.0.0/3.0.0.
- Designing the alternative cutoff value if the owner selects option (b): no value is assumed or supplied here.

---

## 10. Owner decisions and verification

Each decision lists options and a recommendation. None of these decisions is silently applied by the plan; implementation must record the owner's choice before the relevant slice.

### 10.1 Owner decision 1: groundedness judgment contract (per-claim verdicts vs cutoff)

The required comparison for section 2's lead finding:

| Criterion | (a) New judge output with per-claim verdicts `SUPPORTED / CONTRADICTED / NOT_SUPPORTED / AMBIGUOUS` and a new output schema + evaluator manifest | (b) Cutoff on the existing scalar score |
|---|---|---|
| What it can represent | Per-claim support, contradiction, absence and ambiguity; `NOT_SUPPORTED` (claim absent from context) is explicit and distinguishable from `CONTRADICTED` and `AMBIGUOUS`. Directly supports requirement 1. | One scalar in `[0,1]` (`groundedness.py:140-152`), aggregated across claims; cannot say which claim was absent, contradicted or ambiguous. A score below a cutoff only says "some support measure fell below a number"; it cannot distinguish `NOT_SUPPORTED` from `CONTRADICTED` or `AMBIGUOUS`. |
| Requirement 1 (`NOT_SUPPORTED` → FAIL, never INCONCLUSIVE) | Satisfied for trusted judgments through the claim-verdict mapping (with owner decision 2 for unvalidated judges). | At best approximates a binary pass/fail from a scalar; does not produce `NOT_SUPPORTED` judgments and cannot distinguish absence from contradiction. A low score is not proof the answer is unsupported per claim. |
| Cutoff value | No cutoff needed; the judge returns verdicts, not an invented threshold. | No value is given by any requirement; the owner must specify an explicit cutoff and its version/provenance. This plan does not invent or default one. |
| Evaluator identity | New prompt template hash, new `OUTPUT_SCHEMA_VERSION` (current is `"unit_interval_score/1"` at `groundedness_judge.py:58`), new implementation version and manifest (`:173-196`); manifest hash (`evaluation/manifest.py:61-66`) and evaluator set hash (`:154-162`) change. It is a visibly new evaluator identity. | If the same manifest is kept while adding a cutoff, the hash falsely claims identical semantics; unacceptable. To be honest, a cutoff needs a new evaluator identity (changes hashes like (a)) or a separately versioned case-judgment/config layer that records the cutoff and its meaning. |
| Run reuse | Old runs carry the old evaluator set hash; reuse requires exact match (`evaluation/plan_executor.py:590`, `:846-847`; test `tests/evaluation/test_plan_executor.py:659-677`), so old groundedness runs are not reused under (a). | With an unchanged identity, old runs could be reused and silently reinterpreted under the new cutoff (unacceptable). With a separately versioned judgment layer, old score rows can be re-judged, but that intentionally reuses old measurements under new semantics; with a new evaluator identity, no reuse as in (a). |
| Past results | Old rows remain stored with the old manifest and scalar score; they have no per-claim evidence and cannot become claim verdicts without new runs. Historical decisions remain untouched. | Old scalar rows could be re-scored/re-judged under a new version without new runs, which changes their meaning going forward; re-evaluation must be explicit and versioned, not a backfill. No per-claim evidence is created. |
| Release effect | Per-claim failures can feed the case outcome table and 4.0.0 rules; details retain raw reply/claims/truncation. | A case fails or passes based on an arbitrary threshold; risk of false PASS/FAIL and inability to audit which claim failed. |
| Cost/scope | Larger: new prompt, strict multi-claim parser, schema/manifest version, tests for every verdict, handle multi-claim judge errors fail-closed. | Smaller: reuses scalar parser/judge; but still needs explicit cutoff ownership, versioning, and cannot fulfill requirement 1's per-claim semantics. |

**Recommendation:** option (a). It is the only option that represents `NOT_SUPPORTED` separately from `CONTRADICTED`/`AMBIGUOUS` as requirement 1 demands. If the owner instead chooses (b), the owner must supply the cutoff and its versioning location; implementation must define no hidden default cutoff, must not reuse scalar results as if they had been measured under the new meaning without explicit versioning, and must test the consequences on evaluator identity, run reuse and past results described above.

### 10.2 Owner decision 2: what a `NOT_SUPPORTED` judgment from an unvalidated LLM judge may do to a release

Groundedness uses an `llm_judge` (`groundedness_judge.py:173-196`) and no judge validation registry exists yet (Phase 2c owner decision 6, `docs/reports/R10_phase2c_plan.md:466`, `:497`). Requirement 1 says `NOT_SUPPORTED` → FAIL, never INCONCLUSIVE; requirement 1 also says INCONCLUSIVE means measurement untrusted. The owner must choose what an unvalidated judge's `NOT_SUPPORTED` does:

- **Option A (recommended): treat it as untrusted measurement → `INCONCLUSIVE`.**
  - Case outcome: INCONCLUSIVE (`judge_unvalidated`, `measurement_untrusted`); never PASS, never FAIL from that judgment alone.
  - Release effect: in proposed 4.0.0, the case triggers the INCONCLUSIVE rule only (execution INCONCLUSIVE if no FAIL/REVIEW dominates; never ALLOWED from an untrusted measurement). It does not become BLOCKED from an unvalidated judge's `NOT_SUPPORTED`. Existing 2.0.0/3.0.0 paths are not changed by this decision; their score behavior remains based on `passed=None`/thresholds as today.
  - Rationale: matches requirement 4's "measurement error never PASS/FAIL", requirement 1's definition of INCONCLUSIVE as untrusted measurement, and Phase 2c owner decision 6's fail-closed treatment of unvalidated LLM judges. It prevents an unvalidated model from blocking a release, at the cost of not using it to fail until validation exists.
  - Limitation: requirement 1's literal "`NOT_SUPPORTED` → FAIL never INCONCLUSIVE" is deferred until a judge validation registry exists (Phase 3), then validated NOT_SUPPORTED maps to FAIL per section 4.2 row 5.
- **Option B: literal FAIL (blocks through case-fail rules).**
  - Case outcome: FAIL (`judgment_not_supported`, plus `judge_unvalidated` limitation).
  - Release effect: in proposed 4.0.0, `case_outcome_failed` → execution BLOCKED (highest precedence). If wired into current 2.0.0 behavior, failing a case would affect `candidate_case_failures` → REVIEW (`rule_catalog.py:120`, `engine.py:1359-1369`) and potentially `pass_rate_regression` → BLOCKED (`engine.py:1058-1072`); this plan does not wire it into 2.0.0.
  - Risk: a false `NOT_SUPPORTED` from an unvalidated external model can block a release; owner explicitly accepts that risk and records the judge is unvalidated.
- **Option C: route to human review.**
  - Case outcome: `REVIEW_REQUIRED` when a reviewer is available; `INCONCLUSIVE` when unavailable/expired.
  - Release effect: execution REVIEW (because REVIEW > INCONCLUSIVE) if reviewer available; human review decides PASS/FAIL; no unreviewed block or allow from the judge. Does not directly satisfy requirement 1's "not INCONCLUSIVE" wording for the no-reviewer case.
- **Option D: ignore the unvalidated judgment and fall back to a score threshold/allow path — rejected.**
  - Ignoring an unvalidated judgment so a release can be ALLOWED is a silent allow; letting it only block is a silent block. Both violate "do not silently let it block or allow". This option should not be chosen without a separate explicit rule; it is listed to be rejected.

**Recommendation:** Option A until a judge validation registry exists, then validated `NOT_SUPPORTED` → FAIL per requirement 1; combined with option (a) from decision 1. Record the selected option in the implementation report and tests.

### 10.3 Owner decision 3: HIGH-risk trusted failure with no reviewer (requirements 1 and 6 conflict)

- **Option A (recommended):** a trusted `NOT_SUPPORTED`/`CONTRADICTED` is a `FAIL` without needing a reviewer; HIGH-risk review is required before `PASS`/release. With no reviewer on an otherwise pass-eligible HIGH-risk case, the outcome is `INCONCLUSIVE` (requirement 6). A trusted fail always fails (requirement 1), never becomes INCONCLUSIVE solely for lack of reviewer. This interprets "HIGH risk always needs review" as always before a human approval/pass, while not requiring a human to agree that a deterministic/trusted failure is a failure.
- **Option B (literal requirement 6):** any HIGH-risk case with no reviewer is `INCONCLUSIVE`, even when the trusted judgment is `NOT_SUPPORTED`; this conflicts with requirement 1's "never INCONCLUSIVE" for that subset. Record the exception explicitly if chosen.
- **Option C:** any HIGH-risk case always goes to `REVIEW_REQUIRED` while a reviewer is available (even if that reviewer will confirm a trusted failure), and to `INCONCLUSIVE` when no reviewer exists; trusted NOT_SUPPORTED is not directly FAIL until review. This honors review-always more literally but weakens requirement 1's direct FAIL mapping.
- **Recommendation:** Option A; tests must cover the exact HIGH-risk trusted-fail no-reviewer scenario and the HIGH-risk pass-eligible no-reviewer scenario separately.

### 10.4 Owner decision 4: static classification key, validation and HIGH-risk default review level

- Proposed metadata key: `case_classification` object with `risk`, `reference_available`, `derivable`, `review_requirement`.
- Options for partial/malformed objects: reject at finalization (recommended, fail-closed) versus treat partial as unclassified (not recommended; could hide errors). Absent key is always `UNCLASSIFIED` and current behavior per requirement 8.
- HIGH risk with `review_requirement=NONE`: effective review is required; options for default level are `GENERAL` (recommended minimum) or `EXPERT`. Owner supplies the choice.
- **Recommendation:** strict validation, absent = `UNCLASSIFIED`, HIGH defaults to at least `GENERAL`.

### 10.5 Owner decision 5: verification semantics and whether a supported but unverified case may PASS

- Map static `reference_available` / `derivable` to whether verification is required/possible:
  - if either is true, require verification (`VERIFIED`) for PASS; `NOT_VERIFIED`/`NOT_VERIFIABLE` cannot pass silently (REVIEW_REQUIRED if review required/available, else INCONCLUSIVE);
  - if both are false and `review_requirement=NONE` with LOW risk, a trusted support judgment may PASS with `verification_status=NOT_VERIFIABLE` recorded (recommended) — or require INCONCLUSIVE/REVIEW by owner choice. Requirement 1 says groundedness ≠ correctness, so the limitation must be explicit in details/reason codes.
- **Recommendation:** as stated: supported but unverified LOW-risk NONE case may pass with `NOT_VERIFIABLE` explicitly recorded; all other unverifiable cases cannot silently PASS.

### 10.6 Owner decision 6: `AMBIGUOUS` judgment

- Options: `REVIEW_REQUIRED` when reviewer available and `INCONCLUSIVE` when unavailable (recommended); always `INCONCLUSIVE`; or always `REVIEW_REQUIRED` (which would be INCONCLUSIVE with no reviewer per requirement 6). `AMBIGUOUS` must never PASS or fail silently.
- **Recommendation:** review path with `INCONCLUSIVE` fallback; tests pin both reviewer availability states.

### 10.7 Owner decision 7: review availability, expiry and reviewer identity

- Identity source: use tenancy `Actor` label (`tenancy/context.py:29-30`) plus required level, or an external reviewer system if one is added later. No user table exists in storage (`storage/models.py:559-720`).
- Expiry: expiry must be stored explicitly on the review request; no default TTL is set by this plan. The owner supplies the maximum review age/duration or policy for when a request expires. Recommendation: explicit configured deadline; `EXPIRED` yields `INCONCLUSIVE` (never PASS) with option to create a new request/revision; alternative `EXPIRED` yields `REVIEW_REQUIRED` while a new reviewer is available. `UNAVAILABLE` always yields `INCONCLUSIVE` per requirement 6.
- **Recommendation:** actor label from tenancy, explicit configured expiry with no invented default, `UNAVAILABLE` → `INCONCLUSIVE`, `EXPIRED` → `INCONCLUSIVE` (can re-request with new revision).

### 10.8 Owner decision 8: mixed classified/unclassified datasets under 4.0.0

- Options:
  - (a) new rules apply only to classified cases; unclassified cases keep current counters/rules in the same execution (per-case coexistence).
  - (b) reject mixed datasets under a 4.0.0 policy (recommended fail-closed); all-unclassified datasets keep current behavior under their existing semantics; all-classified datasets use the new outcomes.
  - (c) require every case classified whenever a 4.0.0 policy is pinned; an all-unclassified legacy dataset remains on its older semantics/current behavior.
- **Recommendation:** (b): never silently infer or upgrade unclassified cases, never mix new/legacy aggregation in one 4.0.0 decision; all-unclassified datasets keep current behavior (requirement 8). Owner may choose (a) if coexistence is explicitly wanted.

### 10.9 Owner decision 9: semantics version and execution rule mapping

- Version: use its own later decision semantics version, not a 3.0.x tweak and never changing Phase 2c `3.0.0`. Proposed **`4.0.0`** (major/minor naming consistent with `1.0.0`/`2.0.0`/`3.0.0`); owner confirms. It is added after 3.0.0 ships and uses Phase 2c's pinned-rules version selection; existing 1.0.0/2.0.0/3.0.0 decisions stay unchanged.
- 4.0.0 catalog: proposed to inherit the Phase 2c 3.0.0 statistical gate unchanged and add only the case-outcome rules; alternative to replace/supersede older rules is not recommended because it changes more decision meaning at once. Owner confirms that the 3.0.0 statistical gate remains in 4.0.0 unchanged.
- Mapping: proposed FAIL → new rule `case_outcome_failed` → `BLOCKED`; REVIEW_REQUIRED → `case_review_required` → `REVIEW`; INCONCLUSIVE → `case_outcome_inconclusive` → `INCONCLUSIVE`; all pass plus other gates → ALLOWED. This matches requirement 5 precedence. Owner confirms outcomes, categories and priority ordering (priority only breaks ties within one outcome; precedence is fixed by `policy/rule_catalog.py:76-81`).
- Consumers: after Phase 2c's `{2.0.0, 3.0.0}` change (`R10_phase2c_plan.md:469`, `:500`), a separate owner-approved change extends deployer/release-route acceptance to 4.0.0 with per-version catalog validation; alternative accept only latest. Without it, 4.0.0 ALLOWED decisions are reported failed/not deployable.
- **Recommendation:** 4.0.0, inherit 3.0.0 gate unchanged, add the three case-outcome rules, extend consumers after explicit approval.

### 10.10 Owner decision 10: review completion and re-decision behaviour

- Options: (a) manual/explicit re-evaluation after review completion (recommended; no silent decision mutation); (b) automatic recomputation on review completion, which must follow decision unique constraints `(evidence_bundle_id, policy_version_id)` (`storage/models.py:565-572`) and create a properly bundled new decision rather than overwrite evidence; (c) no re-decision at all (review just recorded, requiring a new execution).
- Recommendation: (a), with the outcome revision and review record visible to operators; explicit request starts a new decision cycle. No historical decision is rewritten.

### 10.11 Owner decision 11: additional axis vocabulary and reason codes

The brief fixes case outcomes and per-claim verdict names but not all axis values. Confirm the proposed vocabularies in section 4 (or rename before code): `measurement_status` (`MEASURED`/`UNAVAILABLE`/`ERROR`/`PARTIAL`), `judgment` (`SUPPORTED`/`CONTRADICTED`/`NOT_SUPPORTED`/`AMBIGUOUS`/`NONE`), `verification_status` (`VERIFIED`/`NOT_VERIFIED`/`NOT_VERIFIABLE`/`NOT_REQUIRED`), `review_status` (`NOT_REQUIRED`/`PENDING`/`COMPLETED_PASS`/`COMPLETED_FAIL`/`UNAVAILABLE`/`EXPIRED`), and the reason-code list. **Recommendation:** approve the proposed vocabularies so enums and tests are closed and stable.

---

## Verification of this plan

| Item | Label | Evidence / note |
|---|---|---|
| Current-state and line-number claims in sections 1–8 | INSPECTED ONLY | Re-checked against snapshot files with read-only commands (`grep`, `sed`, `nl`, `ls`); every cited line confirmed in `/mnt/c/Users/user/ai-evaluation-platform-before-2c`. |
| Live-folder-only facts | INSPECTED ONLY | Earlier live-folder reading disclosed in §1.1; no live-only fact is relied on. Snapshot has `MetricSemantics.scale` (`evaluation/metric_semantics.py:41-43`, `:58`, etc.) and `docs/reports/R10_phase2c_slice1.md`; anything found only in live would be labelled `LIVE, Phase 2c slice 1` and excluded. |
| Groundedness fractional score / `passed=None` lead finding | INSPECTED ONLY | `evaluation/evaluators/groundedness.py:140-152`; `evaluation/engines/groundedness_judge.py:64-84`, `:106-127`, `:173-196`; `evaluation/service.py:55-85`; `result_mapper.py:38-84`. |
| Dataset hash includes metadata / finalized immutability | INSPECTED ONLY | `datasets/lifecycle.py:41-92`, `:168-242`; `storage/repositories.py:1719-1733`, `:1754-1776`. |
| Policy precedence / semantics version / review fields / consumer checks | INSPECTED ONLY | `policy/rule_catalog.py:10-14`, `:68-81`, `:120`; `policy/engine.py:871`, `:1058-1072`, `:1359-1369`, `:1571-1582`; `storage/models.py:559-598`; `release/service.py:2456-2497`, `:2548-2620`, `:2780-2803`; `deployment/deployer.py:70-96`; `api/release_routes.py:499-516`. |
| Tests in section 7 and slices in section 8 | NOT TESTED | No test, migration, import check or slice was executed for this plan; tests are proposed for future slices, not results. |
| PostgreSQL migration 0021 application, expectations regeneration, `ai-eval-platform-migrate --check` | NOT TESTED / BLOCKED without `DATABASE_URL` | Not run; requires a live PostgreSQL `DATABASE_URL` at implementation time. |
| Cutoff value for option (b) | NOT TESTED / NOT PROVIDED | No cutoff value is defined or invented by this plan; an explicit owner value would be required if option (b) is selected. |
| This document as a whole | INSPECTED ONLY | Written in the snapshot only; no source, test, config, migration or other document was modified, and nothing was written in the live folder. |

---

## 11. Owner decisions and review amendments (2026-12-23)

Where this section conflicts with sections 0 to 10, it wins.

DECISIONS
The recommendations in 10.1 to 10.11 are approved, except as amended here.

AMENDMENTS
B1. One failed case must not block a release by itself, because that would defeat the Phase 2c gate. In 4.0.0, a trusted FAIL on a HIGH-risk case gives BLOCKED. FAIL on LOW or MEDIUM cases is recorded, counted and reported; its release effect comes from the statistical gate and the absolute thresholds.
B2. An unresolved HIGH-risk case gives INCONCLUSIVE or REVIEW for the release. Unresolved LOW and MEDIUM cases are excluded from pass computation and count against a decision-grade coverage minimum per risk level. That minimum is explicit policy configuration with no default; below it the release is INCONCLUSIVE.
B3. Replace the first-match table with this order:
  1. No agent output, or an execution failure of the agent: INCONCLUSIVE.
  2. Human review completed: its result, PASS or FAIL. It overrides the judge.
  3. Any trusted FAIL gives FAIL: a deterministic reference check that ran and did not match, or NOT_SUPPORTED or CONTRADICTED from a validated judge. An error or an unvalidated judge on another metric does not hide it.
  4. Review required: REVIEW_REQUIRED if a reviewer is available, otherwise INCONCLUSIVE.
  5. Any required measurement that is an error, unavailable, truncated with unknown retention, or from an unvalidated judge: INCONCLUSIVE.
  6. AMBIGUOUS: REVIEW_REQUIRED if a reviewer is available, otherwise INCONCLUSIVE.
  7. Verification required but not possible or not run: INCONCLUSIVE.
  8. Everything required is trusted and passes: PASS.
  9. Anything else: INCONCLUSIVE.
  If a completed human review contradicts a trusted deterministic failure, keep both and add the reason code review_overrides_deterministic_failure.
B4. verification_status values: VERIFIED_CORRECT, VERIFIED_INCORRECT, NOT_VERIFIED, NOT_VERIFIABLE, NOT_REQUIRED. VERIFIED_INCORRECT is a trusted FAIL.
B5. case_review_requests and the review lifecycle move to Phase 4. Migration 0021 will hold case_outcomes only. Until Phase 4 reviewer_available is always false in production paths; the pure function still accepts every review state so that it can be tested.
B6. Unclassified cases never enter this table. A 4.0.0 policy rejects a dataset that mixes classified and unclassified cases.
