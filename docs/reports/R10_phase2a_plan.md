# R10 Phase 2a Step 0 Plan

**Status:** INSPECTED ONLY at plan time; approved by the owner on 2026-12-20.

## 0. Owner decisions

The owner approved the plan with these decisions and amendments.

- §4.1 `no_evaluation_results`: Option C. `total_cases == 0` remains `BLOCKED` / `no_evaluation_results`; `1 <= total_cases < min_total_cases` becomes `INCONCLUSIVE` / `evaluation_sample_below_floor`.
- §4.2 `dataset_case_coverage_incomplete`: Option A. Split into `dataset_case_population_invalid` (`BLOCKED`) and `dataset_case_measurement_incomplete` (`INCONCLUSIVE`).
- §8 storage: migration `0019` column `decision_semantics_version VARCHAR(32) NOT NULL DEFAULT '1.0.0'`.
- Legacy (`1.0.0`) or unknown-version decisions must not authorize deployment, even if `outcome == "allowed"`.
- Outbox payload schema moves from `1.0` to `1.1`; the event type stays `release.decision.recorded`.
- API status maps `review` to `review` and `inconclusive` to `inconclusive`.
- No policy-decision CLI in this phase.
- Work is split into two slices. Slice 1 is the catalog, engine, migration, consumers, test updates, and hash preservation. Slice 2 is out-of-range measurement handling and regression trust. Stop after slice 1 and report in `docs/reports/R10_phase2a_slice1.md`.
- Collect-all safety: add a minimal/empty-subject test proving later checks do not raise and the primary outcome/rule ID equals today's first-match result, plus one per-rule single-finding test for every rule whose outcome does not change.
- Every changed test expectation must keep asserting outcome, rule ID, and existing missing requirements. Only the outcome value or split rule ID may change.
- Every finding carries `matched`, `not_matched`, or `not_evaluated`; `not_evaluated` carries a reason code. Exceptions are not caught in the engine and still fail the whole evaluation.
- Decision details store every catalog rule's finding in catalog-priority order with `rule_id`, category, outcome, status, reason codes, and numeric observed/expected values only. No evidence free text. Serialization is deterministic.
- The catalog keeps mappings for both `1.0.0` and `2.0.0`.
- Add `docs/policy/rules.md` with one entry per `PolicyRuleId`, and a test that fails if an entry is missing.
- Add `docs/policy/semantics_changelog.md` documenting every outcome change from `1.0.0` to `2.0.0` and the regression tests that pin it.
- Report-only items for slice 1: what is still missing to reconstruct an old decision, and a proposal for a future `error` finding status that can never yield `ALLOWED`.

## 1. Scope and constraints

- Implement the new release outcome `INCONCLUSIVE` with owner-defined meaning: measurement insufficient or untrusted; never a pass and never a synonym for “unsupported”.
- Keep owner-defined semantics:
  - `ALLOWED` — unchanged.
  - `REVIEW` — trustworthy measurement requiring a human decision (`candidate_case_failures`).
  - `BLOCKED` — integrity, execution, configuration violations, or trustworthy gate failures.
  - `INCONCLUSIVE` — measurement insufficient or untrusted.
  - Precedence: `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED`.
- Introduce typed policy rule IDs and categories, a persisted decision-semantics version, out-of-range measurement handling, and fail-closed consumer checks.
- Follow the working agreements: no Git commands, no code comments, no placeholders, no skipped/weakened tests, no secret output, preserve existing files.
- Do not implement Phase 2b, Phase 3, or Phase 4 items.

## 2. Current-state evidence and design challenges

| Finding | Evidence | Consequence for the plan |
|---|---|---|
| Outcomes are currently only `allowed`, `blocked`, `review`. | `src/ai_eval_platform/policy/engine.py:66-71` | Add `INCONCLUSIVE = "inconclusive"`. |
| Rules are evaluated by early return in source order. | `policy/engine.py:638-641`, rule returns at `:649-1327` | Early return cannot satisfy `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED`; the engine must collect findings before selecting the outcome. |
| `metric_threshold_not_measured` currently returns before later review/dataset rules. | `policy/engine.py:941-960`, `:1294-1311` | Reclassifying it to INCONCLUSIVE without restructuring would let INCONCLUSIVE mask a later BLOCKED or REVIEW finding. |
| Existing rule order is documented as part of the contract. | `policy/engine.py:638-641` | Collection must keep a deterministic catalog/tie-break order and preserve single-finding primary `rule_id` behavior where possible. |
| `metric_below_threshold` consumes `mean_score` directly. | `policy/engine.py:966-983` | It must not block on an out-of-range or untrusted value; otherwise an invalid score becomes a “trustworthy” BLOCKED failure. |
| Measurement usability checks only success status and finiteness. | `src/ai_eval_platform/release/service.py:3029-3051` | Add declared-bound checks so out-of-range rows are not counted as usable measurements. |
| `_metric_value` accepts any finite numeric value. | `release/service.py:3059-3100` | Out-of-range filtering must be applied consistently through a shared semantics bounds helper. |
| Metric semantics declare bounds. | `src/ai_eval_platform/evaluation/metric_semantics.py:42-70`, `:106-115` | Add a shared bounds/acceptance method on `MetricSemantics`; do not duplicate comparisons in policy and service. |
| Similarity can produce values outside the declared `[0, 1]` score range. | `evaluation/engines/embedding_similarity.py:65-88` clamps cosine to `[-1, 1]`; `evaluation/evaluators/semantic_similarity.py:70-89` returns the engine value; semantics declares `semantic_similarity` as `[0, 1]` at `metric_semantics.py:106-115` | A negative similarity is currently accepted as a usable score. Phase 1’s negative-score finding is the motivating case. |
| Decision measurements do not carry failure-kind counts or out-of-range counts. | `release/service.py:2668-2738` constructs `MetricMeasurement`; `evaluation/failures.py:6-11` defines failure kinds | Add optional fields with defaults to `MetricMeasurement` and populate them from persisted result rows. |
| `PolicyRules` content hash covers the full serialized model. | `policy/engine.py:611-626`, `:1331-1386` | Do not add semantics-version or category fields to `PolicyRules`; that would change every existing hash and persisted policy identity. |
| Decision reuse compares only `outcome` and `rule_id`. | `release/service.py:2386-2418`, concurrent path `:2492-2512` | Reuse must also compare the decision-semantics version; legacy/stale decisions must not be silently reused. |
| Decision persistence currently stores untrusted raw strings in `outcome` and `rule_id`. | `release/service.py:2421-2470`; ORM `storage/models.py:587-594` | Write typed values via the new enum/catalog and persist the semantics version. |
| `policy_decisions.outcome` is `VARCHAR(32)` with no check constraint. | `migrations/0000_baseline_schema.sql:511`; `storage/models.py:587` | `inconclusive` fits. Add a dedicated semantics-version column through migration `0019`. |
| No existing decision-semantics version column exists. | `storage/models.py:559-600` | New column recommended; JSON-only alternative documented below. |
| Threshold observation shape is asserted exactly in one test. | `tests/policy/test_metric_threshold_config.py:196-204` | Keep the `metric_thresholds` observation dictionary keys unchanged; put new quality data on `MetricMeasurement`/decision details instead. |
| No policy-decision CLI exists in the tree. | `pyproject.toml` console scripts; no matching CLI module | Do not invent or add a CLI in Phase 2a; record as out of scope or a separate owner decision. |

## 3. Rule classification

The following table classifies every current rule and the proposed new rule. Every row must be backed by a typed `PolicyRuleId` and `PolicyRuleCategory` in the final implementation.

| Rule ID | Current location | Proposed category | Proposed outcome | Basis / notes |
|---|---|---:|---:|---|
| `execution_not_completed` | `policy/engine.py:649-662` | `execution_integrity` | **BLOCKED** | Execution violation. |
| `no_evaluation_results` | `policy/engine.py:663-677` | `measurement_sufficiency` or `execution_integrity` depending on owner choice | **OWNER DECISION REQUIRED** | Condition is `total_cases < min_total_cases` (default floor 5), not literally zero results. See §4.1. |
| `missing_required_evidence` | `policy/engine.py:679-693` | `evidence_integrity` | **BLOCKED** | Required evidence absent. |
| `evidence_version_mismatch` | `policy/engine.py:696-717` | `evidence_integrity` | **BLOCKED** | Evidence out of decision scope. |
| `evidence_not_validated` | `policy/engine.py:719-746` | `evidence_integrity` | **BLOCKED** | Unvalidated/incomplete evidence fails closed. |
| `pass_rate_regression` | `policy/engine.py:748-771` | `regression_gate` | **BLOCKED** | Trustworthy regression against baseline. |
| `statistical_metric_regression` | `policy/engine.py:773-819` | `regression_gate` | **BLOCKED** | Persisted statistical regression, subject to the trust check in §6. |
| `metric_semantics_missing` | `policy/engine.py:842-863` | `policy_configuration` | **BLOCKED** | Release-critical metric cannot be interpreted/gated. |
| `metric_threshold_missing` | `policy/engine.py:874-895` | `policy_configuration` | **BLOCKED** | Release-critical score metric has no threshold/waiver. |
| `measurement_out_of_range` (new) | to be added before threshold comparison | `measurement_trust` | **INCONCLUSIVE** | Measurement is outside declared semantics bounds; never used as a pass or trustworthy block. See §6. |
| `metric_threshold_not_measured` | `policy/engine.py:941-960` | `measurement_sufficiency` | **INCONCLUSIVE** | Threshold cannot be enforced because no successful measurement exists. |
| `metric_below_threshold` | `policy/engine.py:966-983` | `metric_gate_failure` | **BLOCKED** | Only when the measurement is usable and within declared bounds. |
| `declared_metric_unmeasured` | `policy/engine.py:994-1020` | `measurement_sufficiency` | **INCONCLUSIVE** | Declared release-critical metric has no successful measurement. |
| `measurement_success_ratio_insufficient` | `policy/engine.py:1030-1062` | `measurement_sufficiency` | **INCONCLUSIVE** | Error-dominated attempt; measurement insufficient. |
| `case_measurement_coverage_insufficient` | `policy/engine.py:1068-1090` | `measurement_sufficiency` | **INCONCLUSIVE** | Missing per-case usable measurement. |
| `baseline_declared_metric_unmeasured` | `policy/engine.py:1105-1135` | `measurement_sufficiency` | **INCONCLUSIVE** | Baseline evidence is insufficient. |
| `baseline_measurement_success_ratio_insufficient` | `policy/engine.py:1145-1175` | `measurement_sufficiency` | **INCONCLUSIVE** | Baseline rows are attempt-dominated. |
| `baseline_case_measurement_coverage_insufficient` | `policy/engine.py:1180-1215` | `measurement_sufficiency` | **INCONCLUSIVE** | Baseline case measurement incomplete. |
| `dataset_case_coverage_incomplete` | `policy/engine.py:1229-1292` | split proposed: `dataset_integrity` / `measurement_sufficiency` | **OWNER DECISION REQUIRED** | Currently combines unknown declared count, selected mismatch, duplicate IDs, and measured < declared. See §4.2. |
| `candidate_case_failures` | `policy/engine.py:1294-1312` | `human_review` | **REVIEW** | Trustworthy candidate case failures requiring human judgement. |
| `all_requirements_satisfied` | `policy/engine.py:1314-1327` | `acceptance` | **ALLOWED** | No blocking, review, or inconclusive findings. |

**Category set:** define a single `PolicyRuleCategory(StrEnum)` with at least `execution_integrity`, `evidence_integrity`, `regression_gate`, `policy_configuration`, `measurement_trust`, `measurement_sufficiency`, `metric_gate_failure`, `dataset_integrity`, `human_review`, `acceptance`. Every rule ID maps deterministically to exactly one category and one outcome within a decision-semantics version.

## 4. Owner decisions that must be made explicitly

### 4.1 `no_evaluation_results`

Current condition: `subject.total_cases < rules.min_total_cases` (default `min_total_cases = 5`) at `policy/engine.py:663-677`; existing test expects `blocked` at `tests/release/test_remaining_integrity.py:101-112`.

Options:

- **Option A — single rule, INCONCLUSIVE.** All cases below the floor, including zero, return `inconclusive`/`no_evaluation_results`.
  - Pro: simple, consistent with “sample below floor is insufficient measurement”.
  - Con: zero cases can indicate an execution/configuration failure rather than merely a small sample.
- **Option B — single rule, BLOCKED.** Preserve current outcome and rule ID.
  - Pro: no behavior change for existing callers/tests.
  - Con: treats a 1–4 case sample as an integrity violation rather than insufficient measurement, conflicting with the owner’s stated meaning of INCONCLUSIVE.
- **Option C — split by cause (recommended).** `total_cases == 0` returns `blocked`/`no_evaluation_results`; `1 <= total_cases < min_total_cases` returns `inconclusive`/new rule `evaluation_sample_below_floor`.
  - Pro: applies the owner’s definitions precisely: no results at all is an execution/evidence integrity violation, while a too-small sample is insufficient measurement.
  - Con: adds a new rule ID and requires updating the existing parametrized test by case count.

**Recommendation:** Option C. If the owner wants minimal rule-ID change, Option A is the fallback; Option B should only be chosen if “below release floor” is explicitly classified as a configuration/integrity gate rather than insufficient measurement. Do not choose silently.

### 4.2 `dataset_case_coverage_incomplete`

Current single rule combines four conditions at `policy/engine.py:1229-1292`:

1. `declared_cases is None or declared_cases <= 0` — unknown population.
2. `selected_cases != declared_cases` — selected population differs from declared population.
3. `measured_cases < declared_cases` — measurement under-coverage.
4. `duplicate_case_ids` — duplicate case IDs.

Options:

- **Option A — split integrity from sufficiency (recommended).**
  - New rule `dataset_case_population_invalid` / category `dataset_integrity` / **BLOCKED** for unknown declared count, selected != declared, and duplicate case IDs.
  - New rule `dataset_case_measurement_incomplete` / category `measurement_sufficiency` / **INCONCLUSIVE** for `measured_cases < declared_cases` (with declared and selected populations otherwise consistent).
  - Pro: matches the owner’s definitions: population/identity violations are integrity violations; measured < declared means measurement is incomplete.
  - Con: updates old rule IDs and requires splitting existing parametrized tests.
- **Option B — keep one rule, BLOCKED for all four.**
  - Pro: preserves current tests and conservative blocking.
  - Con: classifies measurement under-coverage as BLOCKED rather than INCONCLUSIVE.
- **Option C — keep one rule, INCONCLUSIVE for all four.**
  - Pro: no rule split.
  - Con: unknown counts, population mismatches and duplicate IDs are integrity violations and would no longer be BLOCKED, contradicting the owner’s meaning of BLOCKED.

**Recommendation:** Option A. Do not silently choose it; the existing rule ID and its tests depend on the owner decision.

## 5. Precedence and evaluation design

### 5.1 Why first-match is insufficient

The current engine returns immediately from each rule. Reclassifying measurement rules as INCONCLUSIVE without changing this creates ordering bugs:

- `metric_threshold_not_measured` (INCONCLUSIVE) at `:941-960` can return before dataset integrity checks at `:1229-1292` and before `candidate_case_failures` (REVIEW) at `:1294-1312`.
- `measurement_success_ratio_insufficient` and coverage rules (INCONCLUSIVE) can return before `candidate_case_failures` (REVIEW).
- Therefore the new precedence cannot be implemented by merely changing outcome literals or reordering returns; it needs collection of findings or an equivalent staged evaluation.

**Recommended design:** collect-all findings, then select by precedence. Staged early stopping is rejected because a later REVIEW or BLOCKED finding could be hidden by an earlier INCONCLUSIVE finding.

### 5.2 Proposed engine flow

1. Evaluate every applicable check into a deterministic tuple of `PolicyFinding` objects. Each finding carries `rule_id`, `category`, `outcome`, `reasons`, `missing_requirements`, and `metrics`.
2. Apply trust preconditions before allowing a finding to fire:
   - Integrity/execution/configuration findings do not depend on score trust.
   - Value-based findings such as `metric_below_threshold` and any regression finding that consumes an untrusted metric must be suppressed or downgraded to INCONCLUSIVE; they must never become BLOCKED on untrusted values.
3. Select the highest-precedence outcome: `BLOCKED > REVIEW > INCONCLUSIVE > ALLOWED`.
4. Select a deterministic primary finding among findings with that winning outcome using a fixed catalog order that preserves existing relative order for old rules and places `measurement_out_of_range` before threshold sufficiency/threshold below checks.
5. Populate existing `PolicyEvaluation` primary fields (`outcome`, `rule_id`, `category`, `reasons`, `missing_requirements`, `metrics`) from the primary finding. Add `decision_semantics_version` and the deterministic `findings` tuple for audit/reproducibility.
6. Emit `all_requirements_satisfied` only when no non-ALLOWED finding exists.

This preserves single-finding rule IDs and reason shapes used by existing tests, while ensuring the selected outcome obeys precedence when multiple findings exist. Existing tests that only inspect a single finding remain unchanged, except where the classification/outcome itself changes.

### 5.3 Precedence tests to add

- BLOCKED wins over REVIEW: e.g. failed cases plus a regression or low trusted threshold; assert outcome BLOCKED and the primary BLOCKED rule.
- BLOCKED wins over INCONCLUSIVE: evidence/integrity violation plus measurement insuffiency.
- REVIEW wins over INCONCLUSIVE: `failed_cases > 0` plus `measurement_success_ratio_insufficient`; assert `REVIEW` / `candidate_case_failures`.
- INCONCLUSIVE wins over ALLOWED: insufficient or untrusted measurement with no blocking/review finding; never `allowed`.
- Deterministic primary selection and reasons ordering across repeated evaluations.
- A finding that relies on out-of-range data never produces `BLOCKED`/`metric_below_threshold`.

## 6. Out-of-range measurement rule

### 6.1 Shared semantics helper

Add a small predicate/method on `MetricSemantics` (for example, checking declared lower/upper bounds), used by both:

- `ReleaseEvaluationService._measurement_is_usable` (`release/service.py:3029-3051`) to classify rows;
- the policy engine to independently validate `MetricMeasurement` values supplied by direct callers.

Do not clamp or rewrite evaluation values; clamping would hide an invalid measurement and lose the reason it was rejected. Bounds are used only to classify measurements as trustworthy or untrusted. Metrics without declared bounds, or unknown semantics, are not classified as out-of-range by this rule.

### 6.2 Service-side accounting

Extend `MetricMeasurement` (`policy/engine.py:358-399`) with optional defaults, preserving direct constructors and existing selected-key assertions:

- `out_of_range_rows: int = 0`
- `failure_kind_counts: dict[str, int] = Field(default_factory=dict)` (keys from `MeasurementFailureKind` values; deterministic sorted serialization; unknown/missing classification must be explicit, not silently dropped).

In `_metric_measurements_for_version` (`release/service.py:2668-2738`):

- Count every result row in `total_rows`.
- Count successful rows with numeric score/value.
- Reject values outside the declared bounds from `successful_rows` and the mean; increment `out_of_range_rows` for those rows.
- Count non-success rows by persisted `failure_kind` into `failure_kind_counts`.
- Keep `mean_score` computed only over usable, in-range successful values; `measured_rows` counts those values.
- Persist the resulting per-metric fields in decision details through the existing `metric_measurements` serialization at `release/service.py:2467-2470`.

The same usability check must flow into case coverage (`_case_measurement_coverage`) and dataset coverage (`_dataset_case_coverage`), so an out-of-range row cannot satisfy a case or dataset measurement requirement.

### 6.3 Policy-engine rule

Add `measurement_out_of_range` (or owner-approved exact name), category `measurement_trust`, outcome `INCONCLUSIVE`:

- Fire when a semantically bounded candidate or baseline measurement has `out_of_range_rows > 0`, or when `mean_score` is outside declared bounds even if a direct caller did not supply row counts.
- Include metric name, raw mean/value if available, declared bounds, and counts in `metrics`.
- Suppress `metric_below_threshold` for that metric; do not treat the value as a pass either.
- If another trusted gate independently produces BLOCKED, precedence still returns BLOCKED; otherwise the outcome is INCONCLUSIVE.
- Persist failure-kind counts and out-of-range counts in INCONCLUSIVE decision details.

### 6.4 Regression trust edge case

If a persisted statistical regression names a metric whose candidate or baseline measurements are out of range, the regression must not be presented as a trustworthy BLOCKED failure. The plan should suppress/downgrade that regression finding to INCONCLUSIVE and record the trust finding. If the owner considers persisted comparison evidence independently trustworthy regardless of row bounds, that exception must be stated explicitly; otherwise follow the owner’s “trustworthy failure” definition.

## 7. Typed rule IDs, categories, and decision semantics version

### 7.1 Typed model

Create a small policy rule catalog module (for example `policy/rule_catalog.py`) containing:

- `PolicyOutcome(StrEnum)` including `INCONCLUSIVE = "inconclusive"` (re-export from `policy/engine.py` for compatibility);
- `PolicyRuleId(StrEnum)` containing every rule ID in §3;
- `PolicyRuleCategory(StrEnum)` containing the category set in §3;
- a frozen catalog mapping each rule ID to exactly one category and one outcome per semantics version;
- `DECISION_SEMANTICS_VERSION` and `LEGACY_DECISION_SEMANTICS_VERSION`.

Use `PolicyRuleId` and `PolicyRuleCategory` in `PolicyEvaluation`, findings, release domain records, and serialization. Serialized values remain plain strings (`StrEnum` values), preserving existing string comparisons where they are valid.

### 7.2 Version and hash preservation

- Set new decisions to a new constant, proposed `DECISION_SEMANTICS_VERSION = "2.0.0"`; mark pre-2a rows as legacy `"1.0.0"`.
- **Do not add version/category fields to `PolicyRules`.** `rules_content_hash` hashes the full `model_dump(mode="json")` at `policy/engine.py:625-626`, and `ensure_policy_version` persists/re-verifies it at `:1331-1386`. Adding fields would invalidate existing policy version hashes.
- Keep `PolicyRules.policy_version` default `1.7.0` and `THRESHOLDED_POLICY_VERSION = "1.7.1"` unchanged; keep `PolicyRules` serialization and existing rule hashes byte-for-byte stable. Semantics version records the interpretation/classification change separately from the policy rules content hash.
- Persist `decision_semantics_version` on every new decision, include it in `DecisionRecord`/`ReleaseResult` and decision details, and propagate it to the API and outbox payload.
- `PolicyEvaluation` should expose the version so the service cannot persist a decision without it.
- When the semantics version changes, existing decisions with another version must not be reused. The reuse guards at `release/service.py:2386-2418` and `:2492-2512` must compare `decision_semantics_version`, `outcome`, and `rule_id`; mismatch raises the existing stale-decision refusal path.
- Add regression tests that capture the pre-change `rules_content_hash` values for default and thresholded `PolicyRules` and remain unchanged after the implementation; test `PolicyRules.model_dump(mode="json")` contains no semantics/category fields.

## 8. Storage and migration decision

### 8.1 Recommended option: migration `0019`

Add `0019_decision_semantics_version.sql` with an additive column, for example:

- `policy_decisions.decision_semantics_version VARCHAR(32) NOT NULL DEFAULT '1.0.0'` — existing rows are explicitly marked legacy; new production decisions always write the current version explicitly.
- No backfill to the new version and no rewriting of historical decisions; legacy rows remain legacy and fail closed for consumers that require current semantics.
- ORM `PolicyDecision` (`storage/models.py:559-600`) gets the matching column with the legacy default; the misleading existing `outcome` comment should be updated to include `inconclusive` in implementation.
- Add the migration checksum and expected object `column policy_decisions.decision_semantics_version` to `src/ai_eval_platform/migrations/expectations.json`.
- Follow the `0018` pattern: a migration-specific test verifying packaging, manifest checksum, declared objects, SQL/ORM object names, and ORM compatibility.
- Update migration-chain tests/catalog bootstrap expectations. Note: `tests/integration/test_postgres_migration_bootstrap.py:337-350` currently lists migrations only through `0012`; adding `0019` requires reconciling this list with the actual packaged chain `0013`–`0019`, not just appending `0019`. `APP_TABLES` remains unchanged because no table is added.

### 8.2 Alternative considered: JSON-only in `details`

Store `details["decision_semantics_version"]` with no migration.

- Pros: no schema/migration work.
- Cons: no NOT NULL guarantee, no direct query/index, all consumers must parse JSON and infer legacy rows from a missing key, and inconsistent/missing data is easier to introduce. Existing rows remain ambiguous until read.
- Recommendation: use the column. It makes fail-closed checks explicit and keeps legacy distinction enforceable at the storage boundary. JSON may additionally carry the version for backward-readable audit context, but the column is authoritative.

### 8.3 What is not stored as a new column

`rule_category` is deterministically derived from `rule_id` plus `decision_semantics_version` through the catalog. Persisting it as a separate column would duplicate that mapping and risk inconsistency across versions. Expose/persist it in details and API/outbox responses after catalog validation.

## 9. Consumer and check inventory

| Consumer / check | Current location and behavior | Required Phase 2a behavior |
|---|---|---|
| Decision creation | `release/service.py:2421-2470` writes raw outcome/rule ID and details | Write current semantics version and typed outcome/rule/category; include all findings and measurement quality fields; `human_review_required` remains `True` only for `review`. |
| Decision reuse / concurrency | `release/service.py:2386-2418`, `:2492-2512` compares only outcome/rule_id | Also compare semantics version and derived category; reject legacy/unknown/mismatched existing decisions through the stale-decision error. |
| Policy metrics | `observability/metrics.py:516-520`, `:688-693` accepts any `decision` label | Restrict/project to the typed outcome set; unknown values map to a bounded fallback label rather than creating arbitrary cardinality. |
| Decision outbox payload | `ingestion/outbox.py:191-230`, called at `release/service.py:2535+`, schema constant `:75`, event type `:78` | Add persisted `decision_semantics_version` and `rule_category` (and category must match the catalog); document fail-closed handling. Consider bumping the outbox payload schema version from `1.0` to `1.1` for the shape/contract change while keeping `release.decision.recorded` unchanged; do not alter locked Kafka event types. |
| Deployment authorization | `deployment/deployer.py:240-247` and execution recheck `:346-351` reject `outcome != "allowed"` | Keep fail-closed outcome check, and add explicit support check for the decision-semantics version and catalog-consistent rule/category. Legacy/missing/unknown semantics or inconsistent category/outcome must raise `DeploymentAuthorizationError`, even if outcome text is `allowed`. |
| API execution status | `api/release_routes.py:486-495` maps only `allowed`/`blocked`; other decision outcomes become `failed` | Map explicitly: `allowed`→`allowed`, `blocked`→`blocked`, `review`→`review`, `inconclusive`→`inconclusive`; missing/unsupported semantics or unknown outcomes remain non-release (`failed`/error), never favorable. Update `api/models.py:54-71` status documentation. |
| API decision response | `api/evaluations.py:256-293` returns raw `outcome`/`rule_id`; model `api/models.py:190-215` | Include `decision_semantics_version` and `rule_category`; validate stored rule/outcome against the catalog for that version; do not present an unsupported version as a valid allow/block decision; keep legacy rows inspectable without treating them as current. |
| Release result/domain types | `release/domain.py:139-163` uses untyped strings for outcome/rule ID | Use typed `PolicyOutcome`/`PolicyRuleId`/`PolicyRuleCategory` and carry the semantics version through `DecisionRecord`/`ReleaseResult`. |
| Outbox / deployment / API compatibility boundaries | `schemas/events/policy_events.py:28-57` policy event decision literals and locked event types | Do not add new Kafka event types or change locked payload literals in Phase 2a; keep the release-decision outbox event as the existing event type with added fields and documented consumer requirement. |
| Root-cause analysis | `root_cause/analyzer.py:73-77`, `:953-987`, `:1035-1049` recognizes failed/passed/review; other decision text becomes unrecognized context | Explicitly recognize `inconclusive` as context-only: never add it to `_FAILED_DECISIONS` or `_PASSED_DECISIONS`, and preserve a limitation explaining it is not a pass/fail verdict. |
| Change trigger report | `orchestration/change_trigger.py:181`, `:388`, `:438`, `:623-633` records `decision_outcome` as a string report field | No release authority; preserve pass-through and update the typed field if needed. It must not treat inconclusive as allowed or launch deployment. |
| Planning default | `planning/planner.py:27-29`, `:144` derives version from `DEFAULT_RULES` | Unchanged; policy version/hash preservation ensures no drift. |
| Policy event ingestion | `ingestion/handler.py:125-127`, event router/validator mappings | No change to locked event types; outbox decision event remains outside the locked event-type schema. |

## 10. Exact test-impact plan

### 10.1 Existing tests whose expectations change

| Test file:line | Current expectation | Required expectation under the plan |
|---|---|---|
| `tests/release/test_remaining_integrity.py:101-112` (`test_samples_below_the_release_floor_cannot_be_allowed`, cases 0,1,2,4) | `blocked` / `no_evaluation_results` | **Owner decision §4.1.** Under recommended Option C: case 0 stays `blocked`/`no_evaluation_results`; cases 1,2,4 become `inconclusive`/`evaluation_sample_below_floor`. Parametrization must be split or assert per-case expectations. |
| `tests/release/test_remaining_integrity.py:166-187` (parametrized 10/9/9, 10/1/1, 10/10/9) | all `blocked` / `dataset_case_coverage_incomplete` | **Owner decision §4.2.** Under recommended Option A: first two (`selected != declared`) `blocked` / `dataset_case_population_invalid`; third (`measured < declared`) `inconclusive` / `dataset_case_measurement_incomplete`. |
| `tests/release/test_remaining_integrity.py:190-197` unknown declared count | `blocked`, `dataset_case_coverage_incomplete`, `dataset.case_count:ds-1` | Under split: `blocked` / `dataset_case_population_invalid`, same missing requirement. |
| `tests/release/test_remaining_integrity.py:200-211` duplicate case IDs | `blocked`, `dataset_case_coverage_incomplete`, duplicate missing requirement | Under split: `blocked` / `dataset_case_population_invalid`, same missing requirement. |
| `tests/release/test_remaining_integrity.py:214-224` declared 10, selected 5 | `blocked` + `dataset.selected:ds-1` | Under split: `blocked` / `dataset_case_population_invalid` + same missing requirement. |
| `tests/release/test_remaining_integrity.py:227-244` 1001 declared / 1000 selected | `blocked`, `dataset_case_coverage_incomplete`, selected missing requirement | Under split: `blocked` / `dataset_case_population_invalid`. |
| `tests/release/test_remaining_integrity.py:247-264` 1000 declared / 1001 selected | `blocked`, `dataset_case_coverage_incomplete`, selected missing requirement | Under split: `blocked` / `dataset_case_population_invalid`. |
| `tests/release/test_remaining_integrity.py:267-281` complete >1000 population | `allowed` | Unchanged. |
| `tests/release/test_remaining_integrity.py:284-301` each dataset checked; ds-2 measured 9/10 | `blocked` + `dataset.measured:ds-2` | Under split: `inconclusive` / `dataset_case_measurement_incomplete` + same missing requirement. |
| `tests/release/test_remaining_integrity.py:307-320` error-dominated baseline | `blocked` / `baseline_measurement_success_ratio_insufficient` | `inconclusive` / same rule ID. |
| `tests/release/test_remaining_integrity.py:323-342` baseline metric missing | `blocked` / `baseline_declared_metric_unmeasured` | `inconclusive` / same rule ID, same missing requirement. |
| `tests/release/test_remaining_integrity.py:344-358` baseline case coverage | `blocked` / `baseline_case_measurement_coverage_insufficient` | `inconclusive` / same rule ID. |
| `tests/release/test_remaining_integrity.py:392-404` error-dominated baseline pipeline | `blocked` and rule in `{baseline_declared_metric_unmeasured, baseline_measurement_success_ratio_insufficient}` | `inconclusive` and same rule set. |
| `tests/release/test_remaining_integrity.py:410-439` integration declared 10/contains 5 | `blocked` / `dataset_case_coverage_incomplete` | Under split: `blocked` / `dataset_case_population_invalid`. |
| `tests/release/test_remaining_integrity.py:442-451` integration unknown count | `blocked` / `dataset_case_coverage_incomplete` | Under split: `blocked` / `dataset_case_population_invalid`. |
| `tests/release/test_evidence_sufficiency.py:91-96` one success / 99 errors | `BLOCKED` / `measurement_success_ratio_insufficient` | `INCONCLUSIVE` / same rule ID. |
| `tests/release/test_evidence_sufficiency.py:99-115` zero successes / 100 errors | `BLOCKED` | `INCONCLUSIVE` (same measurement-sufficiency family). |
| `tests/release/test_evidence_sufficiency.py:118-130` default ratio vs explicit 0.5 ratio | default `BLOCKED`; explicit 0.5 `ALLOWED` | default `INCONCLUSIVE`; explicit 0.5 remains `ALLOWED`. |
| `tests/release/test_evidence_sufficiency.py:133-149` default ratio vs explicit 0.9 ratio | default `BLOCKED`; explicit 0.9 `ALLOWED` | default `INCONCLUSIVE`; explicit 0.9 remains `ALLOWED`. |
| `tests/release/test_evidence_sufficiency.py:152-165` case coverage insufficient | `BLOCKED` / `case_measurement_coverage_insufficient` | `INCONCLUSIVE` / same rule ID, same missing requirement. |
| `tests/release/test_evidence_sufficiency.py:168-189` all measurements unavailable | `BLOCKED` | `INCONCLUSIVE`. |
| `tests/release/test_evidence_sufficiency.py:192-202` declared metric unmeasured | `BLOCKED` / `declared_metric_unmeasured` | `INCONCLUSIVE` / same rule ID, same missing requirement. |
| `tests/release/test_evidence_sufficiency.py:205-227` zero failed cases + error measurement | `BLOCKED` / `measurement_success_ratio_insufficient` | `INCONCLUSIVE` / same rule ID. |
| `tests/release/test_evidence_sufficiency.py:230-252` zero failed cases + unmeasured case | `BLOCKED` / `case_measurement_coverage_insufficient` | `INCONCLUSIVE` / same rule ID. |
| `tests/release/test_evidence_sufficiency.py:255-267` genuine failed evaluation | `REVIEW` / `candidate_case_failures` | Unchanged; add precedence test with concurrent INCONCLUSIVE finding to prove REVIEW wins. |
| `tests/release/test_evidence_sufficiency.py:270-274` all valid/sufficient | `ALLOWED` / `all_requirements_satisfied` | Unchanged. |
| `tests/release/test_evidence_sufficiency.py:277-300` high aggregate score with insufficient evidence | `BLOCKED` / `measurement_success_ratio_insufficient`; exact metrics dict for `exact_match` | `INCONCLUSIVE` / same rule ID; existing exact metrics dict for `measurement_success_ratio["exact_match"]` must stay unchanged unless intentionally extended (prefer unchanged). |
| `tests/release/test_evidence_sufficiency.py:334-351` error-dominated pipeline | `blocked` / `measurement_success_ratio_insufficient` | `inconclusive` / same rule ID. |
| `tests/release/test_metric_thresholds.py:160-175` failed rows not a measurement | `blocked` / `metric_threshold_not_measured` | `inconclusive` / same rule ID; missing requirement unchanged. |
| `tests/release/test_metric_thresholds.py:178-188` threshold for unmeasured metric | `blocked` / `metric_threshold_not_measured` | `inconclusive` / same rule ID. |
| `tests/release/test_metric_thresholds.py:365-379` threshold on never-measured metric pipeline | `blocked` / `metric_threshold_not_measured`; missing requirement | `inconclusive` / same rule ID; missing requirement unchanged. |
| `tests/release/test_metric_thresholds.py:119-126`, `:148-157`, `:200-224`, `:241-255`, `:322-336`, `:351-362` | trusted low threshold `blocked`/`metric_below_threshold`; at/above threshold `allowed`; stable multiple failing metrics | Unchanged, provided values remain within declared bounds. |
| `tests/release/test_metric_thresholds.py:225-238`, `tests/policy/test_metric_semantics.py:234-243` | evidence-not-validated rule wins over threshold rule | Primary outcome/rule unchanged; new collect-all internals must not change these primary assertions. Add explicit assertion if findings expose the suppressed threshold finding. |
| `tests/release/test_metric_thresholds.py:390-423` missing threshold/waiver | `blocked` / `metric_threshold_missing` | Unchanged (configuration violation). |
| `tests/policy/test_metric_threshold_config.py:144-151` environment threshold low score | `blocked` / `metric_below_threshold` | Unchanged for in-range score. |
| `tests/policy/test_metric_threshold_config.py:196-204` exact threshold observation dict | exact keys: `threshold`, `mean_score`, `measured_rows`, `total_rows`, `unit`, `direction` | Keep exactly unchanged; no new keys added to this dict. New quality data belongs on `MetricMeasurement` / decision details. |
| `tests/policy/test_metric_semantics.py:184-195`, `:205-214`, `:217-231` | threshold-missing `blocked`; allowed subjects `allowed` | Unchanged. |
| `tests/test_semantics_enforcement.py:217-222`, `:234-239` | `metric_semantics_missing` `blocked`; intact registry `allowed` | Unchanged. |
| `tests/release/test_evidence_integrity.py:92-126` | invalid/unproven validation `blocked`/`evidence_not_validated` | Unchanged. |
| `tests/release/test_release_slice.py:574-585`, `:588-599` | pass-rate regression `blocked`; candidate failure `review` | Unchanged. |
| `tests/storage/test_repositories.py:745-758` | direct `PolicyDecision(outcome="blocked", ...)` round-trip | Existing assertions unchanged; ORM/migration must give the new column a legacy default so direct fixtures continue to work; add assertion that default is legacy `1.0.0`. |
| `tests/migrations/test_expectations.py` manifest checks | expects every packaged migration to have checksum/objects | Add `0019` entry and checksum to `expectations.json`; update any explicit object expectations. |
| `tests/integration/test_postgres_migration_bootstrap.py:331-350` | literal packaged migration list currently ends at `0012` | Reconcile the list with the actual chain through `0019` when adding the migration; update catalog comparison expectations for the new ORM column. `APP_TABLES` stays 46. |

### 10.2 New tests required

- Policy enum/catalog tests: `PolicyOutcome.INCONCLUSIVE`, typed `PolicyRuleId`, typed `PolicyRuleCategory`, complete deterministic catalog mapping, serialized values.
- Precedence tests across all four outcome combinations and deterministic primary selection.
- Out-of-range tests at service and policy layers:
  - negative `semantic_similarity` rejected as unusable;
  - threshold below not emitted as BLOCKED for out-of-range values;
  - out-of-range count and failure-kind counts persisted;
  - case/dataset coverage does not count out-of-range rows;
  - direct policy caller with out-of-range `MetricMeasurement` gets INCONCLUSIVE `measurement_out_of_range`;
  - other BLOCKED/REVIEW findings still outrank INCONCLUSIVE.
- Semantics-version tests:
  - new decisions store current version;
  - legacy rows remain `1.0.0`;
  - reuse refusal when semantics version differs;
  - existing default/thresholded rule hashes pinned and unchanged;
  - `PolicyRules` serialization has no semantics/category fields.
- Migration `0019` packaging/checksum/manifest/ORM/SQL tests and PostgreSQL bootstrap updates.
- Consumer tests:
  - deployer rejects inconclusive/review/blocked, unknown/missing/legacy semantics, and inconsistent rule/category;
  - API status maps all four outcomes explicitly and fails closed on unsupported versions;
  - decision API includes version/category;
  - outbox payload contains persisted version/category and schema version contract;
  - metrics label handling stays bounded;
  - RCA recognizes inconclusive as context-only, not failed/passed.
- Deployment fixtures using real decisions should continue to work because they create current-semantics decisions through `make_service`; any direct `PolicyDecision` fixture using legacy defaults must be explicitly covered.

## 11. Implementation order after approval

1. Run and record the full baseline suite command first:
   - `python -m pytest -q --tb=short -rs`
   - Record exact pass/skip/fail counts and environment-dependent skips. Do not assume the earlier `2438 passed, 99 skipped` without running it.
2. Add failing-first tests for the new outcome, rule catalog, precedence, out-of-range handling, migration, semantics version, reuse guard, and consumer fail-closed checks; run focused tests and record them failing for the expected reason.
3. Implement the approved owner choices and recommendations in this order:
   - rule catalog/types and semantics-version constants;
   - engine collect-all findings + precedence + out-of-range rule/trust gating;
   - metric semantics bounds helper and service measurement accounting/counts;
   - migration `0019`, ORM column, manifest/expectations;
   - release persistence, reuse guard, API/outbox/deployer/RCA/metrics consumer checks;
   - update existing tests per §10 and add new tests.
4. Run focused tests for policy, release, API, deployment, migration, storage, outbox, and root cause.
5. Run the full suite, `python -m tools.packaging.import_check`, and `ruff check --select F401,F821` on every changed Python file.
6. Run or attempt stateful checks:
   - `ai-eval-platform-migrate --check` only with `DATABASE_URL`;
   - PostgreSQL integration tests only with required environment;
   - Kafka/outbox tests only with required Kafka variables.
   Report each as `TESTED AND PASSED`, `TESTED AND FAILED`, `INSPECTED ONLY`, `NOT TESTED`, or `BLOCKED` with recorded command output. Never mark a skipped environment-dependent scenario as passed.
7. Write the implementation report to `docs/reports/R10_phase2a_slice1.md` with exact commands, labels, migration/test evidence, and any residual owner decision. Do not use Git commands.

## 12. Out-of-scope items

- **Phase 2b:** new locked event types or policy event payload literals; policy-decision CLI; external consumer implementations; Kafka event-type changes; retroactive re-evaluation or backfill of historical decisions.
- **Phase 3:** runtime wiring of drift detection, RCA, memory gate, relationship analysis, scheduled reconcile, or change-trigger orchestration.
- **Phase 4:** new worker/tenancy-admin deployment services, deployment automation beyond fail-closed authorization checks, or dashboard changes.
- **General:** evaluator clamping/normalization changes, statistical comparison algorithm changes, PolicyRules field/version/hash changes, or alteration of historical decision records.

**Stop point:** no implementation or repository file edit should occur until the owner explicitly approves the plan and resolves §4.1 and §4.2.

## 0b. Slice 2 owner decisions and approved plan (2026-12-21)

### Owner decisions

- Semantics version stays `2.0.0`. Phase 2a (slice 1 + slice 2) is one unreleased change. `docs/policy/semantics_changelog.md` states: "2.0.0 covers slice 1 and slice 2; any 2.0.0 decision recorded during development before slice 2 cannot be distinguished." No version bump, no deployer change.
- `semantic_similarity` bounds become `[-1, 1]` (raw cosine). No rescale, no change to the evaluator's computation.

### Approved plan

1. `metric_semantics.py`: `semantic_similarity` lower/upper = `-1.0`/`1.0`. Add on `MetricSemantics`: `has_declared_bounds`, `contains(value)` (finite and within both bounds), `bounds_text`. Add `value_outside_declared_bounds(metric_name, value)`: `False` for unknown semantics, metrics without both bounds (e.g. latency), or non-finite values; `True` only for a finite value outside declared bounds. Update `[0, 1]` wording to "declared bounds". One shared helper, used everywhere below.
2. Threshold validation: `PolicyRules._sanity` and `parse_metric_thresholds` validate against each metric's declared bounds via the helper (`semantic_similarity` accepts `[-1, 1]`; `groundedness=-0.1` and `1.5` still rejected). No new `PolicyRules` fields; pinned rules hashes must not change (`tests/policy/test_rule_catalog.py`).
3. `MetricMeasurement`: `out_of_range_rows: int = 0` (`ge=0`) and `failure_kind_counts: dict[str, int]` (keys = `MeasurementFailureKind` values plus `"missing"` and `"unknown"`; positive counts; sorted serialization). Invariant: `successful_row_count + out_of_range_rows <= total_rows`. Existing constructors keep working.
4. `release/service.py`: `_measurement_is_usable` rejects out-of-range values via the helper (this also fixes case and dataset coverage). `_metric_measurements_for_version` counts every row in `total_rows`; out-of-range success rows go to `out_of_range_rows` and are excluded from `successful_rows`, `measured_rows` and `mean_score`; non-success rows are counted in `failure_kind_counts` from `metrics["failure_kind"]` (`"missing"` if absent, `"unknown"` if unrecognized). Keep the `metric_thresholds` observation dict keys exactly as they are.
5. New rule `measurement_out_of_range`: category `measurement_trust`, outcome `INCONCLUSIVE`, priority 95 in `2.0.0`; absent in the `1.0.0` catalog. Fires when any bounded candidate or baseline measurement has `out_of_range_rows > 0` or a `mean_score` outside bounds, even without a threshold. Missing requirement: `measurement.in_range:<metric>`. Numeric-only observed/expected.
6. Nothing disappears silently: `metric_below_threshold` for an out-of-range metric is `not_evaluated` with reason code `precondition_unmet:out_of_range_measurement`. Do NOT suppress `metric_threshold_not_measured`: if it applies, it stays matched alongside `measurement_out_of_range`, and priority makes `measurement_out_of_range` the primary. Test this.
7. Regression trust (§6.4): a `MetricRegression` is untrusted if its metric has out-of-range candidate/baseline evidence or its medians are outside bounds. Trusted regressions still give `BLOCKED` `statistical_metric_regression` naming only trusted metrics; if all are untrusted, that rule is `not_evaluated` with `precondition_unmet:out_of_range_measurement`, and the untrusted metrics are listed in the `measurement_out_of_range` finding.
8. Phase 1 link: inspect the `semantic_similarity` evaluator manifest (`output_schema_version`, scale fields). If it encodes `[0, 1]`, bump `output_schema_version` and report the manifest hash change (old runs no longer reusable, intended). If not, say so.
9. Docs: `rules.md` entry for `measurement_out_of_range` with "Introduced in: 2.0.0"; update `metric_below_threshold`, `metric_threshold_not_measured`, `statistical_metric_regression` limitations; document `semantic_similarity` `[-1, 1]`. Changelog as above.
10. `tests/api/test_release_routes.py:443` → `== "allowed"` (determinism already checked).

### Tests and verification

Failing-first tests, shown failing, in `tests/policy/test_slice2_out_of_range.py` and `tests/release/test_slice2_out_of_range.py`, covering: helper, signed thresholds, `MetricMeasurement` invariants/serialization, service accounting, `failure_kind_counts` incl. missing/unknown, coverage excludes out-of-range rows, direct-caller and production-path `INCONCLUSIVE`/`measurement_out_of_range`, below-threshold `not_evaluated`, both-matched test, precedence vs `BLOCKED`/`REVIEW`, regression trust (trusted/untrusted/mixed), negative in-range `semantic_similarity` usable.

Verification after the last change: baseline first (expect `2483 passed, 99 skipped`), focused suites, full suite end to end, `import_check`, `ruff --isolated --select F401,F821` on changed files. Interpreter: `/mnt/c/Users/user/AppData/Local/Programs/Python/Python312/python.exe` only; install nothing. Report in `docs/reports/R10_phase2a_slice2.md` with labels. Stop after the report.
