# Error handler H4: why did this case fail? (design)

2026-12-30. Paths are under `src/ai_eval_platform/`. **[I]** = INSPECTED ONLY: read in the code, not run. Built so far: only `evaluation/investigation.py`, connected to nothing.

## 1. When it runs

| Option | For | Against |
|---|---|---|
| Inside the job | same conditions | holds the lease and delays the decision; a crash in it could fail the job |
| **After the job, own work item** | the result is already final; works for failed jobs | conditions may have changed since |
| Only on request | simplest | often hours later, so more `NOT_REPRODUCED` |

**Recommended: after the job.** When a job ends as `completed` or `failed` (never `retry_pending`) and the setting is on, the same transaction writes one row per failed case. The worker takes such rows only when no job is due. A failed job stays failed and has no decision; the report shows the investigation beside it. Today the first failed case ends the pass (`evaluation/plan_executor.py:852-873` [I]) and the old version is asked first (`:1747-1759` [I]). So there is usually one failed case per job, and the limit of 30 matters only after phase 7.

**Open point for later:** because a job stops at its first failed case, only one case per version is investigated.

## 2. Where it is stored

**Two new tables**, in the next free migration: `case_investigations` (job, failed run, both versions, control case, state, reason, verdict, lease; unique per failed run) and `investigation_requests` (experiment, number, times, outcome, failure codes; unique per investigation, experiment and number). No answer text is kept.

| Alternative | Why not |
|---|---|
| New cause in `agent_call_attempts` | needs a run and shares one number per question (`migrations/0027_agent_call_attempts.sql:7,18,20` [I]), so it would use up the limit of 3 |
| Marked rows in `runs` | every reader in section 3 would need a filter; one forgotten filter changes a result |
| JSON on the job row | no safe record of a request before it is sent |

## 3. Readers that would be wrong if it wrote ordinary rows

| Data | Readers, all [I] |
|---|---|
| Runs | `evaluation/run_lifecycle.py:255-262` (closes it as lost), `storage/repositories.py:470-484,1637-1650`, `release/run_evidence.py:99`, `release/case_outcome_evidence.py:304-311`, `monitoring_integration.py:232,458`, `run_lifecycle.py:52,111,157`, `evaluation/service.py:279,382`, `storage/input_retention.py:79`, `api/runs.py:37,101`; `tools/full_run/compare.py:153,250`, `tools/full_run/scenarios.py:106,401`, `tools/signal_measurement/platform_run.py:135` |
| Events | `release/run_evidence.py:40,48`, `evaluation/service.py:383`, `monitoring_integration.py:240`, `statistics/event_telemetry.py:63,126`, `storage/repositories.py:961,1191-1267,1407`, `storage/input_retention.py:83,116`, `api/runs.py:45`; `compare.py:255` (the last run of a case wins, `:258`), `scenarios.py:96,226,256`, `platform_run.py:139` |
| Attempts | `storage/agent_call_attempts.py:141-151,293-311`, `storage/agent_call_numbers.py:41,55-66`, `storage/coverage_gaps.py:429-438`; `compare.py:281`; the H3 limit |
| Gaps | `storage/coverage_gaps.py:156-223`, `storage/gap_resolutions.py:126-134,156-169,238`, `entrypoints/gap_report.py:21`; `scenarios.py:117` |

With the new tables none of them sees an investigation. It runs no evaluator and writes no run, event, attempt, result or gap.

## 4. What is worth investigating

| Code | Investigate? |
|---|---|
| `CONNECTION_FAILED`, `CONNECTION_LOST`, `SERVICE_UNAVAILABLE`, `SERVER_ERROR` | yes; a dead server costs one request |
| `REQUEST_REJECTED`, `INVALID_RESPONSE` | yes, may depend on the question. Not yet with `STEP_REFUSED`, see H4c |
| `PLATFORM_TIMEOUT` | yes; H3 forbids it for the result, not for an investigation |
| `AUTH_REJECTED`, `ENDPOINT_NOT_FOUND` | no: fix the key or the address |
| `RATE_LIMITED` | no: more requests make it worse |
| `UNKNOWN` | no: "the same kind" cannot be checked |
| Stop `STEP_LIMIT` | yes |
| Stop `TIMEOUT`, `INVALID_OUTPUT`, `AGENT_ERROR` | by the failure code or claimed code beside it; without one, no |
| Stop `COMPLETED`, `AGENT_REFUSED` | no: the agent answered. A wrong answer is outside H4 |
| Stop `CANCELLED`, `WORKER_LOST` | no: the platform stopped, not the agent |
| Claimed `CONTEXT_LIMIT`, `INVALID_STEPS`, `MODEL_UNAVAILABLE`, `TOOL_UNAVAILABLE` | yes |

Before the first request, `is_repeating_harmless` (`evaluation/repeat_policy.py:244-257` [I]) must be true for both versions. Otherwise the case is "not investigated", with `NOT_PROVEN_HARMLESS_TEXT` (`:20-24` [I]) and the version it is about. If an experiment shows an undeclared tool, the investigation stops there.

## 5. Order and early stop

Always the same order: control case (1), same case (3), other version (2), so at most 6 requests. The caller says which kind of control case there is (section 6); the module never guesses it.

**The control passes** (both kinds):

- One answer and one same failure of the same case: `SUSPECT_UNSTABLE` after 3 or 4. Three answers: `NOT_REPRODUCED` after 4.
- Three same failures, and the other version answers 2 of 2: `SUSPECT_NEW_VERSION` or `SUSPECT_OLD_VERSION`, whichever version failed. It fails the same way 2 of 2: `SUSPECT_OLD_DEFECT_OR_CASE`. Both take 6.

**The control fails the same way:**

- `ANSWERED_BEFORE`: `SUSPECT_ENVIRONMENT` after 1. It worked earlier in this job, and now it does not.
- `NOT_ASKED_BEFORE`: go on, because this alone cannot tell the version from the environment.
  - Three same failures, and the other version answers 2 of 2: `SUSPECT_VERSION_NEVER_WORKED`, for the version that failed, new or old.
  - Both versions fail the same way, 3 of 3 and 2 of 2: `SUSPECT_ENVIRONMENT`.
  - One answer and one same failure: `SUSPECT_UNSTABLE`. Three answers: `UNKNOWN`, because the control failed.

**The control fails differently, or its result is lost:** `UNKNOWN` after 1. **No control case:** `UNKNOWN`, nothing is sent.

One hard case at the start therefore never makes a working version look broken: its control case passes. **Limit that stays:** if the first two cases are both too hard for this version and fail the same way, it still looks like `SUSPECT_VERSION_NEVER_WORKED`. The text says "0 of 2 cases" for that reason.

Everything else is `UNKNOWN`. A request is sent only if a verdict is still possible with what is left. For one kind of control case, less information gives the same verdict or `UNKNOWN`.

**The same failure** means equal failure code, stop reason, claimed code and detail code. The HTTP status and the field are not compared. A different failure is counted and shown apart, and never supports "every time". A request without a result counts as sent.

**Origin.** A verdict is only as strong as its weakest failure. A claim that the agent repeats stays `SAID`: otherwise an agent could turn its own word into an observation by repeating it. A step limit is also the agent's word (`plan_executor.py:1672-1677` [I]). `NOT_REPRODUCED` is `OBSERVED`, because answers arrived.

## 6. Control case

| Kind | When | Which case |
|---|---|---|
| `ANSWERED_BEFORE` | this version completed a case in this job | the same dataset first, then answered at the first request, then the lowest `case_id` |
| `NOT_ASKED_BEFORE` | this version answered nothing in this job | the first other case of the same dataset, by `case_id` |
| `NONE` | nothing answered, and the dataset has no other case | none; nothing is sent |

Cases are asked in the order of `case_id` (`storage/repositories.py:2187` [I]), so the choice is the same for the same data. The kind and the case are stored before the first request and never derived later from a missing or lost result.

Asking a case that the job never reached is allowed, because an investigation writes no result of the job. The rule about harmless requests (section 4) covers it like any other request.

## 7. What a person sees

| Verdict | Example |
|---|---|
| `SUSPECT_ENVIRONMENT` | We suspect the environment. Case 3 worked earlier in this job and now fails the same way (1 of 1). Seen by the platform. |
| `SUSPECT_NEW_VERSION` | We suspect the new version. It fails case 12 again (3 of 3). The old version answers it (2 of 2), and the new one still answers case 3 (1 of 1). Seen by the platform. |
| `SUSPECT_OLD_VERSION` | We suspect the old version. It fails case 12 again (3 of 3). The new version answers it (2 of 2), and the old one still answers case 3 (1 of 1). Seen by the platform. |
| `SUSPECT_VERSION_NEVER_WORKED` | We suspect this version, or the way it is started; the platform cannot tell them apart. It answered none of the different cases that were tried (0 of 2 cases), and failed case 1 again (3 of 3). The other version answers case 1 (2 of 2). Seen by the platform. |
| `SUSPECT_ENVIRONMENT`, control `NOT_ASKED_BEFORE` | We suspect the environment. Both versions failed the same way: this version in 2 of 2 cases, the other version in case 1 (2 of 2). The platform cannot rule out a common defect of both versions. Seen by the platform. |
| `SUSPECT_OLD_DEFECT_OR_CASE` | We suspect an old defect, or the case itself. Both versions fail case 12 the same way (3 of 3 and 2 of 2). Case 3 works (1 of 1). Only the agent says why. |
| `SUSPECT_UNSTABLE` | We suspect that the agent is unstable. The same question failed 1 of 2 times. Case 3 works (1 of 1). |
| `NOT_REPRODUCED` | The failure did not come back. The agent answered 3 of 3 times. The first failure still counts. |
| `UNKNOWN`, no other case | We do not know. The dataset has only one case, so there is nothing to compare with. |
| `UNKNOWN`, result lost | We do not know. The result of the control case was lost, so there is nothing to compare with (0 of 1). |
| Not investigated | The limit of 30 requests for this job was reached. Case 14 was not investigated. |

"Answers" never means "answers correctly", and the report says so once.

## 8. A worker dies

The row of a request is committed **before** the request is sent, under a lease with a token like that of a job (`storage/repositories.py:3702-3712` [I]). A second worker closes an open row as `NO_RESULT`, never sends it again, and continues from the stored rows. Before each request the worker locks the job row, checks its token and counts the requests of the case and the job. A late answer of the old worker is refused by the token. Cost: a worker that dies during the control case leaves `UNKNOWN`.

## 9. Slices

| Slice | Files | Tests that fail first |
|---|---|---|
| H4b storage | migration, `storage/models.py`, new `storage/case_investigations.py` | row before the request; a closed row never changes; two workers never exceed 6 or 30; other tenant refused |
| H4c asking | new `evaluation/investigation_requests.py`, `evaluation/plan_executor.py` | exactly one HTTP request, so an invoker with `max_attempts=1` (without a listener it repeats, `evaluation/engines/http_invoker.py:746-749` [I]); a refused step is a failure although nothing is stored; an undeclared tool stops it |
| H4d running | `worker/evaluation_worker.py`, `release/service.py`, worker settings | off by default; hashes, results, decisions and all tables of section 3 unchanged; jobs go first; killed worker; both versions harmless |
| H4e report | `tools/full_run/compare.py` | one text per verdict; every failed case is listed |

H4c needs care. Steps are checked while they are stored (`plan_executor.py:420-447` [I]), so an unstored answer with a bad step would look like a pass. The agent also gets a run id (`http_invoker.py:590-596` [I]). It should get a fresh one that is not in `runs`; events it sends over Kafka for that id then fail (`storage/repositories.py:1114-1118` [I]), and their effect on the ledger must be tested.

## 10. Decisions made (owner, 2026-12-30)

1. The old version fails 3 of 3, the new one answers 2 of 2 and the control passes: `SUSPECT_OLD_VERSION`.
2. If this version answered nothing in the job, the control case is the first other case of the dataset (`NOT_ASKED_BEFORE`). This replaces the earlier rule "answered no case", which usually meant only one case. Without a second case nothing is sent. A control case without a result gives `UNKNOWN`.
3. A claim that the agent repeats stays `SAID`.
4. The control case is asked first. Known limit: if the environment breaks after it, `SUSPECT_OLD_DEFECT_OR_CASE` can be wrong.
5. HTTP 429 is not investigated.
6. Wrong answers belong to phase 7.
7. It starts after the job, only when the setting is on. A command for old jobs comes later.
