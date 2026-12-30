# Error handler H3: one safe place for repeats (design)

2026-12-30. Design only. **All current-code statements are INSPECTED ONLY; no tests were run.** Paths are under `src/ai_eval_platform/` unless stated.

## 1. Paths that can repeat a question

- **HTTP:** `_post` retries {429,500,502,503,504} and non-timeout `URLError` (3 tries) (`evaluation/engines/http_invoker.py:88,99,663-694`); `_repeats` calls `may_repeat` (`:713-723`; `evaluation/run_attempts.py:98-157`). H3b keeps this short repeat and makes it ask the shared decider.
- **Job:** `FailedAttempt.count` increments `attempt_count` and sets `retry_pending` iff `attempts < max_attempts and not never_repeated` (`release/failed_attempt.py:25-40`; `release/service.py:1385-1387`; `worker/evaluation_worker.py:434-472`). `never_repeated` blocks only `STEP_LIMIT` and claimed codes (`evaluation/agent_stop.py:42-56`). Limit 3 (`orchestration/api_trigger.py:235,712`).
- **Reclaim:** `claim_jobs` re-leases expired rows but leaves `attempt_count` unchanged (`storage/repositories.py:3620-3720`); worker closes lost runs (`worker/evaluation_worker.py:197-213`). Lost worker uncounted today.
- **Reconcile/triggers:** reconcile selects failed/expired rows and calls `resume_execution` as `PERSON` (`release/service.py:964-1033`), never closing lost runs or counting. Change trigger resumes without a policy (`orchestration/change_trigger.py:420-468`); API trigger creates a new execution after failed/completed (`orchestration/api_trigger.py:584-620,675-687,702-718`), which owner calls a new execution.
- **Stale worker:** `_store_repeat` locks the execution, reloads the run, and returns false unless `run.status == RUN_STATUS_RUNNING` (`evaluation/run_attempts.py:141-157`). A reclaim closes the run, so a stale worker does not send after takeover. The earlier claim that it could was wrong.
- **Pause:** HTTP pause is synchronous, numeric `Retry-After` only, 8 s cap, no persisted `available_at` (`http_invoker.py:743-773`); it stays in H3b.

## 2. Worst-case multiplication today

One version/case: 401/403/404/400 = HTTP 1 × job 3 = **3**; 429/500/502/503/504 = HTTP 3 × job 3 = **9**. Always-dying worker is **unbounded** (reclaim never counts); reconcile-resumed failed rows are uncounted. New shared limit: **3 requests per execution, version and case** from `agent_call_attempts`.

## 3. What repeats today

| Outcome | HTTP | Job | `reached_agent` |
|---|---|---|---|
| Completed answer (`COMPLETED`, `AGENT_REFUSED`, wrong/empty) | no | no | YES |
| `STEP_LIMIT`; four claimed codes | no | no | YES (`agent_stop.py:42-56`) |
| `INVALID_OUTPUT`, `INVALID_RESPONSE`, unknown claim | no | **yes** | YES/MAYBE; unknown claim → invalid output (`evaluation/plan_executor.py:1620-1635`); agent-reported `TIMEOUT`/`AGENT_ERROR`/`CANCELLED` also → invalid output (`:1653-1670`) |
| `CONNECTION_FAILED` | yes on `URLError` | yes | NO mostly; MAYBE once connected |
| `CONNECTION_LOST` | only via `URLError`; direct reset no | yes | MAYBE |
| `AUTH_REJECTED`, `ENDPOINT_NOT_FOUND`, `REQUEST_REJECTED` | no | yes | MAYBE |
| `RATE_LIMITED`, `SERVICE_UNAVAILABLE`, `SERVER_ERROR` (501 not HTTP-retried) | yes | yes | MAYBE |
| `PLATFORM_TIMEOUT` | no | yes | NO on connect, MAYBE on read (`http_invoker.py:426-435,679-709`) |
| `UNKNOWN` | no | yes | MAYBE |
| `WORKER_LOST` | n/a | reclaim/reconcile **yes, uncounted** | `NULL` on closed open rows (`storage/agent_call_attempts.py:296-299`) |

Mapping `evaluation/agent_failure.py:53-107`; old counts `tests/evaluation/test_agent_failure_codes.py:111-153`, `tests/worker/test_claimed_stop_codes.py:75-100`.

## 4. Owner repeat policy

Implemented in pure `evaluation/repeat_policy.py` (`decide_repeat`), checked in this order:

1. **Never, even when `reached_agent` is NO:** an answer (`COMPLETED`, `AGENT_REFUSED`), invalid output, `STEP_LIMIT`, a claimed stop code, HTTP 504, 501, every 5xx not named in step 3, every 4xx except 429, and cancelled.
2. **NO:** repeat (`NOT_REACHED`) when the request never reached the agent.
3. **May have reached (MAYBE or YES):** repeat only after exact HTTP 429, 500, 502, 503, a failed/lost connection, or a lost worker, and only when harmless.
4. **Everything else:** never, including timeout while waiting and unknown failure.
5. Unknown `reached_agent` counts as MAYBE. Contradictory input never repeats.
6. **Harmless (`is_repeating_harmless`):** newest profile has at least one tool and every tool READ, or no tools with `capabilities.tools` NO, or `write_handling` STAND_IN/ISOLATED_COPY. Not harmless without a profile, unknown tools, or an agent seen using an unnamed tool. `NOT_PROVEN_HARMLESS` carries fixed text telling the user what to declare.
7. **Limits:** 3 requests per execution/version/case across HTTP, job and lost workers from `agent_call_attempts`; job keeps its own 3-attempt limit, lost worker counted. At 3 requests, stop with `LIMIT_REACHED`.

`RepeatDecision` always has `repeat`, a stable `RepeatReason` (`NOT_REACHED`, `HARMLESS_PASSING_FAILURE`, `NOT_PROVEN_HARMLESS`, `NEVER_REPEATED`, `LIMIT_REACHED`), and optional fixed message. H3a is this module and tests only; nothing is connected.

## 5. What the capability profile proves

`CapabilityState` YES/NO/UNKNOWN (`schemas/agent_profile.py:36-39,63-69`); tool `READ`/`WRITE`, undeclared = WRITE (`:49-57,72-82`); `write_handling` STAND_IN/ISOLATED_COPY (`:54-56,125`). Owner's harmless rule uses these declarations; it is policy, not proof. The platform cannot prove tool-list completeness, truthful effects, no hidden writes, no write from a failed request, or real isolation (`docs/reports/phase_5d_full_run.md:22,71`). An undeclared tool seen by the agent overrides a harmless profile.

## 6. Answered cases are not asked again (H3c)

Keep the first answer. **No migration, no successor evaluation run, no copied scores.** A case with a completed run keeps that run/result; a repeated job finds the stored run through `agent_call_attempts` and computes metrics again instead of calling the agent. Results are keyed by `(evaluation_run_id, case_id, metric_name)` (`storage/repositories.py:2326-2384`; unique indexes `storage/models.py:842-866`). Today resume reuses only fully completed evaluation runs; otherwise asks every case again (`release/service.py:809-814,1035-1054`; `evaluation/plan_executor.py:850-875,1437-1464`). Evidence still requires one completed evaluation run per version/dataset and one agent run per case (`release/case_outcome_evidence.py:259-310`; `release/statistical_gate.py:83-119`; `release/comparison_evidence.py:71-88`). Rules `2.0.0`–`5.0.0`, decisions and hashes stay unchanged; the predecessor is never rewritten.

## 7. Lost workers, reclaim and reconcile (H3d)

One locked recovery path for worker reclaim and reconcile:

1. Lock execution; require `running`, expired lease and observed token. Close lost runs/open attempts in the same transaction (`evaluation/run_lifecycle.py:246-281`; `storage/agent_call_attempts.py:296-299`).
2. Count the lost worker once toward job `attempt_count` (max 3) and once toward the question's request count (max 3); `agent_call_attempts` is the shared source.
3. Apply the decider. Lost worker `reached_agent` is unknown = MAYBE; it repeats only when harmless and within limits. An open unanswered attempt is not assumed harmless.
4. Reconcile closes lost runs and obeys these rules instead of calling `resume_execution` directly. Completed cases are reused under H3c and not re-asked.
5. Before any repeat send, the stored run must still be `running` under its lease; an already reclaimed run sends nothing.

## 8. Short HTTP repeat and shared count

The short HTTP repeat stays. Every HTTP or job repeat calls `decide_repeat` with code, exact status, stop reason, claimed code, reach and harmless; `requests_sent` comes from current `agent_call_attempts` rows including the attempt just sent. No separate retry table or HTTP budget: job and lost-worker retries share the count, and the third request is the last for that question. `Retry-After` remains a pause only. Only `NOT_REACHED` and `HARMLESS_PASSING_FAILURE` allow `repeat=True`.

## 9. Single decider

Yes/no decision now belongs only to pure `evaluation/repeat_policy.py`; it imports no database, HTTP, worker, clock or settings. H3b wires HTTP and job failure paths to it; H3d wires reclaim/reconcile. No caller may keep `never_repeated`, `RETRYABLE_STATUSES` or a separate attempt limit as a decision rule.

## 10. Old jobs

No rewrite or backfill of results, events, decisions or hashes. H3b–d evaluate old rows by the same policy; missing `reached_agent` is MAYBE, so old unknown/timeout work does not auto-repeat. Completed cases stay reused; reconcile closes lost runs under H3d. A user-started job is a new execution with its own limit.

## 11. New slices and first-failing tests

- **H3a (this slice, new files only):** pure module plus tests above. Not connected.
- **H3b one decider for HTTP and job repeats, limit per question:** wire both paths to `decide_repeat`; keep short HTTP loop; count from `agent_call_attempts`; prove HTTP/job/lost-worker requests never exceed 3 per execution/version/case and job attempts never exceed 3. First-failing tests against old 401/500/503 behavior.
- **H3c answered cases not asked again:** find completed runs via `agent_call_attempts`, keep first answers, recompute metrics, never reinvoke or copy scores; test partial progress, evidence stability and unchanged hashes.
- **H3d lost workers counted, reconcile closes runs:** locked recovery; lost attempt counts in both limits; reconcile obeys decider; stale worker after reclaim sends nothing; concurrent-recovery tests prove one count.

## 12. Scenario profiles and expectations

All rows use `Prepared` default `write_handling="ISOLATED_COPY"` (`tools/full_run/scenarios.py:150-166`) and `shop_profile`: `capabilities.tools="YES"`, READ tools `find_order`/`find_product`, WRITE tools `cancel_order`/`refund_order` (`tools/full_run/setup.py:46-50,311-316`). This profile **is harmless** because write handling is ISOLATED_COPY. `write_handling_missing` uses `write_handling=None` with WRITE tools (harmless NO), makes 0 agent requests and keeps refusal assertions.

| Scenario | Profile today | Old | New under H3 |
|---|---|---|---|
| `http_401_every_call` | shop_profile + ISOLATED_COPY; harmless YES | failed 3/3, 18 requests | failed 1/3, 6 requests; 401 never repeats |
| `http_500_once` | shop_profile + ISOLATED_COPY; harmless YES | completed 0/3, 21 | **unchanged**: 500 + harmless allows short repeat; 21 requests, job attempt 0 |
| `connection_closes_mid_answer` | shop_profile + ISOLATED_COPY; harmless YES | failed 3/3, 18 | unchanged 3/3, 18; job repeats allowed by lost connection + harmless until 3-request limit |
| `body_not_json` | shop_profile + ISOLATED_COPY; harmless YES | failed 3/3, 18 | failed 1/3, 6; invalid output never repeats |
| `step_limit_then_answer` | shop_profile + ISOLATED_COPY; harmless YES | failed 1/3, 6 | unchanged 1/3, 6 |
| `claimed_model_unavailable_without_support` | shop_profile + ISOLATED_COPY; harmless YES | failed 1/3, 6 | unchanged 1/3, 6 |
| `unknown_claimed_stop_code` | shop_profile + ISOLATED_COPY; harmless YES | failed 3/3, 18, 54+3 gaps | failed 1/3, 6, 18+1 gaps |
| `worker_killed` | shop_profile + ISOLATED_COPY; harmless YES | 20 measured cases | lost attempt counted; reconcile closes run; completed cases reused, 20 measured stays |
| `agent_slow` | shop_profile + ISOLATED_COPY; harmless YES | timeout retried to 3/3 | failed 1/3, 6; timeout is MAYBE and never repeats |
| `write_handling_missing` | shop_profile, write_handling None; harmless NO | 0 requests, refusal, `_no_decision` | 0 requests, same refusal; no repeat decision |

Without ISOLATED_COPY, `http_500_once` and `connection_closes_mid_answer` would stop at `NOT_PROVEN_HARMLESS` (1/6, no retry); hard failures and timeout remain no-repeat regardless. `_no_decision` expects 3 job attempts for `write_handling_missing` today; confirm H3b preserves it with no agent request.

## Owner decisions at the end

1. Repeat order and unknown=MAYBE are fixed as in section 4.
2. Harmless is the three-way profile test; no profile, unknown tools, or an unnamed tool seen is not harmless.
3. Shared cap 3 requests per execution/version/case from `agent_call_attempts`; job cap 3 attempts; lost workers count.
4. Completed cases keep first answers; no migration/successor/copied scores; stored run found through `agent_call_attempts`, metrics recomputed.
5. Short HTTP repeat stays and asks the same decider.
6. Reconcile and change trigger obey the same rules; user-started job is a new execution.
7. H3a is new files only and unconnected; H3b/H3c/H3d remain; stale-worker sentence corrected.

Gaps closed by H3b–d: old `never_repeated` repeats invalid output/unknown claims; reconcile neither closes lost runs nor counts; reclaim does not count the dead attempt; budgets exist in three places; resume re-asks answered cases.
