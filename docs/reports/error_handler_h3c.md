# Error handler, slice H3c: an answered case is not asked again

Date: 2026-12-30. No Git command, no Docker, no real model call, no key read. No migration, rule, latency or existing hash changed.

## 1. What was built

- **`evaluation/kept_answers.py`** reads the stored answers of one version and dataset with one query, before the new evaluation run is created. An answer is a completed run of the same execution, version and case, with a closed attempt row without a failure. The lowest attempt number wins.
- The executor measures such a run in the new evaluation run. It makes no request, run, attempt row or agent event. All other cases are asked as before.
- **Refusal:** the inputs stored in `run_started` must equal those of the case and version now. If not, the job stops before anything is sent. A changed question gives `CASE_TEXT_CHANGED`; other changed or missing inputs give the new code `RUN_INPUTS_CHANGED`. The message names fields, never values. Text removed by input retention is no difference, because the SHA-256 stays.

## 2. What was checked in the code

1. **Measuring a run twice is safe.** An evaluation writes only `evaluation_results` and evaluator manifests, never the run or its events. So sequence numbers, completeness and `last_sequence` stay. The unique key contains the evaluation run, so the old results stay too. Tests compare all old rows before and after.
2. **Release readers** start from the evaluation runs listed in the job, so they see one per version and dataset and one run per case.
3. **One reader was wrong:** `tools/full_run/compare.py` looked up results by run and metric only. A kept run now has two, so it prefers those of the job.
4. An evaluator that raises gives an `ERROR` measurement and does not fail the job. The test for "only an evaluator fails" therefore uses a result that cannot be stored.

## 3. Checks

One process at a time: `python -m pytest -q -p no:cacheprovider <files>`, `PYTHONPATH` set to this folder, no source change afterwards.

| Files | Result | Label |
|---|---|---|
| `tests/worker/test_kept_answers.py`, new lookup switched off | 24 failed, 3 passed | Failed first; the three guard old behaviour |
| The same file with the lookup | 27 passed | TESTED AND PASSED on SQLite |
| 28 files: executor, worker, resume, reconcile, attempt storage, `compare` | 583 passed, 6 failed, 4 skipped | The 6 are the last two rows of the next table; passed in the next run |
| 19 files: those 6, release readers, decision hashes 2.0.0 to 5.0.0, retention | 263 passed, 6 skipped | TESTED AND PASSED on SQLite |
| `tests/integration/test_postgres_kept_answers.py` (3), `test_postgres_call_attempts_of_workers.py` (3) | skipped | **NOT TESTED** |
| Full suite, full-run scenarios | not run | **NOT TESTED** |

Existing tests changed on purpose:

| Test | Old | New |
|---|---|---|
| `test_run_attempts.py`, repeated job (renamed `..._marks_only_the_case_that_is_asked_again`) | 6 requests | 5 |
| `test_call_attempt_causes.py`: `JOB`, `PERSON`, `RECLAIM` | 3, 3, 2 repeated cases | 1, 1, 1 |
| `test_plan_executor.py`, four `test_resume_...` tests; `test_claim_support_assembly.py`, changed extractor | 8 requests | 4; a new evaluation run is still required |
| `test_run_attempts.py`, transactions of a repeat | one execution id twice | two ids, same numbers |

## 4. Files

- New: `src/ai_eval_platform/evaluation/kept_answers.py`, `tests/worker/kept_answer_support.py`, `tests/worker/killed_http_worker.py`, `tests/worker/test_kept_answers.py`, `tests/integration/test_postgres_kept_answers.py`, this report.
- Changed: `evaluation/plan_executor.py`, `evaluation/refusals.py`, `tools/full_run/compare.py`, `tests/evaluation/test_plan_executor.py`, `test_claim_support_assembly.py`, `test_run_attempts.py`, `tests/worker/test_call_attempt_causes.py`, `tests/tools/test_compare_agent_calls.py`.

## 5. Open questions

1. **A judge model is still paid again.** Metrics are computed again as decided, so a repeat calls the judge for every kept answer. Only agent requests are saved.
2. A refusal for changed inputs is repeated by the worker like any failure, up to three times, without a request. Should it stop at once (H3b)?
3. The answers are read once per version and dataset. If a worker lost its lease but still runs, an answer it stores after that moment is not seen, and the case is asked twice.
