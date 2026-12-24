# R10 Phase 2b slice 1: three repair items, Step 0, static case classification

Date: 2026-12-23. Rules: `docs/reports/R10_phase2c_plan.md` section 0c (unattended rules, snapshots, working agreements).
- Snapshot of every modified file: `/mnt/c/Users/user/R10_2c_snapshots/2b_slice1/`, with `NEW_FILES.txt`.
- No release decision, policy, release service, groundedness judge or migration was changed.

## Result

| Item | Label |
|---|---|
| Part 1.1 barrier moved before the execution row lock, verified on a new disposable PostgreSQL 17 container | TESTED AND PASSED |
| Part 1.2 `tests/migrations/test_discovery.py` points to the packaged migrations | TESTED AND PASSED |
| Part 1.3 README migration count | INSPECTED ONLY (documentation) |
| Step 0: plan copied, re-checked against the live tree, section 11 appended | INSPECTED ONLY |
| Slice 1: strict `case_classification` parser, validation at finalize, evaluator isolation | TESTED AND PASSED (failing first) |
| Full suite without `DATABASE_URL`, after slice 2 (the final change) | TESTED AND PASSED: 3103 passed, 106 skipped |
| `python -m tools.packaging.import_check` | TESTED AND PASSED: `RESULT: OK`, 272 of 272 modules |
| Ruff F821 CI gate; F401/F821/F841 on changed files | TESTED AND PASSED; two pre-existing F401 findings noted below |

## Part 1

### 1.1 `test_concurrent_conflicting_component_results_are_refused`

**Cause, as reported in `docs/reports/postgres_path_repair.md`:**
- The test made each worker wait at a 2-party barrier inside `EvaluationComponentStateRepository.find`.
- `record_component_result` (`release/service.py`) takes `PersistedPlanExecutionRepository.get_for_update(execution_id)` first, and only then calls `find`.
- The first worker therefore waited at the barrier while holding the execution row lock. The second worker blocked on that lock and never reached the barrier, which broke after 20 s.

**Change** (`tests/integration/test_postgres_concurrency_phase6.py`):
- The helper `_synchronise_first_state_lookup` became `_synchronise_before_execution_lock`. It patches `PersistedPlanExecutionRepository.get_for_update` instead of `find`, and makes each thread wait once, on its first call, before the lock is taken.
- The docstring's first line was corrected to say this. The other docstring sentences and the test body are unchanged.
- **No assertion changed.** `diff` against the snapshot shows no changed `assert` line.

**Verification:**
- One new disposable container `r10-2b-barrier-pg`:
  - `postgres:17`, PostgreSQL 17.12, `127.0.0.1:55493`;
  - tmpfs data, 0 mounts, random password via an env file, never printed;
  - a fresh database.
- The test alone: `1 passed` in three consecutive runs (79.94 s, 51.91 s, 32.95 s).
- The whole module `tests/integration/test_postgres_concurrency_phase6.py`: `14 passed in 182.31s`.
- Logs were redacted; 0 password occurrences remained.
- The container was removed with `docker rm -f r10-2b-barrier-pg` and the secret files were deleted.
- `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched and are still running.

### 1.2 `tests/migrations/test_discovery.py`

- `MIGRATIONS = REPO_ROOT / "migrations"` became `Path(DEFAULT_MIGRATIONS_DIR)`, imported from `ai_eval_platform.migrations.runner`. The unused `REPO_ROOT` was removed.
- Before the change, the packaged chain was checked against every assertion: 21 files `0000`–`0020`, all `transactional`, no version gaps.
- No assertion changed. The top-level `migrations/` directory was kept.
- Result: `36 passed`.

### 1.3 README

`README.md` line 189 said "19 SQL files `0000`–`0018`". It now says 21 files `0000`–`0020`, naming `0019` (decision semantics version) and `0020` (statistical gate evidence).

## Step 0: plan copy and live re-check

- **Copy:** `/mnt/c/Users/user/ai-evaluation-platform-before-2c/docs/reports/R10_phase2b_plan.md` was copied to `docs/reports/R10_phase2b_plan.md`. `cmp` confirmed the copy was identical. Nothing in the other folder was changed.
- **Re-check:** the method and results are recorded in the new plan section 1.4.
  - The files slices 1 and 2 rely on are byte-identical to the snapshot, so their citations still hold. These include `datasets/lifecycle.py`, `evaluation/domain.py`, `evaluation/target_builder.py` and the cited tests.
  - Nine cited files changed. Of 182 cited ranges into them, 65 were unchanged; 117 line numbers on 51 plan lines were rewritten to their live positions. One attribution was corrected by hand (`policy/rule_catalog.py:107`).
- **Changed meaning**, corrected in place and marked **Corrected (live)** or **Live**:
  - version selection from the pinned rules (`policy/engine.py:804`, `:863`, `:871`, `:1582`);
  - 3.0.0 retiring `pass_rate_regression`;
  - `review_on_candidate_case_failure`;
  - consumers accepting `{2.0.0, 3.0.0}`;
  - migration `0020` shipped, with `0021` the next free number;
  - the bootstrap list ending at `:358`.
- **Slice numbering:**
  - the owner's slice 1 is plan slice 1;
  - the owner's slice 2 is plan slice 3, the pure outcome function;
  - plan slice 2 (groundedness judge) is not part of this request and was not touched.
- **Section 11:** appended with the owner's text verbatim.

## Slice 1: static classification

### Code

- **`src/ai_eval_platform/cases/classification.py`** (new; it imports only the standard library):
  - `CASE_CLASSIFICATION_METADATA_KEY = "case_classification"`;
  - `Risk` (`LOW`/`MEDIUM`/`HIGH`) and `ReviewRequirement` (`NONE`/`GENERAL`/`EXPERT`);
  - frozen `CaseClassification`, with `effective_review_requirement` (HIGH + NONE gives GENERAL, decision 10.4), `review_required` and `verification_possible`;
  - `CaseClassificationError(ValueError)`;
  - `parse_case_classification(metadata)`.
- **`src/ai_eval_platform/datasets/lifecycle.py`:** `_validate_case` also calls `parse_case_classification`. A `CaseClassificationError` becomes `DatasetValidationError("Case '<id>' has an invalid case classification: …")`, so finalization is refused and the version stays draft.

### Choices (fail closed)

1. Only an **absent** key means unclassified. `"case_classification": null` is rejected.
2. **Strict types, no coercion.** A present object must have exactly the four fields. Booleans must be real JSON booleans, and enum values must be exact upper-case strings.
3. **Error messages** name the key and the field, never the offending value.
4. Validation runs at **finalization**, the dataset's single entry point to immutability. `datasets/quality.py` was not changed.

### Tests

| File | What it proves |
|---|---|
| `tests/cases/test_case_classification.py` | **Absent key:** unclassified, and it keeps a pinned legacy content hash (`1a13ffe1…fe56d`, computed before any change) through both `compute_content_hash` and finalization. **Rejected inputs (22 kinds):** partial and malformed objects, with no value in any error. **Hash coverage:** each of the four fields is part of the hash. **Finalization:** a malformed classification blocks it and leaves the version draft. **Label change:** changing a risk label on a finalized version is refused (`DatasetImmutableError`), an out-of-band change is detected by `verify_finalized`, and a new version gets a new hash. |
| `tests/cases/test_case_classification_isolation.py` | **Import graph, both directions (AST, with a relative-import resolver):** `cases` imports only the standard library and itself; no module under `evaluation/` imports `ai_eval_platform.cases` or names the `case_classification` key. **Runtime import closure** in a subprocess: importing the classifier loads no evaluation, storage, release, policy, statistics, HTTP or model-client module. **Criteria:** criteria built from a classified case equal those of the unclassified case and contain no labels, and a classification object inside `evaluation_criteria` is rejected. **End to end:** a classified dataset is run through the real `EvaluationPlanExecutor`, recording every evaluator input and every agent call; none contains a label. |

**Failing first:** both files failed at collection with `ModuleNotFoundError: No module named 'ai_eval_platform.cases'` (`2 errors`). After the implementation: `79 passed`.

**The isolation tests can fail for real.** Against a scratch tree with a planted violation, all three AST tests failed: `from ..cases import classification` in `evaluation/x.py`; an absolute import and the key literal in `evaluation/evaluators/y.py`; `import httpx` and an `evaluation` import in `cases/classification.py`.

**Focused suites** `tests/cases tests/datasets tests/evaluation tests/migrations/test_discovery.py tests/api/test_release_routes.py`: `598 passed in 374.07s`.

### Documentation

`docs/datasets/case_classification.md` (new).

## Static checks and the full suite

- **Ruff:** `ruff check --isolated --select F821 … src tests tools` gives `All checks passed!`. F401/F821/F841 on `src/ai_eval_platform/cases`, `datasets/lifecycle.py`, `tests/cases` and `tests/migrations/test_discovery.py` give `All checks passed!`.
- **Pre-existing findings in `test_postgres_concurrency_phase6.py`:** two unused imports (`contextmanager`, `DeploymentEnvironment`). They are identical in the snapshot, so they predate this work and were left alone.
- **Full suite without `DATABASE_URL`**, run once after slice 2:
  - result: `3103 passed, 106 skipped in 764.78s`, 0 failed;
  - reconciliation: 2963 (the PostgreSQL repair baseline) + 79 (slice 1) + 61 (slice 2);
  - the 106 skips are the same PostgreSQL and Kafka gated set as before. PostgreSQL behaviour for this slice beyond Part 1.1 is NOT TESTED.
- **`import_check`:** `modules found in src: 272`, `modules imported from the wheel: 272`, `RESULT: OK`.

## Files

| File | Change |
|---|---|
| `tests/integration/test_postgres_concurrency_phase6.py` | modified: barrier moved to before the execution lock |
| `tests/migrations/test_discovery.py` | modified: packaged migrations |
| `README.md` | modified: migration count |
| `src/ai_eval_platform/datasets/lifecycle.py` | modified: classification validation at finalize |
| `docs/reports/R10_phase2b_plan.md` | new: copy, corrected (section 1.4 and in-place fixes), section 11 appended |
| `src/ai_eval_platform/cases/__init__.py`, `src/ai_eval_platform/cases/classification.py` | new |
| `tests/cases/test_case_classification.py`, `tests/cases/test_case_classification_isolation.py` | new |
| `docs/datasets/case_classification.md`, this report | new |
