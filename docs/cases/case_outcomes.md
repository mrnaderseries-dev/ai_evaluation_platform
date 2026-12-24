# Case outcomes

`ai_eval_platform.cases.outcomes.derive_case_outcome` turns the separate axes of one classified case into exactly one outcome: `PASS`, `FAIL`, `REVIEW_REQUIRED` or `INCONCLUSIVE`. It is a pure function. Its only runtime caller is the decision semantics 4.0.0 release evidence step (`release/case_outcome_evidence.py`, see Release evidence below); under 2.0.0 and 3.0.0 nothing calls it and no release decision changes. The design is `docs/reports/R10_phase2b_plan.md` section 4, as amended by section 11 (B3 to B5). Its version string is `case-outcome/1`.

## Inputs (`CaseEvidence`)

| Field | Values | Meaning |
|---|---|---|
| `classification` | `CaseClassification` (required) | Static labels; see `docs/datasets/case_classification.md`. Unclassified cases cannot be passed in (B6). |
| `agent_execution` | `COMPLETED`, `NO_OUTPUT`, `FAILED` | Whether the agent under evaluation produced an answer. |
| `measurement_status` | `MEASURED`, `UNAVAILABLE`, `ERROR`, `PARTIAL` | Trust in the case's required measurements. |
| `judgment_required` | bool | Whether the plan requires a support judgment for the case. |
| `judge_validated` | bool | Whether the support judge is validated. |
| `claim_verdicts` | tuple of `SUPPORTED`, `CONTRADICTED`, `NOT_SUPPORTED`, `AMBIGUOUS` | Per-claim verdicts from a judge that produced a reading. |
| `context_evidence` | `PRESENT`, `ABSENT`, `TRUNCATED_UNKNOWN` | The context the judge saw. |
| `verification_status` | `VERIFIED_CORRECT`, `VERIFIED_INCORRECT`, `NOT_VERIFIED`, `NOT_VERIFIABLE`, `NOT_REQUIRED` | The deterministic reference or derivation check (B4). |
| `review_status` | `NOT_REQUIRED`, `PENDING`, `COMPLETED_PASS`, `COMPLETED_FAIL`, `UNAVAILABLE`, `EXPIRED` | The human review state. |
| `reviewer_available` | bool | Dynamic condition. Until Phase 4 it is always `false` in production paths (B5). The function accepts every state so that all of them can be tested. |

Every field is type-checked: enum members, real `bool`s and a tuple of `ClaimVerdict`. A plain string or an integer is refused.

## Derived values

- **Case judgment:** `CONTRADICTED`, then `NOT_SUPPORTED`, then `AMBIGUOUS`, then `SUPPORTED` (all claims supported), else `NONE`.
- **Judge consulted:** a judgment is required, or any verdict is present.
- **Judge trusted:** the judge is validated and the context is `PRESENT`.
- **Trusted failure:** `VERIFIED_INCORRECT`, or a trusted judge's `NOT_SUPPORTED` or `CONTRADICTED`.
- **Review needed:** the classification requires review (HIGH risk, `GENERAL` or `EXPERT`), or a review is outstanding (`PENDING`, `UNAVAILABLE`, `EXPIRED`).
- **Verification required:** `reference_available` or `derivable`, or the risk is not `LOW` (decision 10.5).

## Table (first match wins)

| Row | Rule | Condition | Outcome | Reason codes |
|---|---|---|---|---|
| 1 | `agent_execution` | no agent output, or the agent failed | `INCONCLUSIVE` | `agent_no_output` / `agent_execution_failed` |
| 2 | `human_review` | review `COMPLETED_PASS` / `COMPLETED_FAIL` | `PASS` / `FAIL` | `review_completed_pass` / `review_completed_fail`, plus every trusted failure code. `review_overrides_deterministic_failure` when a pass contradicts `VERIFIED_INCORRECT`. |
| 3 | `trusted_failure` | any trusted failure | `FAIL` | `verification_incorrect`, `judgment_not_supported`, `judgment_contradicted` |
| 4 | `review_required` | review needed | `REVIEW_REQUIRED` with a usable reviewer; otherwise `INCONCLUSIVE` | `review_required_high_risk` / `_general` / `_expert` or `review_requested`; plus `review_pending`, `reviewer_unavailable` or `review_expired` |
| 5 | `untrusted_measurement` | measurement not `MEASURED`; or, when the judge is consulted: context not `PRESENT`, an unvalidated judge, or a required judgment without verdicts | `INCONCLUSIVE` | `measurement_error` / `_unavailable` / `_partial`, `context_evidence_absent` / `_truncated_unknown`, `judge_not_validated`, `judgment_missing` |
| 6 | `ambiguous_judgment` | case judgment `AMBIGUOUS` | `REVIEW_REQUIRED` with a reviewer; otherwise `INCONCLUSIVE` | `judgment_ambiguous`, plus `reviewer_unavailable` |
| 7 | `verification_incomplete` | verification required and not `VERIFIED_CORRECT` | `INCONCLUSIVE` | `verification_not_possible` (no reference or derivation, or `NOT_VERIFIABLE`) / `verification_not_run` |
| 8 | `all_passed` | `VERIFIED_CORRECT`, or a trusted `SUPPORTED` judgment | `PASS` | `all_checks_passed`, plus `correctness_not_verified` without `VERIFIED_CORRECT` |
| 9 | `indeterminate` | anything else | `INCONCLUSIVE` | `no_passing_evidence` |

Reason codes are a closed enum (`CaseReasonCode`). They are returned sorted, without duplicates, and every code is reachable.

## Fail-closed choices beyond the literal B3 text

1. **Judge failures under truncated context.** A judge's `NOT_SUPPORTED` or `CONTRADICTED` counts as a trusted failure only when the context was `PRESENT`. Under `TRUNCATED_UNKNOWN`, a claim may have been supported by the removed text, so the reading is untrusted and row 5 applies.
2. **Unvalidated readings are never ignored.** If any verdict is present, the judge counts as consulted even when no judgment is required. An unvalidated `NOT_SUPPORTED` therefore gives `INCONCLUSIVE`, never a silent `PASS` (decision 10.2, option D rejected).
3. **An outstanding review always counts.** `PENDING`, `UNAVAILABLE` and `EXPIRED` make review needed even when the classification does not require it. `UNAVAILABLE` and `EXPIRED` therefore never give `PASS`.
4. **Expired reviews.** `EXPIRED` gives `INCONCLUSIVE` even when a reviewer is available (decision 10.7); a new request is a new review.
5. **No vacuous PASS.** `PASS` from row 8 needs positive evidence: `VERIFIED_CORRECT`, or a trusted `SUPPORTED` judgment. A case with nothing measured positively is row 9.
6. **Inconsistent verification input.** `NOT_REQUIRED` given for a case that requires verification is treated as not run.
7. **Row order.** Row 4 precedes row 5, as B3 orders them. A review-required case with a measurement error is therefore `REVIEW_REQUIRED` with a usable reviewer, otherwise `INCONCLUSIVE`; it is never `PASS` or `FAIL`.

## Not in scope here

- The review lifecycle and reviewer availability (Phase 4). Until then every production case has `review_status = NOT_REQUIRED` and `reviewer_available = false`.
- Choosing the coverage minima. A 4.0.0 policy is a ruleset that sets `PolicyRules.case_outcomes`, in code or from `AI_EVAL_POLICY_CASE_OUTCOMES` (`docs/policy/rules.md`, "Decision semantics 4.0.0 selector"). The values are decided at demo time (R8 decision 3).

The policy engine and the evaluators never call this module. The 4.0.0 release evidence step calls it; see Release evidence.

## Persistence (migration `0021`)

`0021_case_outcomes.sql` creates `case_outcomes`. The ORM model is `storage.models.PersistedCaseOutcome`; the repository is `storage.repositories.CaseOutcomeRepository`. The 4.0.0 release evidence step is the only writer (Release evidence below).

**Row identity.** There is one row per evidence bundle, evaluation run, case and revision, enforced by the unique constraint `uq_case_outcomes_bundle_run_case_revision`. `case_outcome_id` is a SHA-256 over those four values.

A new result for the same bundle, run and case is a new row with the next revision. Earlier revisions are never changed. An identical retry returns the current revision instead of adding one; the retry comparison ignores `computed_at` and `judge_resolved_at`.

**Row content.** Each row stores:
- `dataset_version_id`, which must be the dataset version of both the case and the run;
- `case_outcome_version`, `risk`, `outcome`, `outcome_rule` and `reason_codes`;
- the judge proof: `judge_manifest_hash`, `judge_metric_name`, `judge_risk_level`, `judge_validated`, `judge_reason_code`, `judge_record_id`, `judge_record_content_hash`, `judge_resolved_at` and `judge_tenant_id`;
- `details`;
- `content_hash`, a SHA-256 over every stored field, with times normalised to UTC.

**Write refusals.** `CaseOutcomeRepository.record` refuses, before any insert:
- `judge_validated = true` without a non-empty `judge_record_id` and a 64-character lowercase hex `judge_record_content_hash`;
- a not-validated judge that cites a record;
- a reason code that contradicts `judge_validated`;
- a judge manifest hash that is not 64 hex characters, an empty metric name, or a risk level other than LOW, MEDIUM or HIGH;
- judge fields without a resolution time;
- a judge resolved for another tenant scope;
- an unknown outcome, rule, reason code or version;
- naive timestamps and non-JSON details;
- a bundle, run and case that do not exist, are not linked, or are owned by different tenants.

The database repeats the `judge_validated` refusal in `ck_case_outcomes_validated_has_record`. On PostgreSQL it uses the regex `^[0-9a-f]{64}$`; the SQLite ORM check tests the length only.

**Reads.** Reads need exactly one scope, a `tenant_id` or `unowned=True`, so a lookup never crosses tenants. Every read recomputes `content_hash` and refuses a row that does not match.

**PostgreSQL guards.**
- `trg_case_outcomes_no_mutation` refuses UPDATE and DELETE.
- Three `enforce_tenant_parent` triggers tie the row's tenant to its evidence bundle, run and case.

The PostgreSQL behaviour was verified against PostgreSQL 17.12 on 2026-12-24; see `docs/reports/R10_registry_postgres_verification.md`.

## Release evidence (decision semantics 4.0.0, slices 2 and 3)

`release/case_outcome_evidence.py` runs only when the execution's pinned ruleset configures `case_outcomes` (a 4.0.0 policy). Under 2.0.0 and 3.0.0 it is never called, no row is written and the bundle context and decision details carry none of its keys.

**At evidence-snapshot time** (`ReleaseEvaluationService.snapshot_evidence`), with one resolution time taken from the service clock:
1. Each selected dataset version must have exactly one candidate evaluation run, and must still pass `verify_finalized` (its content hash covers `case_classification`).
2. Each case is parsed with `parse_case_classification`. An unclassified case is only counted. A malformed one refuses the snapshot.
3. A classified case must have results from exactly one agent run. Its `CaseEvidence` comes from `cases.evidence.map_case_evidence` over the persisted run, the evaluation run's `evaluator_set` and the case's result rows. A metric with more than one row for the case is passed as unreadable, which the mapping treats as an error.
4. When a judge is consulted (`claim_support` required or any verdict present), the judge identity is the `claim_support` result's `evaluator_manifest_hash`. It must equal the run's `evaluator_set` entry when both exist. `JudgeValidationRegistry.resolve` is called with that manifest hash, `claim_support`, the case's risk level and the execution's tenant scope (an unowned execution resolves unowned) at the resolution time. `judge_validated` is set from the result. A `validated` result without reason `VALIDATED`, a record id and a 64-hex record hash is downgraded to `RECORD_INVALID`.
5. `derive_case_outcome` gives the outcome. The rows are written with `CaseOutcomeRepository.record`, bound to the new evidence bundle, in the same transaction as the bundle. A refused row refuses the whole snapshot, and neither the bundle nor any row remains.

**Bundle context.** `case_outcome_evidence` holds `version` (`case-outcome-evidence/1`), `resolved_at`, `tenant_id`, `dataset_classification`, `case_count` and `judge_proofs` (the distinct judge proofs). `case_outcome_evidence_hash` is a SHA-256 over the version, resolution time, tenant scope, classification counts and every case payload (run, case, dataset, risk, outcome version, outcome, rule, reason codes, details and judge proof). Both keys are inside the bundle content hash.

**On decision entry** (`decide`), before the policy engine runs:
- every row of the bundle is read through the repository, which checks each row hash (`case_outcomes.persisted`);
- the latest revision of each case is rebuilt into the digest, which must equal `case_outcome_evidence_hash`, and the context summary must equal the one rebuilt from the rows (`case_outcomes.evidence_verified`);
- every row must have been computed at the bundle's resolution time, the dataset versions must still pass `verify_finalized` and the rows per risk must equal the declared classified counts;
- a bundle carrying case outcome evidence under a ruleset without `case_outcomes` is refused (`case_outcomes.unexpected_evidence`).

Any failure is a `CompletionBarrierError` with that code, so a tampered, deleted or later row never reaches policy evaluation. The verified rows become `PolicySubject.case_outcomes` and `PolicySubject.dataset_classification`. The run pass-rate counters are not read for them.

**Decision details.** `case_outcome_evidence` holds `evidence_hash`, `version`, `resolved_at`, `tenant_id`, `dataset_classification`, `judge_proofs` and one entry per case: `case_outcome_id`, `content_hash`, `revision`, run, dataset, case, risk, outcome, rule, reason codes and `judge`. `judge` is null when no judge was consulted or no judge identity was recorded. Otherwise it holds `manifest_hash`, `metric_name`, `risk_level`, `judge_validated`, `reason_code`, `record_id`, `record_content_hash`, `resolved_at` and `tenant_id`, the same values as the row's judge columns.

**Past decisions.** A decision is never re-resolved. Deciding the same bundle again reads the same rows and returns the recorded decision, so a later correction, revocation or expiry changes only new executions.

## How 4.0.0 decides on the rows

The policy reads the verified rows by risk level (rules in `docs/policy/rules.md`):
- **B6.** Every candidate case must be classified. An unclassified, all-unclassified or missing classification is BLOCKED (`dataset_not_fully_classified`).
- **B1.** A HIGH-risk `FAIL` is BLOCKED (`case_outcome_failed`). LOW and MEDIUM `FAIL`s match no case rule; they count as resolved and are reported in `failed_cases_by_risk`. The 3.0.0 rule `candidate_case_failures` does not exist in 4.0.0.
- **B2.** A HIGH-risk `REVIEW_REQUIRED` is REVIEW (`case_review_required`); a HIGH-risk `INCONCLUSIVE` or missing outcome is INCONCLUSIVE (`case_outcome_inconclusive`). LOW and MEDIUM unresolved cases count only in coverage.
- **Coverage (R3).** Per risk level, resolved (`PASS` or `FAIL`) / declared classified cases must reach the configured minimum; a level with no cases is not applicable. Otherwise INCONCLUSIVE (`case_risk_coverage_insufficient`).
- The inherited 3.0.0 gate still decides independently, so a first release (no baseline) is INCONCLUSIVE under 4.0.0.

With no reviewer before Phase 4 (B5), a HIGH-risk case that would otherwise pass is `INCONCLUSIVE` with `reviewer_unavailable`, so `REVIEW` is unreachable and such a release is INCONCLUSIVE (owner decision 5, Option A).

## Consumers (decision semantics 4.0.0, slice 4)

4.0.0 is in `SUPPORTED_DECISION_SEMANTICS_VERSIONS` and `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` (owner decision 8). The deployer authorizes a 4.0.0 `allowed` decision only when its rule, outcome and category match the 4.0.0 catalog and its evidence bundle verifies; the release route catalog-checks 4.0.0 `allowed` decisions like 3.0.0 ones. The deployer does not re-read the `case_outcomes` rows: they were verified on decision entry, and the bundle verification covers the digest in its context. The decision API and the outbox event pass the version through unchanged. Tests: `tests/deployment/test_deployment_semantics_4.py`, `tests/api/test_release_route_semantics_4.py`, and the PostgreSQL end-to-end test `tests/integration/test_postgres_semantics_4_release.py`.

## Tests

`tests/cases/test_case_outcomes.py` contains:
- one test per row;
- the loophole test: a claim absent from the context, judged by a validated judge, gives `FAIL`;
- strict input typing;
- an exhaustive test over 4,976,640 combinations: 36 classifications × every agent, measurement, claim-set, judge, context, verification, review and reviewer state. Each combination is compared with an independent first-match reading of B3, and the invariants are checked: exactly one outcome; `UNAVAILABLE` or `EXPIRED` review never gives `PASS`; a HIGH-risk `PASS` only after `COMPLETED_PASS`; only rows 1 and 2 take precedence over a trusted failure; outside rows 1, 2 and 4, an untrusted measurement never gives `PASS`, and gives `FAIL` only through a trusted failure; and every reason code is reachable. The test takes about 260 s.
