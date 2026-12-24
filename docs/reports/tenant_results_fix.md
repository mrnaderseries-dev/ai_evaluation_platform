# EvaluationResult tenant ownership fix

Date (UTC): 2026-12-20. Scope: persist `EvaluationResult.tenant_id` on insert through the production `EvaluationService.evaluate_run` → `EvaluationResultRepository.upsert_many` path. No tenant-scoped result read was added, `list_for_run` was not changed, release-service reads were not changed, and no migration, backfill or `UPDATE` was performed. No Git command was run and no Git metadata was read. No secret value is printed.

## Change

`src/ai_eval_platform/storage/repositories.py:2073-2090` — `EvaluationResultRepository._to_row` now includes `"tenant_id": result.tenant_id` (`:2079`). The value comes from the existing source of truth: `EvaluationService.evaluate_run` reads the observed `Run.tenant_id`, verifies that the `EvaluationRun` shares it, and stamps each result before calling `upsert_many` (`src/ai_eval_platform/evaluation/service.py:239-257`).

`UPDATABLE_COLUMNS` (`src/ai_eval_platform/storage/repositories.py:1979-1990`) was intentionally left unchanged and still excludes `tenant_id`. Ownership is written on insert and is neither changed nor cleared by a conflicting upsert.

## Tests added

- `tests/evaluation/test_evaluation_service.py:885-942` — `TestResultTenantOwnership`:
  - `test_evaluation_results_inherit_the_runs_tenant` (`:887`) — production service path with `Run` and `EvaluationRun` owned by `tenant-a`; checks the persisted row with a direct `select(EvaluationResult)`.
  - `test_evaluation_results_remain_unowned_when_run_has_no_tenant` (`:912`) — legacy run with `tenant_id = None` still writes `tenant_id = NULL`.
  - `test_evaluation_results_persist_evaluator_manifest_hash` (`:926`) — guards the R10 Phase 1 `evaluator_manifest_hash` persistence in the same `_to_row`.
- `tests/storage/test_repositories.py:241-295` — `test_evaluation_result_upsert_never_changes_or_clears_tenant`: seeds an owned row through `create`, re-upserts the same natural key first with another tenant and then with `None`, and asserts the stored `tenant_id` remains the original value.

No existing test was weakened, deleted or skipped.

## Failing-first evidence

Before the `_to_row` change, the four new tests were run:

```
F...
tests\evaluation\test_evaluation_service.py:910: in test_evaluation_results_inherit_the_runs_tenant
    assert rows[0].tenant_id == "tenant-a"
E   AssertionError: assert None == 'tenant-a'

1 failed, 3 passed in 1.52s
exit 1
```

The ownership test failed at the expected assertion; the legacy, upsert-stability and manifest-hash tests passed. After adding the `tenant_id` entry to `_to_row`, the same four tests passed: `4 passed in 1.12s`, exit 0.

## Verification

Environment: `DATABASE_URL` and all `KAFKA_*` variables were unset. PostgreSQL and Kafka suites were skipped as in the baseline.

| Scenario | Command | Recorded output | Label |
|---|---|---|---|
| Baseline | `pytest -q --tb=short -rs -p no:cacheprovider` before changes | `2434 passed, 99 skipped in 491.27s`, exit 0 | TESTED AND PASSED |
| Failing-first new tests | `pytest tests/evaluation/test_evaluation_service.py::TestResultTenantOwnership tests/storage/test_repositories.py::test_evaluation_result_upsert_never_changes_or_clears_tenant -q --tb=short -p no:cacheprovider` before fix | `1 failed, 3 passed in 1.52s`, exit 1 (expected `None == 'tenant-a'`) | TESTED AND FAILED (expected before fix) |
| New tests after fix | same four tests after fix | `4 passed in 1.12s`, exit 0 | TESTED AND PASSED |
| Focused suites | `pytest tests/evaluation tests/storage tests/release -q -p no:cacheprovider` | `781 passed, 18 skipped in 241.44s`, exit 0 | TESTED AND PASSED |
| Full suite, first post-fix run | `pytest -q --tb=short -rs -p no:cacheprovider` | `1 failed, 2437 passed, 99 skipped in 700.09s`, exit 1 — `tests/observability/test_benchmarks.py:146` measured middleware overhead `1003246 ns/request` against `< 1000000` | TESTED AND FAILED (unrelated timing test) |
| Benchmark retry | `pytest tests/observability/test_benchmarks.py::test_http_middleware_overhead_is_reported_and_bounded -q --tb=short -p no:cacheprovider` | `1 passed in 14.07s`, exit 0 | TESTED AND PASSED |
| Full suite, rerun | `pytest -q --tb=short -rs -p no:cacheprovider` | `2438 passed, 99 skipped in 509.43s`, exit 0 (baseline + 4 new tests, same 99 skips) | TESTED AND PASSED |
| Packaging import check | `python -m tools.packaging.import_check` | `modules found in src: 265`, `modules imported from the wheel: 265`, `import failures: 0`, `RESULT: OK`, exit 0 | TESTED AND PASSED |
| PostgreSQL and Kafka suites | 99 skipped | not exercised | NOT TESTED |

## Report-only items

1. **Existing NULL rows were not backfilled.** No migration, no `UPDATE`, and no read filter were added in this task. The proposed read-only count queries below were not run because no `DATABASE_URL` is configured; they are NOT TESTED.
2. **`release/fixture.py` results remain unowned.** `FixtureAgentExecutor` creates its `EvaluationRun` (`src/ai_eval_platform/release/fixture.py:227-239`) and `Run` (`:337-350`) without `tenant_id`. `EvaluationService` therefore derives `NULL`, and the fixture path continues to write NULL rows as required.
3. **Online rows with no `evaluation_run_id`.** `EvaluationResult.evaluation_run_id` is nullable (`src/ai_eval_platform/storage/models.py:703`); a backfill joined only to `evaluation_runs` would not cover such rows. They need a separate owner decision if any are present in production.

### Proposed read-only count queries (not run)

Count unowned results that have an owned parent evaluation run:

```sql
SELECT COUNT(*) AS unowned_results,
       COUNT(DISTINCT er.evaluation_run_id) AS affected_evaluation_runs
FROM evaluation_results er
JOIN evaluation_runs r
  ON r.evaluation_run_id = er.evaluation_run_id
WHERE er.tenant_id IS NULL
  AND r.tenant_id IS NOT NULL;
```

Check for existing tenant mismatches before considering any backfill:

```sql
SELECT COUNT(*) AS mismatched_results
FROM evaluation_results er
JOIN evaluation_runs r
  ON r.evaluation_run_id = er.evaluation_run_id
WHERE er.tenant_id IS NOT NULL
  AND r.tenant_id IS NOT NULL
  AND er.tenant_id <> r.tenant_id;
```

Count unowned rows with no evaluation-run parent:

```sql
SELECT COUNT(*) AS unowned_without_evaluation_run
FROM evaluation_results
WHERE tenant_id IS NULL
  AND evaluation_run_id IS NULL;
```

### Proposed backfill strategy (separate owner decision; not run)

After explicit owner approval and a backup/snapshot of `evaluation_results`:

1. Run the read-only queries above and record counts.
2. In one transaction, update only rows whose `tenant_id IS NULL` and whose parent `evaluation_runs.tenant_id IS NOT NULL`, using the parent as the source of truth.
3. Verify the updated count equals the pre-check count, re-run the mismatch query (expected zero), and confirm no `evaluation_run_id IS NULL` rows were touched.
4. Handle online rows with `evaluation_run_id IS NULL` separately if the count is non-zero.

PostgreSQL form of the proposed update:

```sql
UPDATE evaluation_results er
SET tenant_id = r.tenant_id
FROM evaluation_runs r
WHERE er.evaluation_run_id = r.evaluation_run_id
  AND er.tenant_id IS NULL
  AND r.tenant_id IS NOT NULL;
```
