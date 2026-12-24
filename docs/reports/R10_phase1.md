# R10 Phase 1 — evaluator identity, run-reuse fix, typed measurement failures

Date (UTC): 2026-12-19. Plan and owner amendments: `docs/reports/R10_phase1_plan.md` (§8a). No Git command was run and no Git metadata was read. No secret value is printed. `DATABASE_URL` and all `KAFKA_*` variables were unset throughout, so PostgreSQL and Kafka behaviour is NOT TESTED.

Baseline before any change (full suite, env unset): `2360 passed, 99 skipped in 511.07s`, exit 0. The prompt said 2357; I used my own run.

## Item 1 — evaluator manifest

**Problem.**
- `evaluation/plan_executor.py:313` (pre-change) hard-coded `evaluator_version="plan-executor-1.1"`.
- `evaluation/evaluators/groundedness.py:106-113` (pre-change) persisted only context counts.
- `evaluation/engines/groundedness_judge.py:131-160` (pre-change) built the prompt inline.
- So a change of `AI_EVAL_JUDGE_MODEL`, decoding, limits or prompt left no trace in persisted results.

**Design.**
- `evaluation/manifest.py`:
  - `EvaluatorManifest` and `PreprocessingPolicy` are pydantic models with `frozen=True` and `extra="forbid"`.
  - Fields: `manifest_schema_version`, `metric_name`, `implementation_version` (a constant per evaluator class), `engine_kind` (`deterministic` | `llm_judge` | `embedding` | `undeclared`), `model_id`, `provider_host`, `prompt_template_hash`, `decoding`, `preprocessing` (policy version, limits, a `normalizations` frozenset), `output_schema_version`.
- Hash: `sha256(json.dumps(model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False))`.
  - Frozensets serialize as sorted lists; there is no `default=` fallback.
  - Evaluator-set hash: the same rule applied to `{metric_name: manifest_hash}` for the plan's declared metrics.
- `provider_host` keeps only the lowercased host and an explicit port. Userinfo, path, query, fragment, the API key and the timeout are never part of a manifest. The timeout changes whether a call fails, not the value it measures.
- `GroundednessJudge` changes:
  - The prompt is now `GROUNDEDNESS_PROMPT_TEMPLATE` (`groundedness_judge.py:64`), rendered with `str.format`.
  - New `judge()` (`:202`) returns `JudgeVerdict(score, raw_reply, truncation)`. `evaluate()` still returns the same float.
  - `manifest` (`:174`) covers model, host, template hash, `temperature`/`max_tokens` and the limits.
  - Scoring, parsing and limits are unchanged.
- Deterministic evaluators declare `deterministic` manifests. `exact_match` lists its normalizations. `SemanticSimilarityEvaluator` declares `embedding` with model and host.
- Evaluators without a manifest (duck-typed test stubs, a groundedness function with no manifest) get `engine_kind="undeclared"`, `implementation_version="undeclared:<module>.<qualname>"` (decision D1).
- Persistence:
  - `storage/models.py:723` `EvaluatorManifestRecord` (`evaluator_manifests`).
  - `EvaluationRun.evaluator_set_hash` (`:655`) and `EvaluationResult.evaluator_manifest_hash` (`:715`, FK `ON DELETE RESTRICT`). `evaluator_version` is kept.
  - `EvaluatorManifestRepository.ensure` (`storage/repositories.py:4442`) recomputes the hash from the payload, verifies an existing row's payload, and fails closed with `EvaluatorManifestIntegrityError`. A concurrent insert is handled with a savepoint and a re-check, the same pattern as `ensure_policy_version`.
  - The executor stores `evaluator_set_hash` and `metrics["evaluator_set"]` on each new run (`plan_executor.py:590-595`). `EvaluationService` carries `evaluator_set` across finalization, because `finalize` overwrites `metrics` (`service.py:318`).
- Groundedness result metrics:
  - `raw_judge_reply` (capped at 512 characters) and `raw_judge_reply_chars`. Both are also stored on `INVALID_OUTPUT` failures.
  - `truncation`: `truncated`, `original_context_chars`, `effective_context_chars`, `context_items_dropped`, `original_answer_chars`, `effective_answer_chars`, `truncation_policy_version="groundedness-truncation/1"`, `evidence_retained="unknown"`.
  - Character counts are measured after whitespace normalization, because normalization is not truncation.
- Migration `src/ai_eval_platform/migrations/0018_evaluator_identity.sql`:
  - Creates the table plus three indexes and two nullable columns. It is additive only and has no SQL comments.
  - `expectations.json` has a hand-written `0018` entry with checksum `d750802e…f221`.

**Defect found while testing.**
- `EvaluationResultRepository._to_row` and `UPDATABLE_COLUMNS` list columns explicitly, so the new hash was silently dropped on upsert.
- The test `test_every_result_names_a_persisted_manifest_of_its_runs_evaluator_set` failed with `assert None == '4827a5e1…'`.
- Fixed by adding the column to both (`repositories.py:1989`, `:2088`).

## Item 2 — run reuse

**Problem.**
- `plan_executor.py:801-824` (pre-change) iterated every run of the agent version and reused any completed run for the pair. `if reusable and …` (`:820`) skipped the id check whenever `reusable` was empty.
- `release/service.py:928-946` returns `()` for any partial prefix, so this path is live on a real resume.

**Failing-first output (before any source change, after amendment A to `StubEvaluator`):**

```
tests\evaluation\test_plan_executor.py:654: AssertionError: assert False
tests\evaluation\test_plan_executor.py:675: AssertionError: assert False
tests\evaluation\test_plan_executor.py:695: AssertionError: assert False
3 failed, 1 passed, 14 deselected in 5.38s
```

All three failed at `assert set(second).isdisjoint(first)`: the other execution's run, or a run under a different evaluator set, was reused. The one pass is the unchanged existing reuse test.

**Fix (`plan_executor.py:823-866`).**
- Return `None` if `reusable` is empty, or if any manifest in the current set is `undeclared` (amendment 2).
- Otherwise reuse only a run whose id is in `reusable` and which matches the pair, is `completed`, and has a non-null `evaluator_set_hash` equal to the current one.
- Runs persisted before 0018 have NULL and are never reused.

**Behaviour change.** After a partial-prefix failure, a resume now re-invokes the agent for every pair. This is intended.

## Item 3 — typed measurement failures

**Problem.** Kinds were distinguishable only by `failure_category = type(exc).__name__`.

**Design.**
- `evaluation/failures.py` defines `MeasurementFailureKind` (`provider_error`, `timeout`, `invalid_output`, `missing_input`, `unavailable_context`).
- `EngineError` carries `failure_kind`: transport errors default to `PROVIDER_ERROR`, response errors to `INVALID_OUTPUT`. Timeouts are flagged in `_JsonClient.post` (`openai_compatible.py:153`, `:162`) on `TimeoutError`/`socket.timeout`, whether raised directly or wrapped in `URLError`.
- No new exception classes, so `failure_category` values are unchanged (decision D3).
- `GroundednessJudgeError` carries a kind (empty answer → `MISSING_INPUT`, empty context → `UNAVAILABLE_CONTEXT`, unreadable reply → `INVALID_OUTPUT`).
- Embedding validation errors keep their `ValueError`/`TypeError` class and carry the kind as an attribute.
- `EvaluationMeasurement.failure_kind` is new; a SUCCESS measurement carrying a kind is rejected. `result_mapper` writes `metrics["failure_kind"]`, and the runner propagates kinds from raised exceptions.
- Every non-success path in all seven evaluators sets a kind (amendment 3). `EvaluationStatus` and `failure_category` are unchanged.

## Files

**Added.**
- `evaluation/manifest.py`, `evaluation/failures.py`, `migrations/0018_evaluator_identity.sql`.
- Tests: `tests/evaluation/test_evaluator_manifest.py` (24), `tests/evaluation/test_groundedness_prompt_template.py` (12), `tests/evaluation/test_measurement_failure_kinds.py` (21), `tests/storage/test_evaluator_manifest_repository.py` (5), `tests/migrations/test_evaluator_identity_migration.py` (4).
- This report.

**Changed.**
- `evaluation/{domain,runner,result_mapper,service,plan_executor}.py`
- `evaluation/engines/{protocols,openai_compatible,groundedness_judge,embedding_similarity}.py`
- `evaluation/evaluators/{groundedness,semantic_similarity,exact_match,latency,tool_usage,retrieval,citation}.py`
- `storage/{models,repositories}.py`, `migrations/expectations.json`
- `README.md` (migration count), `STATUS_REPORT.md` (pointer and migration count), the plan (baseline and amendments)

**Tests changed, with reasons.**
- `tests/evaluation/test_plan_executor.py`:
  - `StubEvaluator` gains an explicit `deterministic` manifest (owner-approved option A). Without it, amendment 2 would make `test_resume_reuses_completed_runs_instead_of_asking_again` stop reusing. That test's assertions are untouched.
  - Eight tests appended: three failing-first; same-set reuse; NULL set hash never reused; undeclared set never reused; `evaluator_set` recomputes `evaluator_set_hash` (amendment 5); every result names a persisted manifest of its run's set.
  - The plan put the Item 2 tests in a new file. They went here instead, to share the file's fixtures.
- `tests/storage/test_models_and_tables.py`: `evaluator_manifests` added to `EXPECTED_TABLES`. The adjacent `(47 total)` comment was already stale (56 tables before this change) and was left untouched.
- No test was weakened, skipped or deleted.

**New-test highlights.**
- Hash identical in subprocesses with `PYTHONHASHSEED` 1, 2 and 12345.
- Dump/load and JSON round trips keep the hash. Eight material changes each change it.
- The prompt is byte-for-byte equal to the pre-refactor prompt (literal, length 6542, sha256 `94680e80…1982` captured from the unmodified code).
- Production path `evaluators_from_environment` with judge and embedder configured: `model_id` and `provider_host` are non-null, and no URL secrets, userinfo, path or API key appear in the manifest (amendment 6).
- One test per failure kind, including a real silent socket for `TIMEOUT`, each asserting `score is None` and `passed is None` on both the measurement and the persisted payload.
- Persistence of `failure_kind` and the manifest hash through `EvaluationService`.

## Report only (not fixed)

1. **`semantic_similarity` range.**
   - Declared `[0.0, 1.0]` at `metric_semantics.py:106-115`, but cosine is in `[-1, 1]` (`embedding_similarity.py`, clamp to `[-1, 1]` only) and the evaluator does not clamp.
   - Probe (`scratchpad/neg.py`, run after the changes): an opposite-vector pair gives `measurement: success -1.0 -1.0`.
   - `evaluate_release_policy` with `mean_score=-1.0`:

     | Rules | Outcome |
     |---|---|
     | threshold 0.0 | `blocked metric_below_threshold` |
     | threshold 0.5 | `blocked metric_below_threshold` |
     | default rules | `allowed all_requirements_satisfied` |

   - No code path enforces the declared bounds on measured values. A negative mean only blocks when a threshold is configured. Negative values also enter means and statistical comparisons as if in range.
2. **`EvaluationResultRepository._to_row` omits `tenant_id`.** The service sets `result.tenant_id` before `upsert_many`, so results written through the upsert path appear to persist without a tenant. I did not verify the consequences.
3. **Pre-existing unused imports** (ruff F401): `plan_executor.py` `from .domain import EvaluationStatus`; `runner.py` `EvaluationExecutionError`. Both were present before this phase.
4. **UNAVAILABLE rows that keep a `value`.** `tool_usage` and `retrieval` UNAVAILABLE measurements carry a count in `value` (score and passed are None). This is existing behaviour.
5. **Unclassified exceptions get no kind.** An exception with no kind (for example a custom `ChatModel` raising `RuntimeError`, or `OpenAICompatibleEmbedder` rejecting non-string input with a plain `ValueError`) is ERROR with no `failure_kind` key.
6. **`CLAUDE.md:87` is now stale.** It still says "18 packaged SQL migrations (`0000`–`0017`)". It is the owner's instruction file, so I left it for you to update.
7. **`release/fixture.py` (`FixtureAgentExecutor`) runs have NULL `evaluator_set_hash`.** It has no `resume`, so the fix does not touch it. Its results do get manifest hashes through `EvaluationService`.

## Verification (after the last source change)

All commands below ran after the last source or test change. Environment: `DATABASE_URL` unset, 0 `KAFKA_*` variables.

| Scenario | Command | Recorded output | Label |
|---|---|---|---|
| Focused suites | `pytest tests/evaluation tests/release tests/worker tests/migrations -q -p no:cacheprovider` | `797 passed, 4 skipped in 255.35s`, exit 0 | TESTED AND PASSED |
| Full suite | `pytest -q --tb=short -rs -p no:cacheprovider` | `2434 passed, 99 skipped in 635.99s`, exit 0, no FAILED/ERROR lines. Baseline 2360/99, plus 74 new tests, same skips | TESTED AND PASSED |
| Item 2 failing-first | the three reuse tests before the fix | `3 failed, 1 passed` (output above) | TESTED AND FAILED (expected, before the fix); now passing in the full suite |
| Packaging | `python -m tools.packaging.import_check` | `RESULT: OK`, exit 0 | TESTED AND PASSED |
| Lint | `ruff check --isolated --select F401,F821 --no-cache` on all 27 changed or added Python files (ruff 0.17.4) | 2 findings, both pre-existing F401 (`plan_executor.py` `EvaluationStatus`, `runner.py` `EvaluationExecutionError`); none introduced by this phase; exit 1 | TESTED AND FAILED (pre-existing findings only; not fixed per scope) |
| Migration 0018: checksum, manifest entry, ORM parity | `tests/migrations/test_evaluator_identity_migration.py`, `test_expectations.py::test_every_packaged_migration_has_a_matching_manifest_entry`, `tests/storage/test_models_and_tables.py` (in the full suite) | passed on SQLite | TESTED AND PASSED |
| Migration 0018: applying the SQL | requires PostgreSQL | not run, no `DATABASE_URL` | NOT TESTED |
| PostgreSQL and Kafka suites | 99 skipped | not exercised | NOT TESTED |
| Negative semantic-similarity policy behaviour | `scratchpad/neg.py` probe | outputs listed under "Report only" | TESTED AND PASSED (observation only) |

## Residual risks

- A manifest identifies declared configuration only. Provider-side model changes behind the same id are invisible.
- Injected models without `model`/`provider_host` give `llm_judge`/`embedding` manifests with null identity. The production adapters always set both.
- The `0018` expectations entry was hand-written, not generated from a PostgreSQL catalog. It is checked against SQLite `create_all`, not against applied SQL.
- Re-evaluation cost on resume after a partial failure.

## What Phase 2 needs from this phase

- Stable instrument ids: `evaluation_results.evaluator_manifest_hash` → `evaluator_manifests.payload`, and `evaluation_runs.evaluator_set_hash` plus `metrics.evaluator_set`. These let a validation registry key validation evidence by manifest hash and refuse unvalidated instruments.
- `failure_kind` on every non-success result, so an INCONCLUSIVE outcome can distinguish provider/timeout failures from missing inputs.
- Groundedness `raw_judge_reply` and `truncation` attributes for judge-agreement studies; `evidence_retained` is still `unknown`.
- Open decisions: bounds enforcement for `semantic_similarity`; whether undeclared evaluators should be refused outright in production; a kind for unclassified exceptions.
