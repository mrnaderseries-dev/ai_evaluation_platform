# R10 Phase 2b slice 8: claim support wiring, slices 1 to 4

Date: 2026-12-23. Plan: `docs/reports/R10_phase2b_wiring_plan.md`. All 12 owner decisions of section 6.3 are approved as recommended. Section 7 (W1 to W4) was appended and wins over sections 1 to 6.

Scope: slices 1 to 4 of section 6.1 only. The following were not touched:
- no migration, no `case_outcomes` table, no 4.0.0;
- no change to policy, release, api, deployment, storage, migrations or validation;
- the groundedness judge, its evaluator and their hashes.

Safety and environment:
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/2b_slice8/` holds the originals and `NEW_FILES.txt`.
- **Off limits:** no off-limits file was opened, no evaluation file was read, and no real model was called. Fake models only.
- **Environment:** no Git and no installs.

## Verification

| Item | Label |
|---|---|
| Slice 1: deterministic extractor, failing first (collection error) | TESTED AND PASSED: 47 tests; `tests/evaluation` + `tests/cases` `793 passed` |
| Slice 2: evaluator and metric registration, failing first (collection error) | TESTED AND PASSED: evaluation, policy, planning, semantics and cases suites `1394 passed` |
| Slice 3: production assembly, run identity and result mapping, failing first (4 failed) | TESTED AND PASSED: evaluation, planning, orchestration, worker and two release suites `1034 passed, 4 skipped` (the skips need PostgreSQL) |
| Slice 4: pure `CaseEvidence` mapper, failing first (collection error) | TESTED AND PASSED: `tests/cases` and the claim support suites `1774 passed` |
| Planted bugs: 4 extractor, 5 evaluator, 2 assembly, 7 mapper | TESTED AND PASSED: all caught, and every file was restored byte-identical (`cmp`). The first extractor length check survived because my test was off by one; the test was tightened to the exact limit, and the bug is now caught. |
| Ruff: CI gate (`F821` over `src tests tools`) | TESTED AND PASSED |
| Ruff: `F401,F841` on changed files | TESTED AND FAILED, but not by this change: one `F401` (`EvaluationStatus` unused in `plan_executor.py:58`) is identical in the snapshot copy. I left it unchanged, because it is outside this scope. |
| No comments in new files; LF on new files; CRLF kept on `metric_semantics.py` and `plan_executor.py` | TESTED AND PASSED |
| Groundedness files unchanged (SHA-256 prefixes): `groundedness_judge.py` `ed613fce4bb774be`, `evaluators/groundedness.py` `b3c10ea22024ec09`, `manifest.py` `6c2f63f0728aa8b1` | TESTED AND PASSED |
| No file changed under policy, release, api, deployment, migrations, storage or validation, nor in `result_mapper.py`, `cases/outcomes.py` or `cases/classification.py`; migrations still end at `0020` | TESTED AND PASSED (`find -newer` against the snapshot) |
| Full suite, without `DATABASE_URL` | TESTED AND PASSED: `5392 passed, 106 skipped in 919.15s` |
| `import_check` | TESTED AND PASSED: 285 of 285, `RESULT: OK` |
| PostgreSQL behaviour | NOT TESTED (no `DATABASE_URL`). This change adds no migration and no SQL. |
| Real-model accuracy on sentence claims | NOT TESTED. Per W2, no measured judge rate applies. |

## Plan amendments

- **Section 7:** appended with W1 to W4 and the approved scope.
- **W1:** the `CaseEvidence` field count is corrected from 11 to 10 in sections 1.3, 4 and 6.1.

## Slice 1: extractor (`evaluation/claim_extraction.py`, new)

- **Rule:** `sentence-split/1`.
  - **Boundaries:** line breaks, and runs of `.!?…` (with closing quote or bracket) followed by whitespace or the end. Whitespace is collapsed.
  - **Text without letters or digits:** joins a neighbouring claim.
  - **Conservation:** every non-whitespace character of the answer lands in exactly one claim, or the extraction is refused.
  - **Refusals:** `no_answer`, `no_claim_text`, `too_many_claims` (more than 30), `claim_too_long` (more than 1000) and `conservation_violated`. Nothing is truncated, and no partial list is returned.
  - **Claim ids:** `c1`…`cN`, accepted by the judge.
- **W3:** a multi-part sentence stays one claim. `clause-markers/1` marks each claim, and the result records `multi_clause_claims`.
- **Imports:** only `re`, `dataclasses`, `failures` and the judge's `Claim` and limits.

## Slice 2: evaluator and metric (`evaluation/evaluators/claim_support.py`, new)

- **`ClaimSupportEvaluator(model)`:** extraction, then one judge call.
- **W4:** it always builds `ClaimSupportJudge(model, prompt_version=3)`; there is no version argument. The version is recorded in `decoding.prompt_version` and in every payload.
- **Manifest:** no schema change (decision 2).
  - `implementation_version` is `claim_support_evaluator/1|judge=claim_support/3|extractor=sentence-split/1|clauses=clause-markers/1`.
  - `output_schema_version` is `claim_support_result/1|verdicts=claim_support_verdicts/2`.
  - The other fields come from the judge.
  - Tests show the hash changes with each of: the evaluator, extractor, clause or result version; the pinned prompt version; the judge reason limit; the truncation policy; the model; the host.
- **Result:**
  - The row has `passed`, `score` and `value` all `None`.
  - The payload sits under `metrics.claim_support` and records the claim source (W2), the extractor and claims, `context_state`, `truncation`, `max_tokens`, and ordered `judgments`.
  - A successful raw reply is not stored (decision 4).
  - Failures carry no `judgments`. Missing input is `UNAVAILABLE`; missing context is `UNAVAILABLE` with `context_state: ABSENT`. An extraction, parse or provider failure is `ERROR` with its `failure_kind`, and the error reply is capped at 512 characters.
- **Registration:**
  - `EVALUATOR_TYPES` gains `ClaimSupportEvaluator`.
  - `METRIC_SEMANTICS["claim_support"]`: `is_score=False`, `unbounded`, no bounds, so no threshold can gate it.
  - The capability report gives a "requires a judge engine" reason.
- **Engine docstring:** it no longer says the engine is not wired. The prompt hash is unchanged.
- **Docs:**
  - new `docs/evaluation/claim_support_evaluator.md`, which includes the W2 statement;
  - `docs/evaluation/claim_support_judge.md` status updated.

## Slice 3: assembly

- **`production_evaluators`:** adds `ClaimSupportEvaluator(chat_model)` next to groundedness, only when `chat_model` is set.
- **Tests with a fake model** (`tests/evaluation/test_claim_support_assembly.py`):
  - with no model, a plan requiring `claim_support` is refused and nothing is persisted;
  - with a fake judge there is one result per case, with `passed`/`score` `None`, and the manifest hash is in the run's evaluator set;
  - a plan without `claim_support` keeps one evaluator set hash, whether or not the evaluator is configured;
  - a changed extractor version gives a new evaluator set and no reuse, while the same configuration is reused;
  - the result mapper keeps the payload namespaced;
  - groundedness assembly is unchanged.
- **`result_mapper.py`:** unchanged.

## Slice 4: mapper (`cases/evidence.py`, new)

- **`map_case_evidence`:** takes `case_metadata`, `run`, `evaluation_run_metrics` and `results`, shaped like the persisted rows, and returns `CaseEvidence`, as in plan section 4 and decisions 8 to 11.
- **Imports:** only the standard library, `.classification` and `.outcomes`. No evaluation, storage or validation imports, and no clock.
- **Fixed values:** there is no parameter for `judge_validated` (always `false`) or for the review axis (`NOT_REQUIRED`, reviewer `false`).
- **Outcome test:** over 1296 input combinations, a consulted judge never yields `PASS`. `FAIL` comes only from `VERIFIED_INCORRECT`, and `judgment_not_supported` / `judgment_contradicted` never occur.
- **Contract test:** the mapper reads exactly the payload the evaluator writes.
- **Docs:** new `docs/cases/case_evidence_mapping.md`, and a pointer in `docs/cases/case_outcomes.md`.

## Fail-closed choices made without asking (reversible)

1. **Error before partial.** `measurement_status` is `ERROR` as soon as any required row is an error or malformed, even when other rows succeeded. `PARTIAL` is only "some usable, the rest unavailable or absent". Both give `INCONCLUSIVE` (row 5), and `ERROR` names the stronger fault.
2. **No-context fallback.** When no judge reading is usable, `context_evidence` is `TRUNCATED_UNKNOWN`, even for a case without a judge. `ABSENT` comes only from a recorded `ABSENT`.
3. **Malformed success rows.** A success row with a missing or invalid `context_state`, or claim ids that do not match the extractor list, counts as malformed (`ERROR`, no verdicts).
4. **Run states.** A run in any state other than `completed` with a non-blank answer is `NO_OUTPUT`. Status `failed`, or a set `error_type`, is `FAILED`.
5. **Whitespace-only context.** It is `ERROR` (the judge's own refusal) with `context_state: ABSENT`, not `UNAVAILABLE`.
6. **Failure kinds.** Extraction refusals use `missing_input`, like the judge's own input refusals; a conservation failure uses `invalid_output`.
7. **Clause rule.** `clause-markers/1` over-counts on purpose (for example, "salt and pepper"), so that merges are visible.

## Existing test expectations changed

All follow from registering `claim_support`:
- **`tests/evaluation/test_metric_registry.py`:** `KNOWN_METRICS` gains `claim_support`.
- **`tests/policy/test_metric_scale.py`:** `EXPECTED_SCALES` gains `"claim_support": "unbounded"`.
- **`tests/evaluation/test_plan_executor.py::test_the_default_deployment_reports_what_it_cannot_measure`:** the unavailable set gains `claim_support`.
- **`tests/evaluation/test_claim_support_judge.py::test_the_engine_has_no_caller_in_the_production_paths`:** "no file but the engine names claim_support" became an explicit allowlist of the 7 intended files:
  - `claim_extraction.py`
  - `evaluators/claim_support.py`
  - `metrics.py`
  - `metric_semantics.py`
  - `plan_executor.py`
  - `cases/evidence.py`
  - the engine itself

  The test also asserts that none of them lies under policy, release, api, deployment, worker, orchestration, storage, migrations or validation.
- **`tests/evaluation/test_claim_support_judge.py::test_claim_support_is_not_a_registered_metric`:** became `test_claim_support_is_registered_once_and_is_never_a_default_evaluator`. It still asserts that `default_evaluators()` excludes it.

No other test was weakened, deleted or skipped, and no reference value or threshold changed.

## Not done (out of scope)

- Slices 5 and 6: migration `0021` and the snapshot builder.
- Any 4.0.0 consumer.
- A production caller of `map_case_evidence`.
- Measurement of the extractor and of the judge on sentence claims.

Work stopped here, as instructed.
