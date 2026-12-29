# Error handler, slice H1b: the agent answered but could not finish (design)

Date: 2026-12-29. Design only, no code changed. Paths are under `src/ai_eval_platform/` unless they start with `tools/`, `docs/` or `examples/`.

## 1. What happens today

TESTED: a scratch script outside the repository ran the current code with a real local HTTP server, SQLite and the real worker. PostgreSQL: NOT TESTED.

| Case | Today | Times asked per job |
|---|---|---|
| `EMPTY_ANSWER`: `""`, spaces, `null` or no `content` | Run `completed`, reason `COMPLETED` (`evaluation/plan_executor.py:1143`). `""` fails `exact_match`; `null` makes it `unavailable` | 1 |
| `STEP_LIMIT` | Run `failed`, reason `STEP_LIMIT`, `events` kept (`plan_executor.py:931`, `:1558`) | **3** |
| `CONTEXT_LIMIT`, `INVALID_STEPS`, `MODEL_UNAVAILABLE`, `TOOL_UNAVAILABLE` sent as `stop_reason` | Run `failed`, reason `INVALID_OUTPUT` (`evaluation/engines/http_invoker.py:402`). **The agent's steps are lost** | **3** |
| The same four, not reported | Run `completed`. The answer is scored as if nothing had happened | 1 |

**This conflicts with your retry rule.** The worker repeats every failed job, up to 3 attempts (`worker/evaluation_worker.py:456`, `orchestration/api_trigger.py:235`). In the test, an agent sent `STEP_LIMIT` first and an answer second, and the job ended `completed`. Empty and wrong answers are not repeated.

## 2. Who can see it

| Code | Platform alone | Agent |
|---|---|---|
| `EMPTY_ANSWER` | **Yes**: the text is null or blank | Not needed |
| `STEP_LIMIT` | No. It can count steps, but not see why the agent stopped | Yes, exists |
| `CONTEXT_LIMIT` | No. `finish_reason` is free text (`schemas/events/execution_events.py:54`), and `length` can also mean the output limit | Yes |
| `INVALID_STEPS`: the model kept producing steps that the agent could not run | No | Yes |
| `MODEL_UNAVAILABLE`, `TOOL_UNAVAILABLE` | No. It can only check whether the events support the claim | Yes |

`INVALID_STEPS` is not the case where the platform refuses the `events` list. That stays `INVALID_OUTPUT` with an `EVENT_REFUSED` gap.

## 3. Where the code is kept

| | A: new `StopReason` values | B: separate field `claimed_stop_code` |
|---|---|---|
| Shape | `stop_reason: CONTEXT_LIMIT` | `stop_reason: AGENT_ERROR` plus `claimed_stop_code: CONTEXT_LIMIT` in `run_failed` |
| Price, beside invoker and executor | Two separate lists (`schemas/events/lifecycle_events.py:48`, `monitoring/behavior/models.py:32`). If the second is forgotten, the behaviour mapper stops with `INVALID_STOP_REASON` (tested) | One optional field in `RunFailedPayload` (`lifecycle_events.py:257`). The mapper sees `AGENT_ERROR` |
| Meaning | An unproven claim looks like a fact, because the worker writes this event as `OBSERVED` | The name says that it is a claim |
| Existing hashes and rows | Unchanged | Unchanged. An unused field is not stored (`storage/repositories.py:664`, tested) |
| Migration | None: `events.payload` is JSON and no SQL constraint names a stop reason | None, for the same reasons |
| Older platform reading a new event | Refuses it (tested) | Refuses it (tested) |

In both options, `_close_limited_run` (`plan_executor.py:1271`) must also keep the steps for the new codes. It is fixed to `STEP_LIMIT` today.

**Under B, only four codes are new in the data.** `STEP_LIMIT` stays a stop reason. `EMPTY_ANSWER` is worked out when a run is read and never stored, so stored runs do not change.

## 4. Evidence for the two "unavailable" codes

| Code | Supported when the events show | Not supported when |
|---|---|---|
| `MODEL_UNAVAILABLE` | `model_called`, then an `error` with `component: "model"` and an agreed `error_type`, and no later `model_output` | There is no such `error`, or a later `model_output` exists |
| `TOOL_UNAVAILABLE` | `tool_called`, then `tool_completed` with `success: false` and an agreed `error_code`, and no later success of that tool | The tool answered, for example "not found" or "wrong arguments" |

- Both fields are free text today (`execution_events.py:82`, `:140`, `:143`), so the contract must fix the values: `UNAVAILABLE`, `TIMEOUT`, `RATE_LIMITED`.
- **Support is not proof.** Every agent event is `CLAIMED`. Proof needs a model gateway or tools run by the platform, and neither is connected to a run.

## 5. Text for the contract and the checker

New section 4.3 in `docs/contracts/agent_event_contract_v1.md`:

> **4.3 The agent could not finish**
>
> 1. An agent that could not finish may send `claimed_stop_code` in its HTTP answer: `CONTEXT_LIMIT`, `INVALID_STEPS`, `MODEL_UNAVAILABLE` or `TOOL_UNAVAILABLE`. It then sends no `stop_reason`. Any other value, or both fields together, is `INVALID_OUTPUT`.
> 2. The run ends with `run_failed`, `stop_reason` `AGENT_ERROR` and the same `claimed_stop_code`. It has no answer, metric or release result. Its reported steps are kept as for `STEP_LIMIT`. If a step is refused, the code stays and one `EVENT_REFUSED` gap is recorded.
> 3. The code is `CLAIMED`, also inside an event written by the worker.
> 4. `MODEL_UNAVAILABLE` and `TOOL_UNAVAILABLE` are supported only by an `error` event with `component` `model`, or by a failed `tool_completed`. Its `error_type` or `error_code` is `UNAVAILABLE`, `TIMEOUT` or `RATE_LIMITED`, and no later success of the same model or tool follows. Without this support, responsibility is `UNKNOWN`.
> 5. `STEP_LIMIT` is still sent as `stop_reason`. `AGENT_REFUSED` is a result, not an error.
> 6. `EMPTY_ANSWER` is found by the platform: the run completed and its text is null or blank. An agent does not report it. It changes no score.
> 7. A question is never asked again because its answer was empty or wrong.

The checker (`tools/conformance`) reads stored events, not the HTTP answer. It must:

- accept `run_failed` with `AGENT_ERROR` and one of the four codes;
- refuse an unknown code, a code on `run_completed`, and a code with another stop reason (beside `checks.py:577-605`);
- say whether the events support the two "unavailable" codes, without failing the agent when they do not;
- give the same report as today for files without the field.

## 6. What changes for old agents and old runs

**With option B: none in practice.** Nothing stored is rewritten, and no score, hash or decision changes.

- An agent that already sends a field named `claimed_stop_code` would change: it is ignored today (tested). Nothing in `src`, `tools`, `tests`, `examples` or `docs` uses the name.
- Old empty runs would show the label `EMPTY_ANSWER` when read.
- Stopping the retry of `STEP_LIMIT` **would** change old agents, so it is question 2 and not part of this slice.

## 7. Recommendation

**Option B**, with four claimed codes, `STEP_LIMIT` as it is, and `EMPTY_ANSWER` worked out by the platform. Do not repeat a job that failed with one of the four codes: otherwise a claim buys the agent another chance. For this, the worker must recognise the code through the wrapped error (`release/service.py:557`, `:945`).

## 8. Questions for the owner

1. Option B with the name `claimed_stop_code`?
2. `STEP_LIMIT` is asked up to 3 times today. Stop that too, as a separate change? I recommend yes; it changes old agents.
3. Is it right that the four new codes are never repeated, even when the model or tool was really down? I recommend yes: a person can start the job again.
4. When the events support an "unavailable" claim, what is the responsibility? I recommend "outside the agent, claimed", never "proven".
5. One failed case stops the whole job today, so one `MODEL_UNAVAILABLE` leaves the release without a decision. Keep this for now? I recommend yes.
6. `""` fails `exact_match`, but `null` leaves it unmeasured. Should both count the same later? That would change scores, so it is not part of this slice.
