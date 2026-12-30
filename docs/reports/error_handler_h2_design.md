# Error handler, slice H2: a record of every attempt (design)

Date: 2026-12-29. Design only, no code changed. Paths are under `src/ai_eval_platform/`. **TESTED** means a scratch script outside the repository ran the current code with real worker processes, a real local HTTP server and PostgreSQL 17 in my own container, now removed. Everything else is INSPECTED ONLY.

## 1. What is lost today

| Situation | What remains | What is lost |
|---|---|---|
| HTTP call fails, the next succeeds (`evaluation/engines/http_invoker.py:596-601`, `:620-622`) | Run `completed`, `attempt_count` 0. TESTED: 21 requests for 20 questions | **Everything**: that it failed, code, status, time. The code exists only on a final error (`:507-515`) |
| Job repeated (`worker/evaluation_worker.py:452-476`) | The failed run with `AGENT_ERROR`, `attempt_count` 1 | Code and status. The job error is cleared (`release/service.py:912`). TESTED: 2 cases already answered were **asked again** |
| Worker dies | The run is closed as `WORKER_LOST` (`evaluation/run_lifecycle.py:245-272`) | Real end time and earlier HTTP attempts. No gap entry: completeness becomes `UNKNOWN` (`storage/completeness.py:109-111`) |

**The attempt of a dead worker is not counted.** `claim_jobs` only raises the lease token (`storage/repositories.py:3703-3710`). TESTED: after 4 dead workers a job with a limit of 3 still had `attempt_count` 0 and was asked a fifth time. A case that kills the worker is repeated without end.

**Two more findings, both TESTED:**
- **A job can get stuck.** The release service first writes `failed` (`release/service.py:1365`), then the worker counts the attempt. If the worker dies in between, or a lease renewal failed (`worker/evaluation_worker.py:367-375`), the job stays `failed` with 0 of 3 attempts, and no worker takes it again. I forced the renewal case with a very short interval; it should be rare with the default.
- **A repeat makes the agent look slow.** The time covers all HTTP attempts and pauses (`http_invoker.py:532-534`) and is stored as the agent's latency (`evaluation/plan_executor.py:1142`): 531 ms, where the next slowest answer took 94 ms.

## 2. Where attempts are kept

| | A: new table `agent_call_attempts` | B: events of the run | C: JSON in the job row |
|---|---|---|---|
| Shows every attempt | Yes, also of a dead worker | Yes | No: job level only; a dead worker writes nothing |
| Price | Table, repository, trigger | New locked event type, contract, checker; it counts towards the profile's `max_events` (`storage/event_limits.py:36-40`) | One column that grows and is rewritten |
| Hashes and decisions | None: nothing that decides reads it | No stored hash, but new runs get other events, sequence numbers and completeness input | None |
| Migration | `0027` | None | `0027` |

**One row is one HTTP request**: `tenant_id`, `execution_id`, `case_id`, `agent_version_id`, `run_id`, `attempt_number` (from 1 per execution, version and case; unique), `cause`, `started_at`, `ended_at`, `failure_code`, `http_status`, `reached_agent`, `detail_code`, `detail_field`.

- `cause`: `FIRST`, `HTTP`, `JOB`, `RECLAIM` or `PERSON` (`reconcile`, without a name).
- **The row is written before the request**, in the transaction that already opens the run, and closed in the one that ends the run. A normal call needs no extra transaction; an HTTP repeat needs one.
- A trigger allows one change only: open to closed. `close_lost_runs` closes open rows with `WORKER_LOST`; their `ended_at` is the time of discovery.
- No question, answer, token, address or error text.

## 3. Did the request reach the agent?

**Yes, the two timeouts can be told apart.** TESTED: a timeout while connecting arrives as `URLError` (`http_invoker.py:611`), one while waiting as a plain `TimeoutError` (`:630`). Today both get the same code and the text "the agent may already be working on it". `URLError` also covers sending, so the invoker needs a small connection class that notes "connected".

| `reached_agent` | When |
|---|---|
| `NO` | No connection: refused, DNS, TLS, timeout while connecting |
| `MAYBE` | Everything else, also every error status, because a gateway can send it |
| `YES` | A 2xx answer with a JSON object |

- **504:** the gateway stopped waiting. The agent may well still be working.
- **502:** the gateway got no valid answer. The agent may have worked, or crashed halfway.
- **Both are repeated today** (`http_invoker.py:91`), but a timeout is not. TESTED: after two 504 answers the agent worked on the same question three times at once. H3 must decide this.

## 4. Details for `INVALID_OUTPUT`

| `detail_code` | Meaning |
|---|---|
| `EMPTY_BODY`, `NOT_UTF8`, `NOT_JSON`, `NOT_AN_OBJECT` | The whole answer; no field |
| `WRONG_TYPE`, `EMPTY_VALUE`, `MISSING_FIELD`, `OUT_OF_RANGE` | A field |
| `UNKNOWN_VALUE` | `stop_reason` or `claimed_stop_code` is not in the list |
| `CONFLICTING_FIELDS` | Both of them were sent |
| `STEP_REFUSED` | A step broke the contract; the exact code is in the `EVENT_REFUSED` gap |

`detail_field` comes from a fixed list of our own names, such as `model_calls.input_tokens`. A name or value sent by the agent is never stored.

**Not covered today:** `content` with a wrong type, such as a number, is accepted as "no text" (`http_invoker.py:107-129`, TESTED).

## 5. Gap ledger

- New kind `AGENT_CALL_FAILED`. The two CHECK constraints (`storage/models.py:316`, `:342`) change in `0027`. `UNEXPLAINED_FAILURE` is free, but the contract gives it another meaning.
- **At most one entry per run**, with the code of its first failed call and `source_key` = hash of the run id. So 503, 503, 200 is one entry, and a job repeat with a new failure is a second one, because it is a second event.
- Entry: all H1 codes, and `WORKER_LOST`.
- No entry when the run already has `EVENT_REFUSED`. None for `STEP_LIMIT` and claimed codes: the agent was reachable and said what happened.

## 6. What is shown per version

- **First-attempt success:** cases whose attempt 1 gave a completed run. A wrong answer counts, because this is not quality.
- **Final success:** cases whose last attempt gave a completed run.
- **Repeats** by `cause` and by the code before them. Cases asked again although they had an answer are listed separately.

Shown in `tools/full_run/compare.py` beside performance, with the line "does not change the decision". It makes one attempt per question, so it shows no HTTP or job repeats; those appear for normal jobs through the same read function.

## 7. What stays identical for old runs

All rows, events, scores, hashes, decisions and completeness. Old runs have no attempt rows and show "not recorded", never "0 repeats". Repeat rules, `attempt_count` and latency do not change in H2.

## 8. Recommendation and slices

**Option A.** It is the only one that keeps a dead worker's attempt and touches nothing that decides.

1. **H2a:** migration `0027`, table and repository, without a caller.
2. **H2b:** write and close the rows for HTTP, job, reclaim and person; add `reached_agent`.
3. **H2c:** details for `INVALID_OUTPUT` and the ledger entry.
4. **H2d:** the numbers per version.

## 9. Questions for the owner

1. Option A with migration `0027`, and rows that may be closed once?
2. If the row for an HTTP repeat cannot be stored, should the repeat be dropped? I suggest yes; otherwise there is an attempt that nobody sees.
3. Should a dead worker's attempt count towards the limit of 3? I suggest yes, in H3, because it changes behaviour.
4. Should the stuck job be repaired in its own small slice before H2? I suggest yes.
5. A new ledger kind `AGENT_CALL_FAILED`, one entry per run?
6. Should `content` with a wrong type become `INVALID_OUTPUT`? It changes old agents, so I suggest a later, separate change.
7. Should the agent's latency leave out failed attempts and pauses? It changes a measured value, so I suggest a new version of it, after H2.
