# Phase 5C: input privacy, retention, undeclared tools and frequent refusals

Date: 2026-12-27. Scope: parts A to D of the 5C brief. No migration was needed. `docs/contracts`, `monitoring/behavior`, `tools/signal_measurement`, `tools/conformance` and `examples` were not edited. No Git command was run.

**Result:** all four parts are built. In a full release run with a private question, the platform itself now keeps that question only in its dataset case. Decisions, metric values and recorded hashes under 2.0.0, 3.0.0 and 4.0.0 did not change.

**Watch out:**

1. Rows written before this phase still hold private questions. The retention command clears `runs` and `run_started` payloads, but not the older copies in `context_assembled`, `event_observations` and `evidence_records`. See section 5.
2. After a removal, a second delivery of the same `run_started` is refused as `EVENT_ID_CONFLICT`. See section 2.
3. An agent that repeats the question in its answer or tool results still stores it. This is reported, not fixed, as asked. See section 1.

## 1. Part A: input privacy

| Point | Now |
|---|---|
| Class SYNTHETIC or PUBLIC | The text is stored in `runs` and `run_started`, as before |
| Any other class, or none | `runs.input_text` is empty. The SHA-256 is in `run_started`, or in the run metadata for the fixture executor |
| Evaluators | Get the question from the evaluation case |
| Case text no longer matches the SHA-256 | The evaluation is refused with the new code `CASE_TEXT_CHANGED`. The message names the SHA-256, never the text |
| Run without a stored SHA-256 | Uses the text it has, as before |

**Where the marker text was found on the old code, for a private class**

| Place | Status |
|---|---|
| `runs.input_text` | Fixed |
| `events.payload` of `context_assembled` (`query_text`) | Fixed: the field is no longer written, for any class |
| `event_observations.attributes`, `evidence_records.attributes` | Fixed: `input_text` is no longer copied from `run_started`, for any class |
| `plan_executions.error_message` and the worker log line, when an agent error repeats the question | Fixed: the copy is replaced by `[input removed]` |
| Dead-letter payload of a refused `run_started` | Fixed: the text is taken out and the SHA-256 kept. Every other dead letter keeps its exact bytes |

On the new code, the release test also finds no copy in log lines, trace attributes or the outbox. On the old code it stopped at the tables, so those three places were not measured separately there.

**Copies made by the agent, reported and not fixed.** With an agent that repeats the question: `runs.final_answer`, `evaluation_results.predicted_answer`, `evaluation_results.metrics` (claims and judge text), the events `answer_generated`, `context_assembled`, `tool_called` and `tool_completed`, and their copies in `event_observations` and `evidence_records`.

**What can still hold the question**

- The judge's reasons and raw reply, if the judge quotes it.
- The original and retry Kafka topics, which hold the original bytes. So do dead letters that are too large or are not JSON.
- An agent error that quotes only a middle part of the question, uses another encoding, or repeats a question shorter than 4 characters.
- Python tracebacks printed outside the platform's log formatter.
- Events from outside producers that send their own `query_text`.

A run of a private class that is evaluated without a case id has no question to give to the evaluators.

## 2. Part B: retention

```
ai-eval-platform-input-retention --older-than-days 90
ai-eval-platform-input-retention --older-than-days 90 --apply
```

- **Not blocked.** `events` has no append-only rule. Its only trigger checks the tenant, and it allows updates.
- Without a number of days the command stops with exit code 2. It accepts 1 to 36,500.
- Without `--apply` it only counts. It prints counts, never text; a failure prints only the error type.
- Age is the time the platform stored the row (`runs.created_at`, `events.recorded_at`), not a time sent by a producer.
- It covers all tenants and all data classes. It has no tenant option, because the brief did not name one.
- It works in batches of 500, each in its own transaction. If it is interrupted, run it again.
- If a run has no stored SHA-256, it is written before the text goes.
- After a removal, the evidence of a finished release still verifies, and a run can still be evaluated from its case.

**A second delivery after a removal.** The stored payload no longer equals the original, so the event id rule refuses the same `run_started` as `EVENT_ID_CONFLICT`. The text does not come back into `events`. For SYNTHETIC and PUBLIC, the refused record goes to the dead letters with its text. The rule was not changed. Options for the owner:

| Option | Effect |
|---|---|
| Keep it (now) | Choose a number of days longer than the Kafka retention time, and it should not happen |
| Compare `run_started` without `input_text` when the stored text was removed | A late copy counts as a duplicate. This changes the contract rule in section 3.1 |

## 3. Part C: TOOL_UNDECLARED

- One gap for each run and tool, when the newest profile of that agent version does not name the tool. Both `tool_called` and `tool_completed` count as use.
- The code is always `TOOL_NOT_IN_PROFILE`. The tool name is in no column: only a SHA-256 of run and name is kept, to avoid duplicates. To see the name, open the events of the example run.
- No profile means no gap. A profile with an empty tool list means that every tool is undeclared.
- The lookup and the write are inside the savepoint. A broken or locked ledger changes neither the event nor the run; the failure is logged.

## 4. Part D: frequent refusals

```
ai-eval-platform-gap-report --tenant-id <tenant-id> --limit 50
```

- Tab-separated columns: `kind`, `code`, `count`, `first`, `last`, `example_run`, `status`. Most frequent first.
- The default limit is 50 and the highest is 1000. When the list is cut, the last line says so.
- The tenant is required. An unknown tenant is an error, not an empty list. On PostgreSQL the transaction is read-only.
- A resolution belongs to one agent version, but a line can cover several. It then shows the worst state: REGRESSED, then OPEN, then CLOSED.
- Refusals that belong to no known tenant are not shown.

## 5. Open points for the owner

1. **Old copies.** `query_text`, `event_observations` and `evidence_records` written before this phase still hold questions. The brief limits the command to `runs` and `run_started`, so they were not touched.
2. **Late second delivery** after a removal: see the options in section 2.
3. **Console scripts.** The two new commands appear after the package is installed again. Until then, use `python -m ai_eval_platform.entrypoints.input_retention` and `python -m ai_eval_platform.entrypoints.gap_report`.

## 6. Verification

| Check | Result | Label |
|---|---|---|
| A, new tests on the old code | 28 failed, 17 passed. Some of the failures came from a wrong assertion in the first version of the tests; the others failed for the intended reason | TESTED AND PASSED (they fail as they should) |
| B, new tests before the code existed | 13 failed, 7 errors, 1 passed. The command did not exist, so they fail on the import | TESTED AND PASSED (they fail as they should) |
| C, new tests on the old code | SQLite: 7 failed, 2 passed; release runs: 3 failed. The 2 that pass check that no gap is written | TESTED AND PASSED (they fail as they should) |
| D, new tests before the code existed | All 14 stopped on the missing import | TESTED AND PASSED (they fail as they should) |
| Affected folders and PostgreSQL 17, 95 groups | 4,663 passed, 0 failed, 4 expected failures. 6 PostgreSQL tests were skipped in the SQLite groups and passed in the PostgreSQL groups | TESTED AND PASSED |
| Of these, against PostgreSQL 17, 17 groups | 133 passed, 0 failed, 0 skipped | TESTED AND PASSED |
| Decisions, metrics and hashes under 2.0.0, 3.0.0, 4.0.0 | `test_3c2_never_changes_a_release.py` 6, `test_gaps_never_change_a_release.py` 7, `test_the_data_class_changes_no_decision_and_no_metric` 12 (four classes, three versions) | TESTED AND PASSED |
| Wheel import check | `RESULT: OK` | TESTED AND PASSED |
| No code comments added | Compared with a copy of the tree from before the phase | TESTED AND PASSED |
| PostgreSQL tests of B, C and D on the old code | Written after the code | NOT TESTED |
| Kafka tests, full suite, other PostgreSQL tests | Left to CI | NOT TESTED |

**Two groups failed in the first full run**

- `test_without_step_events.py`: its recorded hash covers the `context_assembled` payload, which lost `query_text`. The hash was **not** replaced. The test now checks that the field is gone, puts the question of the case back, and gets the old hash again. So this field is the only difference.
- `test_http_middleware_overhead_is_reported_and_bounded`: a time limit, 1,054,102 against 1,000,000, on a fully loaded machine. It then passed three times alone, and in a second run of the whole folder.

**Existing tests that were changed.** `test_run_inputs_lifecycle.py`, `test_run_lifecycle.py` and `test_refusal_release.py` read the question from `runs.input_text` or passed it to a changed internal function. They now find the run by its SHA-256 or case. `test_without_step_events.py` is described above.

The PostgreSQL tests ran in a separate container, with disk flushing turned off for part of the run to save time. The container is removed. `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched.

## 7. Files

- **New source:** `storage/input_retention.py`, `entrypoints/input_retention.py`, `entrypoints/gap_report.py`.
- **Changed source:** `evaluation/` (`run_inputs.py`, `plan_executor.py`, `target_builder.py`, `service.py`, `refusals.py`), `storage/` (`agent_profiles.py`, `coverage_gaps.py`, `gap_resolutions.py`, `repositories.py`), `ingestion/dlq.py`, `monitoring/observations/projector.py`, `monitoring_integration.py`, `release/fixture.py`, `schemas/events/lifecycle_events.py`.
- **Other:** `pyproject.toml` (two console scripts), and the runtime tables in `CLAUDE.md` and `docs/operations.md`.
- **New tests:** `test_input_privacy_release.py` with `privacy_support.py`, `test_input_from_the_case.py`, `test_dlq_input_privacy.py`, `test_input_retention.py`, `test_tool_undeclared.py`, `test_tool_undeclared_run.py`, `test_gap_report.py`, `test_postgres_input_privacy.py`, `test_postgres_input_retention.py`, `test_postgres_tool_gaps_and_report.py`.
