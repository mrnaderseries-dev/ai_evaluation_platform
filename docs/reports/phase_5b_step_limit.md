# Phase 5B: keeping the steps of a run that ends with STEP_LIMIT

Date: 2026-12-26. Scope: section 10 of `docs/reports/phase_5a_step_events.md`, with the owner's decision that the stop reason stays `STEP_LIMIT` when a step is refused. No migration was needed. `monitoring/behavior` and `tools/signal_measurement` were not edited. No Git command was run. This report replaces the `STEP_LIMIT` line in section 8 of the 5A report.

**Result:** when an agent stops at its step limit and sends an `events` list, its steps are stored as evidence and the run still counts as failed. A loop that ran into the limit is now found by the behaviour mapper. Before, every step of such a run was lost.

**Watch out:** an agent that sends the same event ids on every attempt can no longer succeed on a retry after `STEP_LIMIT`. See section 3.

## 1. What happens now

| Situation | Steps | Run | Stop reason | Gap |
|---|---|---|---|---|
| Steps are good | Stored | failed | `STEP_LIMIT` | None, or the time and total gaps of 5A |
| A step is refused, also by a profile limit | None stored | failed | `STEP_LIMIT` | One `EVENT_REFUSED` with the code of the cause |
| The database fails while storing the steps | None stored | failed | `STEP_LIMIT` | None; the log says "reported steps could not be kept" |
| The worker dies between the steps and the closing event | None stored | Stays running until the lease is taken over, then failed | `WORKER_LOST`, as today | None |
| No `events` list | None, as today | failed | `STEP_LIMIT` | None |

- **One transaction.** The run is locked, the steps are stored with the same checks as in 5A, and `run_failed` closes the run, all in one transaction. Nobody can see the steps while the run is open, and the status never becomes `completed`.
- **No answer.** There is no `answer_generated` and no final answer, even if the agent sent some text.
- **Completeness.** `run_failed` carries `last_sequence` for the agent, so a run with every step is `COMPLETE`. That describes its events, not its result.
- **Same error.** The original error is raised again, unchanged. The execution fails as before, and no evaluation result is written for the run.

## 2. Readers that now skip failed runs

| Reader | Behaviour | How it says so |
|---|---|---|
| `RelationshipAnalysisService` | Evidence of failed runs is left out | `failed_run_evidence_skipped` and `limitations` in the result; the summary and the metrics of the stored analysis |
| `EventTelemetryStatisticsService` | A failed run gives summaries that count nothing | `observation_count` 0, every event in `excluded_count`, and a sentence in `limitations` |

- Without failed runs, both give exactly what they gave before, including the stored metrics and the evidence digest.
- The rule covers every failed run and all its evidence, also signals, not only `STEP_LIMIT`.
- An old relationship analysis that used evidence of a failed run cannot be replayed under its own id any more: its input is now different, so the existing replay check refuses it. A new analysis works.
- The orchestrator's relationship stage does not repeat the sentence in its own summary. It reads another evidence domain (`evaluation`), where no event evidence is stored.

## 3. A retry that sends the same event ids

The `EVENT_ID_REUSED` rule was not changed. A retry gets a new `run_id`; the steps of the first attempt now exist under the old one.

| Second attempt | Same ids as the first attempt | Ids built from `run_id` |
|---|---|---|
| Ends with an answer | **Fails with `INVALID_OUTPUT`**, gap `EVENT_ID_REUSED`. Before this change it succeeded | Succeeds |
| Ends with `STEP_LIMIT` again | Fails with `STEP_LIMIT`, gap `EVENT_ID_REUSED`, steps of the second attempt not stored | Both attempts keep their steps |

The steps of the first attempt stay as they were in every case. The worker makes up to 3 attempts, so an agent with fixed ids uses all of them up and the job fails.

This follows from the 5A rule that an event id is unique across all runs. The way out is on the agent's side: build `event_id` from the `run_id` in the request. The 5A report already tells adapter authors this; it now matters more.

## 4. Verification

Every run was made after the last change to source and test code; checksums of the 9 changed Python files were equal before and after.

| Check | Result | Label |
|---|---|---|
| New tests on the old code | `test_step_limit_events.py`: 14 failed, 1 passed. `test_failed_runs_are_skipped.py`: 3 failed, 2 passed. `test_step_limit_release.py`: 3 failed. PostgreSQL: 2 failed. The 3 that pass check things that must stay the same | TESTED AND PASSED (they fail as they should) |
| The same tests on the new code | 15, 5, 3 and 2 passed | TESTED AND PASSED |
| Affected folders on SQLite: evaluation, storage, monitoring, release, statistics, orchestration, worker, analysis, and `test_semantics_enforcement.py` (157 files) | 2,498 passed, 0 failed, 4 expected failures, 23 skipped because they need PostgreSQL | TESTED AND PASSED |
| PostgreSQL 17: `test_postgres_step_events.py`, `test_idempotent_insert_counting.py` | 11 passed | TESTED AND PASSED |
| Import check; ruff F821 | `RESULT: OK`; all checks passed | TESTED AND PASSED |
| Other PostgreSQL tests, Kafka tests, full suite | Left to CI | NOT TESTED |

| Requirement | Test |
|---|---|
| Steps stored, run failed | `test_the_steps_are_kept_and_the_run_is_failed` |
| No result, no answer, same error | `test_the_error_and_the_missing_result_are_those_of_a_run_without_steps` |
| Never looks completed; steps and failure visible together | `test_steps_and_failure_become_visible_together` reads the database after every commit |
| A bad step leaves only the gap | `test_a_bad_step_leaves_step_limit_and_one_gap`, three causes, and one for a profile limit |
| A crash between the two parts stores neither | `test_a_crash_between_the_steps_and_the_failure_stores_neither` |
| Release outcome the same | `test_the_release_ends_the_same_with_and_without_kept_steps`, under 2.0.0, 3.0.0 and 4.0.0: same error, failed execution, no evidence bundle |
| Retry with the same ids | `test_a_retry_with_the_same_event_ids_is_refused`, `test_a_retry_with_ids_built_from_the_run_succeeds` |
| Loop found | `test_a_loop_that_reaches_the_step_limit_is_found`, over a local HTTP server: only `behavior.loop` gives a SIGNAL |

The disposable PostgreSQL container and its password file are removed. `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched.

## 5. Choices and limits

1. **A database error while storing the steps** closes the run without them. The alternative was to leave the run open, which is worse than today. This loss is only in the log, because no gap kind describes it.
2. **Only the `events` list is kept.** `tool_calls`, `model_calls` and the context lists of a `STEP_LIMIT` answer are still dropped without a gap when there is no `events` list, as section 10 asked. If they come together with `events`, different counts give a `TOTALS_MISMATCH` gap.
3. **No text is needed.** The HTTP invoker accepts `{"stop_reason": "STEP_LIMIT", "events": [...]}` without `content`. Checked with one real request.
4. **Failed for another reason.** After a timeout or an agent error there is no answer and therefore no list to keep. Nothing changed there.

**Files.** Changed: `evaluation/plan_executor.py`, `evaluation/run_lifecycle.py`, `analysis/relationship_service.py`, `statistics/event_telemetry.py`, `storage/repositories.py`, `tests/integration/test_postgres_step_events.py` (two tests added). New: `tests/evaluation/test_step_limit_events.py`, `tests/storage/test_failed_runs_are_skipped.py`, `tests/release/test_step_limit_release.py`, this report.

**Not from this phase.** `docs/contracts/agent_event_contract_v1.md` and `next_stage_plan.md` changed at 21:24 while this phase was running. No command of this phase wrote to them. The new contract text on `STEP_LIMIT` was compared with the implementation and matches.
