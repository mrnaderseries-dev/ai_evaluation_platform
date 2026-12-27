# Phase 5D, part 2: WRITE tools and one complete local run

Date: 2026-12-27. Parts A to C of the brief. No Git command was run. `examples`, `monitoring/behavior`, `tools/conformance`, `evaluation/domain.py`, `evaluation/evaluators` and `docs/contracts` were not edited.

**Result:** the platform evaluates the shop agent from the API trigger to the release decision, with one command. An evaluation whose newest profile names a WRITE tool without write handling is refused before the agent is called.

**One requirement is not met. The release is still `ALLOWED` when the agent leaves out one event.** The platform sees the hole, marks the run `CONTRADICTORY` and records a gap, but no decision rule reads that mark. Contract section 4 forbids such an `ALLOWED`; section 16 lists the rule (5.0.0) as not built, phase 6. It was not fixed here, because every fix changes decisions under 2.0.0, 3.0.0 and 4.0.0. See section 3.

## 1. Part A: WRITE tools

The profile has a new optional field, `write_handling`: `STAND_IN` or `ISOLATED_COPY`.

| Point | Behaviour |
|---|---|
| Which tools count as WRITE | Every tool whose effect is not `READ`, also when no effect is declared |
| Refused when | The newest profile of the evaluated version **or of its baseline** names such a tool and has no `write_handling` |
| At the trigger | HTTP 409. No plan and no job is stored |
| In the worker | Checked again at the start of each attempt, before the first agent call. This catches a profile that arrived after the job was queued |
| Code and gap | `WRITE_HANDLING_MISSING`, with one `EVALUATION_REFUSED` gap at stage `trigger` or `execution` |
| Old profiles | They load unchanged. An unset field is left out of the stored content, so their hashes are the same |

**The platform cannot prove the claim.** It stores what the profile says. A profile that says `ISOLATED_COPY` while the agent writes to a real database is accepted. The only protection against that is the isolation of the agent itself (`shop_agent_real_model.md`, section 4).

### What stays open without a profile

The agent is called from one line of code (`plan_executor.py:895`). **Four paths lead to it, and all four still run without a profile:**

1. API trigger and worker.
2. The change trigger, which no runtime starts today.
3. A direct call of `ReleaseEvaluationService`.
4. A direct call of `EvaluationPlanExecutor`, as `tools/signal_measurement` does.

On each path the check covers two versions separately. If only the new version has a profile, the baseline still runs unchecked. The empty baseline of a first version never has a profile.

These are open even with a profile:

- A WRITE tool that is wrongly declared `READ`.
- A tool that the profile does not name. `TOOL_UNDECLARED` reports it, but only after the call.
- A profile stored while an attempt is running. It counts from the next attempt.

Two details:

- The gap always names the evaluated version, also when the baseline's profile is the cause. The message names the right one.
- The worker tries a refused job three times, as it does for every other refusal. The gap is recorded once.

## 2. Part B: the complete run

From the repository root, with Docker running:

```
python -m tools.full_run.run --agent-python PATH_TO_AGENT_PYTHON
```

It starts its own PostgreSQL container (`aep-5d-pg-` and a random suffix, on a free port), the real API, worker and shop agent as separate processes, and removes the container and the processes at the end. `--only complete` runs part B alone, `--output` sets the folder for logs and `report.json`, and `--parallel 2` is faster but needs about 1 GB more memory (an estimate). SQLite is not possible, because the API and the worker refuse it.

If the command itself is killed, its container and processes stay. Remove the container with `docker rm -f` and its name.

| Step | Result |
|---|---|
| Trigger | 202, job `pending` |
| Runs | 20 (10 cases, 2 versions), all `COMPLETED` and `COMPLETE` |
| Events | 180: 60 `OBSERVED` by the worker, 120 `CLAIMED` by the agent |
| Metric | `exact_match`, 20 of 20 |
| Shop database, checked by the example's own checker | 20 of 20 `ACCEPTED` |
| Gaps | 3 `FIELD_MISSING` for each run: model version, run settings and tool versions were not registered |
| Decision | `ALLOWED`, rule `all_requirements_satisfied` |
| Repeated on a new database | Same runs, events, scores, gaps and decision (same fingerprint `532b0445…`) |

One complete run took 66 s. All seven scenarios one after another took 735 s on a machine that other sessions kept fully busy.

### What this ALLOWED does not prove

- **The expected answers come from the script of the scripted model**, because `cases.json` has no answer text. So `exact_match` shows only that the text arrives unchanged.
- **The platform does not see the shop database.** The checker's verdict is shown beside the decision and has no influence on it.
- **Both versions behave the same.** The platform has one agent URL for both, and the shop agent ignores the version it is sent. Their code hashes are made up so that the planner sees a change. A real comparison needs an agent that acts on `agent_version`.
- **No statistical comparison exists on this path.** `/evaluations/{id}/comparisons` returns an empty list.

### Manual steps for a new user

The command does all of these except 1 to 3.

| # | Step | How |
|---|---|---|
| 1 | Install the platform with the `api` and `migrations` extras | `pip install` |
| 2 | Create a Python environment for the shop agent | `pip install -r examples/shop_agent/requirements-runtime.txt` |
| 3 | Start Docker with the image `postgres:17` | Docker |
| 4 | Apply the migrations | `ai-eval-platform-migrate` |
| 5 | Create a user | **No command.** Only a login through OIDC creates one; the tool writes the row in Python |
| 6 | Create a tenant with that user as owner | `ai-eval-platform-tenancy-admin create-tenant` |
| 7 | Set `EVAL_API_KEY`, `EVAL_API_KEY_TENANT`, `DATABASE_URL` and `AI_EVAL_AGENT_URL`, then start the agent, the API and the worker | Environment. Every request also needs the header `X-Tenant-ID` |
| 8 | Register two versions, the second with `parent_version_id` | `POST /api/v1/agents/versions` |
| 9 | Store a profile for **each** version | **No route and no command.** Python only |
| 10 | Store the dataset and its cases, declare `data_class` and the coverage, and finalize it | **No route and no command.** Python only |
| 11 | Trigger, and read the decision | `POST /api/v1/evaluations/trigger`, `GET /api/v1/executions/{id}` |

What a new user will not guess:

- `agent_type` must be `agentic_rag`, although the shop agent is not one. No other planning strategy exists.
- Step 10 needs `quality_status: validated`. The person who stores the dataset writes this; nothing checks it.
- With code hash, configuration or artifacts missing, the trigger of a first version answered 409 because the plan stayed `draft`.

## 3. Part C: broken on purpose

"Complete runs" are single cases that finished. The three `FIELD_MISSING` gaps of section 2 appear in every scenario that calls the agent and are left out here.

| Scenario | Job | Runs | Gaps | Decision |
|---|---|---|---|---|
| Agent stopped during the job | `failed` after 3 attempts | 3 complete, 3 `AGENT_ERROR` | none | none |
| Agent slower than the timeout for one case | `failed` after 3 attempts | 15 complete, 3 `TIMEOUT` | none | none |
| Worker killed during a request | `running`, API says `pending` | 13 complete, 1 open | none | none |
| The same, after a second worker took over | `completed` | 33 complete, 1 `WORKER_LOST` | none | `ALLOWED`, from 20 of 20 measured cases |
| Agent sends an event without its content | `failed` after 3 attempts | 15 complete, 3 `INVALID_OUTPUT` | 3 `EVENT_REFUSED` | none |
| **Agent leaves out one event** | `completed` | 18 complete, **2 `CONTRADICTORY`** | 2 `RUN_CONTRADICTORY` | **`ALLOWED`, which is wrong** |
| Write handling missing, at the trigger | none | none, 0 agent calls | 1 `EVALUATION_REFUSED` | none |
| Write handling missing, in the worker | `failed` after 3 attempts | none, 0 agent calls | 1 `EVALUATION_REFUSED` | none |

Where there is no decision, the API reports the job as `failed` or `pending`, never as `allowed`.

The command ends with exit code 1 as long as the missing event leads to `ALLOWED`. This is deliberate: the scenario turns green when the rule exists.

### Other findings, not fixed

1. **A stopped or slow agent leaves no gap.** Only the run and the job show it. The gap report does not list these failures.
2. **A failed run can be marked `COMPLETE`.** The runs with `TIMEOUT`, `AGENT_ERROR` and `INVALID_OUTPUT` are, although none of the agent's steps is stored. The mark covers only the worker's own events.
3. **A lost worker is not counted as an attempt.** The job still showed 0 attempts after the takeover, and the claim query has no limit for this. A job that always kills its worker would be taken again and again (the last sentence is INSPECTED ONLY).
4. **The evaluation run of the killed worker stays `running` for ever.** The decision does not use it.
5. **After a failed attempt, all cases of the unfinished version are asked again.** With a paid model this costs again.

## 4. Decisions for the owner

1. **The missing event.** Either wait for rules 5.0.0 in phase 6, or let the evaluation fail when a run is `INCOMPLETE` or `CONTRADICTORY`. The second is small, but it turns some `ALLOWED` of 2.0.0 to 4.0.0 into no decision. Until then, do not trust an `ALLOWED` without looking at the gap report.
2. **No profile.** Keep today's behaviour, or refuse agents without a profile once a command for storing profiles exists.
3. **Contract.** Section 7 (marked PROPOSED) and the lines "Stand-ins for `WRITE` tools" and "Isolation" in section 16 were left for you to change.

## 5. Verification

| Check | Result | Label |
|---|---|---|
| Part A, new tests on the old code | Storage 16 failed, 5 passed; release 13 failed, 3 passed. The passing ones check behaviour that must not change | TESTED AND PASSED (they fail as they should) |
| Part A, route test on the old code | Written after the code, then run against a copy of the old source: 2 failed. The refusal case got 202 instead of 409; the other failed because the field did not exist | TESTED AND PASSED (they fail as they should) |
| Affected folders: `storage`, `orchestration`, `worker`, `planning`, `tools`, `ci`, `api`, `evaluation`, `release` | 2,501 passed, 0 failed, 4 expected failures | TESTED AND PASSED |
| The 23 PostgreSQL tests skipped in those folders, on PostgreSQL 17 | 23 passed | TESTED AND PASSED |
| PostgreSQL tests of profiles, gaps, limits and resolutions | 30 passed | TESTED AND PASSED |
| Decisions, metric values and hashes of 2.0.0, 3.0.0 and 4.0.0 | Existing hash tests pass unchanged; a declared WRITE tool changes no metric and no decision in any of the three | TESTED AND PASSED |
| Hashes recorded for old profiles | Unchanged | TESTED AND PASSED |
| Complete run, twice | Same fingerprint | TESTED AND PASSED |
| Part C, six broken scenarios | Five as required | TESTED AND PASSED |
| Never `ALLOWED` because of missing data | Fails for a missing event | **TESTED AND FAILED** |
| Wheel import check | `RESULT: OK` | TESTED AND PASSED |
| No code comments added | Compared with a copy of the old tree | TESTED AND PASSED |
| The change trigger with a profile that lacks write handling | It uses the same executor | INSPECTED ONLY |
| Whether a `STAND_IN` or `ISOLATED_COPY` claim is true | The platform has no way to check it | BLOCKED |
| Real model, the agent in its container, Kafka, Linux, full test suite | | NOT TESTED |

The test folders were run in many small groups, because other sessions used the same computer. Some groups were cut off by a time or memory limit. Every file that was cut off was run again to its end.

No existing test was changed.

## 6. Files

- **New source:** `evaluation/write_handling.py`.
- **Changed source:** `schemas/agent_profile.py`, `storage/agent_profiles.py`, `evaluation/refusals.py`, `evaluation/plan_executor.py`, `orchestration/api_trigger.py`.
- **New tool:** `tools/full_run/` (`run.py`, `scenarios.py`, `setup.py`, `faults.py`).
- **New tests:** `tests/storage/test_profile_write_handling.py`, `tests/release/test_write_handling_refusal.py`, `tests/api/test_write_handling_route.py`, `tests/tools/test_full_run.py`.

All containers of this phase are removed. `aidledger-c1-db-1`, `aidledger-t4-pg` and port 8765 were not touched.
