# Phase 5A: step events over HTTP

Date: 2026-12-26. Scope: the phase 5A brief, items 1 to 7. It builds on the phase 3A, 3B, 3C-1 and 3C-2 reports and on sections 2 to 6 and 13 of `docs/contracts/agent_event_contract_v1.md`. No migration. `docs/contracts`, `.github` and `monitoring/behavior` were not edited. No Git command was run in this workspace.

**Result:** an external agent can return its own steps with real order, times, parents, `derived_from`, plan and memory steps. A run reported this way over real HTTP is readable at `V3`: the loop and redundant-tools signals are found, and a healthy run gives none. An agent that sends no events is recorded and measured exactly as before.

## 1. For adapter authors

### Request

`POST` to the agent URL. `question` and `context` are unchanged; `run` is new. The header `traceparent` is present only when tracing is on.

```json
{
  "question": "What is the capital of Australia?",
  "context": {
    "agent_id": "travel-agent",
    "agent_version_id": "travel-agent-v2",
    "agent_version": "2.0.0"
  },
  "run": {
    "run_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68",
    "started_event_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:started",
    "producer_id": "agent:travel-agent",
    "schema_version": "1.1"
  }
}
```

### Response

`events` is optional. Without it, `tool_calls`, `model_calls`, `context_resources`, `context_contents` and `citations` work as before.

```json
{
  "content": "Canberra",
  "events": [
    {"event_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:1", "event_type": "model_output", "timestamp": "2026-12-26T10:00:01.200+00:00", "sequence_number": 1, "parent_event_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:started", "derived_from": [], "payload": {"model_id": "model-x", "model_version": "2026-01", "provider": "provider-y", "output_id": "out-1", "input_tokens": 40, "output_tokens": 12, "latency_ms": 310}},
    {"event_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:2", "event_type": "tool_called", "timestamp": "2026-12-26T10:00:01.210+00:00", "sequence_number": 2, "parent_event_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:1", "derived_from": ["3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:1"], "payload": {"call_id": "call-1", "tool_id": "search", "tool_name": "search", "arguments": {"q": "capital of Australia"}}},
    {"event_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:3", "event_type": "tool_completed", "timestamp": "2026-12-26T10:00:01.650+00:00", "sequence_number": 3, "parent_event_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:1", "derived_from": ["3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:2"], "payload": {"call_id": "call-1", "tool_id": "search", "tool_name": "search", "result": "Canberra is the capital.", "success": true, "error_code": null, "latency_ms": 440}},
    {"event_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:4", "event_type": "model_output", "timestamp": "2026-12-26T10:00:02.100+00:00", "sequence_number": 4, "parent_event_id": "3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:3", "derived_from": ["3f2a9c5e-7b1d-4c86-9e0a-5d4b2f7c1a68:3"], "payload": {"model_id": "model-x", "model_version": "2026-01", "provider": "provider-y", "output_id": "out-2", "input_tokens": 70, "output_tokens": 3, "latency_ms": 420}}
  ]
}
```

### Rules

| Field | Rule |
|---|---|
| `event_id` | Required. 1 to 64 printable characters, unique across all runs. Build it from `run_id` |
| `event_type` | Required. One of the 22 types below, or a namespaced name such as `demo.step` |
| `timestamp` | Required, ISO 8601 with a timezone. If the time is not known, leave it out and send `payload.time_basis = "UNKNOWN"` |
| `sequence_number` | Required whole number. Number the steps 1, 2, 3 without a hole. The order of the list means nothing |
| `parent_event_id` | Optional. Must name an event of this run |
| `derived_from` | Optional. Leave it out for "not reported"; send `[]` for "used nothing" |
| `payload` | As in the contract for that type |

- **Do not send** `run_id`, `producer_id`, `evidence_basis`, `system_id`, `system_version`, `schema_version` or `trace_id`. The platform sets them. The same value is accepted; another value fails the run.
- **Give `tool_called` and `tool_completed` the same parent:** the model output that asked for the call. The redundant-tools rule compares completed calls with the same parent. If each result has its own call as parent, the rule runs but can never find anything.
- **Use a new `call_id` for every call in a run.**
- **Put citations in `context_assembled.payload.citations`.** The separate `citations` list is not used when `events` is present.
- **Use one way only.** An event sent both here and through Kafka is refused when its content differs, and the system id normally does.

Allowed types: `model_called`, `model_output`, `tool_called`, `tool_completed`, `retrieval_started`, `retrieval_completed`, `error`, `recovery_attempted`, `recovery_completed`, `context_assembled`, `context_resource_used`, `context_updated`, `agent_action`, `verification_attempted`, `counter_evidence_requested`, `answer_revised`, `abstention`, `behavior_pattern_detected`, `plan_created`, `plan_changed`, `memory_read`, `memory_written`.

## 2. What the platform does

**Refused.** One bad event fails the run with `INVALID_OUTPUT`, none of its steps are stored, and one `EVENT_REFUSED` gap with stage `agent_output` names the first cause:

| Code | Cause |
|---|---|
| `EVENT_TYPE_NOT_ALLOWED` | Lifecycle, `answer_generated`, evaluation, policy, human review or unknown type |
| `FIELD_SET_BY_PLATFORM` | A platform field with another value |
| `UNKNOWN_FIELD` | Any other field in the entry |
| `EVENT_ID_REUSED` | The id belongs to another run, to a lifecycle event, or to two different contents |
| `PARENT_NOT_FOUND`, `PARENT_CYCLE` | The parent is not in this run, or leads back to the event |
| `INVALID_ENVELOPE`, `SCHEMA_VALIDATION_ERROR`, `INVALID_JSON`, `NOT_A_JSON_OBJECT`, `MESSAGE_TOO_LARGE` | From the validator, or the same meaning |
| `EVENT_LIMIT_EXCEEDED`, `PAYLOAD_LIMIT_EXCEEDED` | Profile limits of 3C-2 |

If `events` is not a list at all, the run fails with `INVALID_OUTPUT` as for the other lists, without a gap row.

**Kept, with a gap:**

| Case | Kind | Code |
|---|---|---|
| `timestamp` more than 5 seconds before the request | `FIELD_MISSING` | `timestamp.BEFORE_REQUEST` |
| `timestamp` more than 5 seconds after the answer | `FIELD_MISSING` | `timestamp.AFTER_ANSWER` |
| Counts differ from a list that was also sent | `TOTALS_MISMATCH` | `TOOL_CALLS_DIFFER`, `MODEL_CALLS_DIFFER`, `CONTEXT_RESOURCES_DIFFER`, `CITATIONS_DIFFER` |

`FIELD_MISSING` was chosen for times because a usable time is what is missing. No kind exists for a wrong time, a new one needs a migration, and `RUN_CONTRADICTORY` describes the state of a whole run. The time itself is stored as sent.

A missing or repeated sequence number is kept too. The run is then `INCOMPLETE` or `CONTRADICTORY` under the existing rules.

**Closing the run.** `last_sequence` for the agent is the highest number the platform stored. `answer_generated` keeps the worker as producer; its parent is the last agent event in contract order.

## 3. Two faults prevented

1. **Memory.** The completeness check built a set of all numbers up to `last_sequence`. That number now comes from the agent, so one event numbered 2,147,483,647 could have exhausted the worker. It now counts the numbers that are present. The rule and its results are unchanged.
2. **Parents on PostgreSQL.** `parent_event_id` is a foreign key. A child listed before its parent would fail there and pass on SQLite. Steps are stored parents first, and an unknown parent is refused on both.

## 4. Readers that assumed worker-built steps

`target_builder`, the metrics, the event statistics, `run_models` and the behaviour mapper read these runs without a change. INSPECTED ONLY, except where section 5 names a test. These assumptions held while the worker built every step:

| Reader | Assumption | Effect with reported events |
|---|---|---|
| `evaluation/target_builder.py` | One `context_assembled` per run | Only the last one is used for retrieval, citations and groundedness |
| `monitoring/behavior/from_events.py` | None; it joins the citations of all of them | With several, it can see more citations than the metrics do |
| `target_builder.py`, `monitoring_integration.build_run_records` | `call_id` is unique in the run | Calls with a reused id are merged into one |
| `from_events.py` | Same | A reused id makes the arguments ambiguous, so the loop rule leaves those calls out |
| `evaluation/service.py`, `monitoring_integration.load_run_monitoring_context` | A run has at most 1,000 registered events | **Was a defect, now fixed.** See section 9 |

The first four rows were left as they are, because a change could move metric values of existing agents.

## 5. What must not change

| Rule | Proof | Label |
|---|---|---|
| Decisions, hashes and metric values under 2.0.0, 3.0.0, 4.0.0 | `tests/release/test_3c2_never_changes_a_release.py`, unchanged, with values recorded before 3C-2 | TESTED AND PASSED |
| Agents that send no events | `test_without_step_events.py`: one hash over all stored events, metric results, gaps and run states, recorded twice from the code before this phase | TESTED AND PASSED |
| Invokers without the new argument | `test_an_agent_that_does_not_take_the_run_context_is_called_as_before`, and all existing invokers in the tests, unchanged | TESTED AND PASSED |
| 3A to 3C rules | Their existing tests, SQLite and PostgreSQL. No existing test was changed in this phase | TESTED AND PASSED |

## 6. Verification

This section is the first delivery. The review fix has its own checks in section 9. Every run below was made after the last change of that delivery to source and test code. A checksum of all 11 changed or new Python files was equal before and after.

| Check | Result | Label |
|---|---|---|
| Affected directories, SQLite (285 files) | 6,225 passed, 0 failed, 21 expected failures, 24 skipped because they need PostgreSQL | TESTED AND PASSED |
| Affected gated tests, PostgreSQL 17 (31 files, a fresh database per file group) | 207 passed, 0 failed, 0 skipped | TESTED AND PASSED |
| New tests, included above | 88 SQLite, 8 PostgreSQL | TESTED AND PASSED |
| End-to-end over a local HTTP server: healthy, loop, redundant calls | 3 passed. All six reports are produced; `redundant_tools` is not `NOT_OBSERVABLE` | TESTED AND PASSED |
| `test_benchmarks.py -k overhead_is_reported` | 4 passed | TESTED AND PASSED |
| Package import check | `RESULT: OK` | TESTED AND PASSED |
| `ruff check --isolated --select F821` on `src`, `tests`, `tools` | All checks passed | TESTED AND PASSED |
| JSON example of section 1 | Accepted by the real step validation; not sent through a full run | TESTED AND PASSED |
| Full suite, Kafka tests, rest of `test_benchmarks.py` | Left to CI | NOT TESTED |

**Tests first:** before the source change, two new files failed to import the missing code and the three end-to-end tests failed; the "no events" reference passed. The first run with the new code had three failures, all mistakes in the new tests (a fixed time against a moving clock, a sample word that also appears in the message, a trace flag pattern that was too strict). They were corrected; no check was removed for them.

**One run was repeated:** two runners overlapped for a while and ran four file groups twice at once. Those results were discarded and the groups were run again alone. The totals above contain only clean runs.

**Breaks on a copy, 15 of 15 caught (TESTED AND PASSED):**

| Item | Break |
|---|---|
| 1 | Request does not name the run; no `traceparent`; executor passes no run |
| 2 | Agent overrules platform fields; unknown field ignored |
| 3 | Any known type accepted; id of another run not refused |
| 4 | Events do not replace the lists; no gap for different counts |
| 5 | Events not validated; no gap for a bad time; parents stored after children (caught on PostgreSQL) |
| 6 | `last_sequence` is a count instead of the highest number; answer's parent is the last stored event |
| 7 | Parent lost on the way to the readers |

**Clean-up:** the disposable container and its password file are removed, and the password is in no file of the repository. `aidledger-c1-db-1` and `aidledger-t4-pg` were not touched and are still running.

**Not from this phase:** `.github/workflows/ci.yml` changed at 15:56 while this phase was running. No command of this phase wrote to it. Compared with another local copy, it has longer timeouts and installs the `oidc` extra. It was left as it is.

**Files.** New: `evaluation/step_events.py`, five test files in `tests/evaluation`, one in `tests/integration`, this report. Changed: `evaluation/plan_executor.py`, `evaluation/engines/http_invoker.py`, `evaluation/run_lifecycle.py`, `storage/completeness.py`.

## 7. Choices made without asking

1. **`run` in the request** is a new top-level object, so nothing inside `context` changed.
2. **Only an invoker that says so gets the run.** `HttpAgentInvoker` sets `accepts_run_context`; every other invoker is called as before.
3. **`events: null` counts as absent, `events: []` as present** and replaces the other lists with nothing.
4. **Unknown fields are refused**, also `step_id`, `session_id` and `correlation_id`, which the contract knows but the brief does not list. Dropping them silently would hide a loss.
5. **`behavior_pattern_detected` is allowed**, because the brief's list of refused types does not name it. It is closer to a judgement than to a step; the owner may want to refuse it.
6. **`sequence_number` is required.** The platform does not guess an order.
7. **Context and citation counts** are compared too, not only tool and model calls, so a list that `events` replaces never disappears without a trace.
8. **A trace id** sent while the platform has none counts as another value and is refused.
9. **Payloads are stored as sent**, as for worker-built steps, so `citations` in `context_assembled` is kept.

## 8. Limits

- Everything in `events` is the agent's own claim. The platform checks its form, not its truth.
- If the agent reports `STEP_LIMIT`, the run fails and its events are not stored, as before for the other lists.
- Limits are checked while storing, inside one transaction. A refusal rolls back every step.
- A request retried after `429`, `5xx` or a lost connection carries the same `run_id`. Only the events of the accepted response count.
- An agent that sends a wrong clock fails nothing. Its times are stored and marked.

## 9. Review fix: runs with more than 1,000 events

**Defect.** `EventRepository.list_for_run` returned at most 1,000 events and did not say so. `EvaluationService._build_target` and `load_run_monitoring_context` used that default. The final event of a longer run was not read, so a refusal was lost and the release was allowed. The first version of this report listed it as a limit; that was wrong.

**Fix.** `EventRepository.list_all_for_run` reads every event of a run with one query and orders them once. Both readers use it with `registered_only=True`. `list_for_run` keeps its signature and result, takes its page from the same method, and its description now says that it can end early. The advice to keep `limits.max_events` below 1,000 no longer applies.

| Refusal of one case | 2.0.0 | 3.0.0 | 4.0.0 |
|---|---|---|---|
| After 10 tool calls, old and new code | blocked | inconclusive | inconclusive |
| After 600 tool calls, old code | **allowed** | **allowed** | **allowed** |
| After 600 tool calls, new code | blocked | inconclusive | inconclusive |

The 600-call rows are the same when the calls come through the `events` list. A run with 600 calls and no refusal is allowed under all three, before and after.

Decisions already stored for runs above 1,000 events are not recomputed. Evaluating such a run again can give another result.

### Every method with a default limit

All `limit`, `*_limit` and page-size defaults in `src` were listed by a script, with every call. INSPECTED ONLY, except the two fixed readers.

| Caller or method | Default | Result |
|---|---|---|
| `EvaluationService._build_target` | 1,000 events | **Fixed** |
| `load_run_monitoring_context` | 1,000 events | **Fixed** |
| `EventTelemetryStatisticsService` | pages of 250 | Safe: reads until the last page. It sorts the run again for every page, so it is slow on long runs |
| `RelationshipAnalysisService` | pages of 250 | Safe: reads until the last page |
| `EvaluationResultRepository.list_for_run` (release, statistics, judge labels) | none | Safe |
| `EvaluationCaseRepository.list_for_dataset` (executor, release, datasets) | none | Safe |
| `AnalysisEngine` contexts, `AnalysisService.summarize_agent` | 1,000 signals | Safe: the result says that the limit was reached. No runtime caller |
| `claim_jobs`, outbox `claim_pending`, `list_pending`, `list_claimable` | 1, 100, 100, none | Safe: work queues, the rest is taken next time |
| API lists of runs and evaluations | 50 or 100 | Safe: the caller chooses the page; nothing decides from it |
| `CoverageGapRepository.totals`, `run_states`, `GapResolutionRepository.states` | 100 | Safe today: no caller in `src` or `tools`. They do not say when they cut |
| Other repository lists (`list`, `list_by_type`, `list_versions`, `list_for_agent_version`, detail tables, audit) | 100 or 1,000 | Safe today: no caller in `src` or `tools` |
| `PriorEvidenceProvider.fetch_for_agent` | 100 risk records | **Needs a decision.** Oldest first, so the newest risks of an agent are dropped silently. It feeds planning, not a metric, signal or decision, and nothing in `src` constructs it |
| `MemoryEvidenceStore.fetch_for_agent` | 100 memory records | **Needs a decision.** Most frequent first, the rest dropped silently. Used by the memory gate, which only advises planning and is not wired to a runtime |
| `reconcile` | 25 executions | **Needs a decision.** Oldest first and failed ones stay in the list. If 25 executions fail for good, a sweep never reaches the newer ones. It is a manual call today |

### Verification

| Check | Result | Label |
|---|---|---|
| New tests on the old code | 600-call refusal: 6 of 6 failed with `allowed`. Long-run context: failed, 500 of 600 calls read. The two tests of the new method failed because it did not exist | TESTED AND PASSED (they fail as they should) |
| 10-call refusal and 600 calls without a refusal, old code | all passed, as expected | TESTED AND PASSED |
| `tests/release/test_refusal_release.py`, new code | 19 passed, 12 of them new | TESTED AND PASSED |
| `tests/monitoring/test_long_run_context.py`, new code | 3 passed: complete context, one query and one ordering, unregistered events only when asked for | TESTED AND PASSED |
| Runs up to 1,000 events: `test_3c2_never_changes_a_release.py` and `test_without_step_events.py`, both unchanged | passed, all recorded decisions, hashes and metric values equal | TESTED AND PASSED |
| Affected folders on SQLite: evaluation, storage, monitoring, release, statistics, ingestion, orchestration, analysis, and `test_semantics_enforcement.py` (174 files) | 2,834 passed, 0 failed, 4 expected failures, 18 skipped because they need PostgreSQL | TESTED AND PASSED |
| Import check; ruff F821 | `RESULT: OK`; all checks passed | TESTED AND PASSED |
| PostgreSQL tests for this fix | Not run locally; the query is the old one without the cut | NOT TESTED |
| Full suite | Left to CI | NOT TESTED |

The 12 new release tests are slow: each stores real releases, some with runs of more than 1,200 events. The six tests of one version took almost 10 minutes here with three groups in parallel. Watch the CI time limit.

Changed files: `storage/repositories.py`, `evaluation/service.py`, `monitoring_integration.py`, `tests/release/test_refusal_release.py` (additions only), new `tests/monitoring/test_long_run_context.py`, this report.

## 10. Question: keeping the events of a run that ends with STEP_LIMIT

No code was changed for this. INSPECTED ONLY.

**Today.** The executor raises as soon as it sees `STEP_LIMIT`, before any step is stored. Then the run is closed with `run_failed`. The steps are lost, although a run that hit its limit is where a loop is most likely.

**Smallest safe way.** Store the steps in the same transaction that closes the run as failed:

1. For `STEP_LIMIT` with an `events` list only, the failing path receives the answer.
2. In one transaction: lock the run, check that it is still running, store the steps with the existing `_store_reported_steps` (same validation, limits and gaps), then call `fail_open_run` with `STEP_LIMIT`. `run_failed` also carries `last_sequence` for the agent, so completeness works.
3. No `answer_generated`, no final answer. The status goes from `running` straight to `failed`; there is never a moment when it looks completed.
4. If a step is refused, that transaction is rolled back, and the run is closed as today with one `EVENT_REFUSED` gap.
5. The original error is still raised, so the execution fails exactly as now.

**Why it still counts as failed.** The release service, the reuse of runs and the monitoring context accept only runs with status `completed`. No evaluation result is written, so no metric or decision can use the steps. The behaviour mapper can read them, which is the purpose. No migration is needed, and the contract already allows `last_sequence` in `run_failed`.

**To know before doing it:**

- Storing an event also writes its observations and a `monitoring` evidence record. Relationship analysis and the event statistics do not check the run status. Neither is started by a runtime today, but they should be told to skip failed runs, or to label them, before they are.
- An agent that does not build `event_id` from `run_id` would now be refused on a retry, because its ids already belong to the failed run.
- Tests needed: the steps are stored and the run is failed; no result, no answer and the same error; a bad step leaves only the gap; a crash between the two parts stores neither; the release outcome is the same as today.

**Decision for the owner:** if a step is refused in such a run, should the stop reason stay `STEP_LIMIT`, or become `INVALID_OUTPUT` as in rule 5 of the brief? I recommend `STEP_LIMIT` plus the gap, because that is why the run ended.
