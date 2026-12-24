# Case evidence mapping

`ai_eval_platform.cases.evidence.map_case_evidence` builds the 10-field `CaseEvidence` of one case (`docs/cases/case_outcomes.md`) from inputs shaped like the persisted rows. Its version is `case-evidence-mapping/1`.

It is pure:
- it imports only the standard library and the `cases` package;
- it does not import evaluator, storage or validation code;
- it has no database, model or clock access;
- it does not derive an outcome;
- its only runtime caller is the decision semantics 4.0.0 release evidence step (`release/case_outcome_evidence.py`; `docs/cases/case_outcomes.md`, Release evidence).

Section 4 of `docs/reports/R10_phase2b_wiring_plan.md` is the design, with owner decisions 8 to 11 and section 7.

## Inputs

| Argument | Shape | Source it stands for |
|---|---|---|
| `case_metadata` | mapping or `None` | `EvaluationCase.metadata_json` |
| `run` | `AgentRunRecord(status, error_type, final_answer)` | the agent `Run` row |
| `evaluation_run_metrics` | mapping | `EvaluationRun.metrics`; its `evaluator_set` keys are the run's required metrics |
| `results` | mapping of metric name to `ResultRecord(passed, metrics)` | the case's `EvaluationResult` rows |

There is no input for `judge_validated` or the review axis.

## Mapping (fail closed)

| Field | Rule | When the source is missing or unreadable |
|---|---|---|
| `classification` | `parse_case_classification` | An absent key raises `UnclassifiedCaseError`, so the case never enters. A malformed object raises `CaseClassificationError`. Nothing is defaulted. |
| `agent_execution` | `FAILED` when the run status is `failed` or `error_type` is set; `COMPLETED` only for status `completed` with a non-blank answer | A missing run record raises `CaseEvidenceError`. Any other status, or a missing answer, gives `NO_OUTPUT`. |
| `measurement_status` | `MEASURED` only when every required metric has a usable success row | `ERROR` when any required row is an error or is malformed. `PARTIAL` when some are usable and the rest are unavailable or absent. `UNAVAILABLE` when none is usable, or the evaluator set is unreadable. |
| `judgment_required` | `claim_support` is among the required metrics | `true` when the evaluator set is unreadable. |
| `judge_validated` | always `false` here (decision 8). The 4.0.0 release evidence step replaces it with the judge validation registry result for the case's judge, risk level and tenant. | |
| `claim_verdicts` | the `claim_support` judgments, in claim order | `()` for a row that is missing, failed or malformed. |
| `context_evidence` | the `context_state` of a well-formed success row | `ABSENT` only when a failed or unavailable row records `ABSENT`; otherwise `TRUNCATED_UNKNOWN`. Never `PRESENT` from silence. |
| `verification_status` | the `exact_match` row: `VERIFIED_CORRECT` / `VERIFIED_INCORRECT` from a success row with a Boolean `passed` | `NOT_VERIFIED` when verification is possible but there is no usable row. When verification is not possible: `NOT_VERIFIABLE`, or `NOT_REQUIRED` when the risk is `LOW`. |
| `review_status`, `reviewer_available` | `NOT_REQUIRED`, `false` until Phase 4 | (decision 9) |

A `claim_support` success row is usable only when all of the following hold:
- `metrics.claim_support.judgments` is a non-empty list;
- every record has a known verdict, written exactly;
- the claim ids are unique and equal the extractor's claim ids, in the same order;
- `context_state` is one of the three states.

An `exact_match` success row is usable only with a Boolean `passed`. Rows of metrics that the run did not require do not affect `measurement_status`.

## What follows for outcomes

Every reading of the judge is untrusted, because the judge is not validated. Whenever the judge is consulted, `derive_case_outcome` returns `INCONCLUSIVE` (row 5, `judge_not_validated`), or `FAIL` only from a deterministic `VERIFIED_INCORRECT`. A judge verdict never gives `PASS` or `FAIL`, and the reason codes `judgment_not_supported` and `judgment_contradicted` cannot occur. A test proves this over 1296 input combinations.

## Tests

`tests/cases/test_case_evidence_mapping.py` has 1382 tests, including:
- the 1296-combination outcome test;
- a contract test that maps a payload written by `ClaimSupportEvaluator` with a fake model.
