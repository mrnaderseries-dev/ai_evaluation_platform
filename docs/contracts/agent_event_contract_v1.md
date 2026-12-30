# Agent Event Contract v1

Status: draft 9, 2026-12-26. Items marked PROPOSED wait for the owner. Owner: Nader Nassreddine.

This document says what was agreed. The code in `src/` says what exists. Section 16 lists every agreed point that is not built yet, with its phase. Where the two differ and section 16 does not name it, that is a finding: report it, do not guess.

## 1. Purpose

Any agent can be evaluated without changing the platform core. The platform knows runs, steps, tools, answers, errors, time and producers. It knows nothing about one specific agent. Whatever it cannot understand or cannot see is recorded as a coverage gap. A gap never silently disappears and never silently passes.

Three layers:

| Layer | Content | Changes when |
|---|---|---|
| Core | Event envelope, core event types, run lifecycle | A new contract version |
| Profile | What one agent can do, its tools, its limits, its own event types | A new agent or a new agent version |
| Adapter | Translates the agent's native output into core events | A new agent or framework |

Acceptance rule: a second, different agent is added with a profile and an adapter only. If it needs a core change, that change is a finding about the core.

## 2. Envelope

Existing fields stay: `event_id`, `schema_version`, `system_id`, `system_version`, `run_id`, `event_type`, `timestamp`, `payload`, `sequence_number`, `parent_event_id`, `correlation_id`, `causation_id`, `step_id`.

New fields, from schema 1.1:

| Field | Required | Meaning |
|---|---|---|
| `producer_id` | yes | Who wrote the event, for example `worker` or `agent:<agent_id>` |
| `evidence_basis` | yes | `OBSERVED`: the producer saw it happen. `CLAIMED`: an agent says so about itself |
| `trace_id` | no | Links the event to the distributed trace |
| `session_id` | no | Groups runs of one conversation |
| `derived_from` | no | Ids of the events whose data this event used, at most 50. Absent means "not reported". An empty list means "used nothing" |

`parent_event_id` says who caused the step. `derived_from` says where its data came from. They are not the same, and neither is ever inferred from time.

Rules:

1. An invalid envelope is refused: missing run, producer or type, or a timestamp without a timezone.
2. `timestamp` is when the step happened, not when it was stored. If the adapter does not know the real time, it says so in `payload.time_basis = "UNKNOWN"`. It never invents a time.
3. A producer validates its events against this contract. The evaluation worker is not exempt.

## 3. Order and identity

1. Same `event_id`: a redelivery. Stored once. This holds only when the content is identical. The same `event_id` with different content is refused as `EVENT_ID_CONFLICT`.
2. `event_id` is the only identity. A sequence number is never a reason to drop an event.
3. Two producers may use the same number in one run. Both events are kept.
4. The same producer, the same number and a different `event_id` is a contradiction. Both events are kept, the run is marked `CONTRADICTORY`, and a coverage gap is recorded.
5. A number allocated by the platform is allocated atomically, so the platform never creates a contradiction itself.
6. Order inside one producer is by `sequence_number`. Across producers it is by `parent_event_id`. Time is used only when neither gives an answer, and the result is marked as uncertain.
7. An external agent numbers its steps 1, 2, 3 without a hole.
8. Arrival order carries no meaning. Shuffling delivery must not change any analysis result.

## 4. Run lifecycle

| Event | Written by | When |
|---|---|---|
| `run_started` | worker | Before the agent is called |
| `run_completed` | worker | After the agent returned a usable result |
| `run_failed` | worker, or the worker that takes over a lapsed lease | On any other ending |

`stop_reason`, a closed list: `COMPLETED`, `STEP_LIMIT`, `TIMEOUT`, `AGENT_ERROR`, `AGENT_REFUSED`, `INVALID_OUTPUT`, `CANCELLED`, `WORKER_LOST`.

`AGENT_REFUSED` is a result, not a technical failure. The run ends with `run_completed` and the evaluators decide whether refusing was right.

A final event carries `last_sequence` per producer when it is known. Completeness is then:

| Value | Meaning |
|---|---|
| `COMPLETE` | Every number up to `last_sequence` is present |
| `INCOMPLETE` | A number is missing |
| `CONTRADICTORY` | An impossible order, for example a tool completed without being called, one producer using one number for two different events, or two different `run_started` events |
| `UNKNOWN` | The agent did not report `last_sequence` |

If several apply, the order is `CONTRADICTORY`, `INCOMPLETE`, `UNKNOWN`, `COMPLETE`. An incomplete or contradictory run is kept and marked. It is not deleted.

What completeness allows:

| Value | Analysis | Release decision |
|---|---|---|
| `COMPLETE` | Normal | Any |
| `UNKNOWN` | Runs, and every result carries the limitation | At most `REVIEW` |
| `INCOMPLETE`, `CONTRADICTORY` | Runs for diagnosis only | The case does not count as passed, so the release cannot be `ALLOWED` |

A fault that was seen in an incomplete run still counts against the version. An adapter that receives the whole run at once numbers the steps itself and reports `last_sequence`. That proves nothing was lost between the adapter and the platform. It does not prove that the agent reported everything.

A run that ends with `STEP_LIMIT` fails, but its reported steps are kept as evidence, because that is where a loop is most likely. If one of those steps is refused, the stop reason stays `STEP_LIMIT` and one `EVENT_REFUSED` gap is recorded. Such a run never produces an answer, a metric or a release result.

### 4.1 What went in

`run_started` records everything the agent received, because a change in behaviour cannot be explained without it:

- the input: text or a structured document, and earlier messages if any
- requested model name and version, and provider
- prompt version or hash
- settings that affect the answer, such as temperature and step limit
- tool versions
- the memory snapshot the run started from, if the agent has memory

The input is stored in full only when the dataset is declared synthetic or public. Otherwise only its SHA-256 and a reference are stored, and this is the default when nothing is declared. This rule covers every table, not only the event. A value the adapter cannot know is recorded as `UNKNOWN`, which is a coverage gap.

### 4.2 Step events over HTTP

An external agent returns its own steps in the optional `events` list of its answer. The full interface is in `docs/reports/phase_5a_step_events.md`, section 1.

1. The request names the run: `run_id`, `started_event_id`, `producer_id`, `schema_version`, and the header `traceparent` when tracing is on.
2. The agent sends `event_id`, `event_type`, `timestamp`, `sequence_number`, `parent_event_id`, `derived_from` and `payload`. The platform sets every other field and refuses another value for it.
3. Everything in the list is `CLAIMED`. The platform checks its form, not its truth.
4. One bad event refuses the whole list, and the gap ledger names the first cause.
5. A tool call and its result have the same parent: the model output that asked for the call. Every call has a new `call_id`.
6. A time outside the window of the request is stored as sent and recorded as a gap.
7. A reader that feeds a metric, a signal or a decision reads every event of the run. A silent limit is a defect.
8. An answer the platform cannot read or store is `INVALID_OUTPUT`: more than 200 nested levels, a whole number with more than 4300 digits, or a NUL or an unpaired surrogate in a text that cannot be stored. Escaped, both can still be stored in the events of a run without a tenant, but never in `content`.

### 4.3 The agent could not finish

1. An agent that could not finish may send `claimed_stop_code` in its HTTP answer: `CONTEXT_LIMIT`, `INVALID_STEPS`, `MODEL_UNAVAILABLE` or `TOOL_UNAVAILABLE`. It then sends no `stop_reason`. Any other value, or both fields together, is `INVALID_OUTPUT`. An unknown value also leaves one `EVENT_REFUSED` gap. The gap holds the value as its code only if it matches the pattern for codes; otherwise it holds the fixed code `UNKNOWN_CLAIMED_STOP_CODE` without the value.
2. The run ends with `run_failed`, `stop_reason` `AGENT_ERROR` and the same `claimed_stop_code`. It has no answer, metric or release result. Its reported steps are kept as for `STEP_LIMIT`. If a step is refused, the code stays and one `EVENT_REFUSED` gap is recorded.
3. The code is `CLAIMED`, also inside an event written by the worker.
4. `MODEL_UNAVAILABLE` and `TOOL_UNAVAILABLE` are supported only by an `error` event with `component` `model`, or by a failed `tool_completed`. Its `error_type` or `error_code` is `UNAVAILABLE`, `TIMEOUT` or `RATE_LIMITED`, and no later success of the same model or tool follows. Without this support, responsibility is `UNKNOWN`.
5. `STEP_LIMIT` is still sent as `stop_reason`. `AGENT_REFUSED` is a result, not an error.
6. `EMPTY_ANSWER` is found by the platform: the run completed and its text is null or blank. An agent does not report it. It changes no score.
7. A question is never asked again because its answer was empty or wrong.

## 5. Event types

Core types are the existing enum, the three lifecycle types above, and four new ones:

| Type | Carries |
|---|---|
| `plan_created` | Plan id and its ordered steps. Only when the agent writes a plan |
| `plan_changed` | `plan_id`, `added_steps`, `removed_step_ids`, `reordered_step_ids`, `reason` |
| `memory_read` | `memory_key`, `source`, `age_seconds`, `found`. If nothing was found, source and age may be empty |
| `memory_written` | `memory_key`, `source`, `replaced` |

A value that is not known is null and named in `unknown_fields`. Memory content itself is never sent.

An order of steps inferred by the platform is called a path, never a plan.

Fields that must be real, not optional decoration:

- `tool_completed`: `success`, `error_code`, `latency_ms`
- `context_assembled`: `resource_count`, `token_count`
- `model_output`: one per model call, with model name, model version, provider and tokens. The model is the one that actually answered, not only the one requested. If it is missing, a comparison between models is refused

Agent-specific types use a namespace: `<agent>.<name>`. An unknown type is stored as `UNREGISTERED`. It does not stop the run, does not feed a detector and does not affect a release decision.

Promotion is `UNREGISTERED` -> `CANDIDATE` -> `REGISTERED`. It needs a stable payload shape, appearance in several runs, and a measured ability to separate good runs from bad runs on data not used to propose it. The owner approves every promotion. The platform proposes and never promotes by itself.

A judgement such as "hallucination" or "doubt" is not an event. The event is what happened, for example "the answer cites a source that is not in the context". The judgement is a signal.

## 6. Visibility levels

An external agent may show little. The adapter declares what it can see. The first external agent must reach at least `V2` and must report which model answered:

| Level | Visible |
|---|---|
| `V0` | The final answer only |
| `V1` | The answer and a list of tool calls |
| `V2` | Ordered steps with inputs, results and errors |
| `V3` | `V2` plus real times, parents, and plan or memory operations |

Every detector declares the level it needs. Each detector returns exactly one result per run:

| Result | Meaning |
|---|---|
| `SIGNAL` | The pattern was found |
| `NO_FINDING` | It was checked and not found |
| `NO_DATA` | The agent should have sent this, but nothing arrived |
| `NOT_OBSERVABLE` | The adapter cannot see this |
| `NOT_APPLICABLE` | The agent does not have this capability |
| `FAILED` | The detector itself failed |

`NOT_OBSERVABLE`, `NO_DATA` and `FAILED` are never reported as "no problem".

## 7. Agent profile

Versioned, one per agent version:

- capabilities: `tools`, `retrieval`, `planning`, `memory`, `multi_turn`, `multi_agent`, each `YES`, `NO` or `UNKNOWN`
- visibility level
- tools: name, purpose group, effect `READ` or `WRITE`, trust level of the source, and how old its data may be
- required tools, and the condition under which each is required
- limits: maximum steps, maximum time, maximum events, maximum payload size
- adapter version
- registered namespaced event types
- run settings that must stay fixed in a comparison: model, prompt version, temperature, tool versions

A tool without a declared effect is treated as `WRITE`. During an evaluation every `WRITE` tool is replaced by a stand-in that records the call and returns a declared result. If there is no stand-in, the evaluation is refused. PROPOSED: an agent that works on its own fresh copy of synthetic data for every run may keep its real `WRITE` tools, because nothing outside that copy can change. The profile says which of the two is used.

## 8. Coverage gaps and refusals

One append-only ledger. It is the input for extending the platform.

| Kind | Example |
|---|---|
| `EVENT_REFUSED` | Invalid envelope or payload |
| `EVENT_UNREGISTERED` | Unknown type stored without effect |
| `FIELD_MISSING` | `tool_completed` without `success` |
| `NOT_OBSERVABLE` | A detector could not run at this visibility level |
| `RUN_INCOMPLETE` | A missing sequence number |
| `EVALUATION_REFUSED` | The platform refused to start |
| `RUN_CONTRADICTORY` | One producer used one number for two different events |
| `UNEXPLAINED_FAILURE` | A failed case whose events do not show where it failed |
| `TOOL_UNDECLARED` | The run used a tool that the profile does not name |
| `TOTALS_MISMATCH` | The agent's own list or total differs from its events |
| `AGENT_CALL_FAILED` | A request to the agent failed. One entry per run at most, with the code of its first failed request, also when a later request succeeded. None only when that first failed request is itself the refused step or the refused `claimed_stop_code`; an `EVENT_REFUSED` that came another way does not hide it |

Each entry holds: kind, a stable code, stage, agent version, profile version, adapter version, first and last time seen, count, and resolution. No raw payload, no prompt, no personal data.

A frequent refusal is a reason to look, not a reason to loosen a rule. The agent may be the one that is wrong.

### 8.1 Learning from refusals

Three refusals are kept apart, because each teaches something different:

| Who refused | Stored as | What it can teach |
|---|---|---|
| The agent refused to answer | `AGENT_REFUSED` on the run | Whether refusing was right for that case |
| The platform refused an event or an evaluation | The ledger above | What the contract, profile or adapter is missing |
| The platform refused a release | The release decision with its reasons | Which changes break quality |

1. After each experiment the platform lists the most frequent codes, with one example run for each.
2. The owner closes each entry with one resolution: `FIX_AGENT`, `FIX_ADAPTER`, `EXTEND_CONTRACT`, `CORRECT_REFUSAL` or `NOT_NOW`, and a short reason.
3. After a fix, the same case is run again. An entry counts as solved only when the code no longer appears.
4. A code that returns after it was solved is opened again and marked as a regression.
5. States are `OPEN`, `CLOSED` and `REGRESSED`. The history is append-only.

Main coverage number: of all failed cases, the share whose events show where the run went wrong.

## 9. Measures derived from events

Computed by the platform, never taken from the agent's own totals:

tool calls, distinct tools, repeated identical calls, tool errors, model calls, iterations, tokens, context resources, duration, stop reason.

If the agent also reports a total and it differs from the events, that difference is recorded as a gap.

## 10. First behaviour signals

Fixed rules, no language model:

| Signal | Rule in words | Needs |
|---|---|---|
| `loop` | Same tool, same arguments, and no new result | `V2` |
| `continued_after_bad_result` | A tool failed or returned nothing, and the agent answered without retrying, using another tool, or saying so | `V2` |
| `premature_answer` | Answered before a tool that the profile requires | `V1` |
| `used_weak_source` | The answer relied on a source below the declared trust level, or older than allowed, without saying so | `V2` |
| `redundant_tools` | Two tools of one purpose group were called for the same parent step after the first had succeeded | `V3` |
| `hesitation` | Checked again, asked for counter-evidence, changed the answer, or abstained | `V2` |

`hesitation` is what can be observed. It is not a claim about what the model felt. It is not a fault either: it is compared with whether the evidence was complete.

**Rules 1.5.0, approved on 2026-12-26.** Two rules change:

- `continued_after_bad_result` signals only on what the events show: a write after a failed read that was not recovered, or a denial. When a failure has no reported acknowledgement the result is `NO_DATA`, not `SIGNAL`. The first version accused honest agents together with dishonest ones.
- `redundant_tools` also signals when one `READ` tool returns the same informative result for different arguments, with no successful write in between.

A false success claim is found by comparing the answer with the tool results. That needs a validated check of the text and belongs to phase 7.

Two faults have no rule: a write that the user did not ask for, and a write for another person's data. Today only the expected final state of a case finds them. The planned way is a recorded `confirmation` before a write, not a model that guesses the intent. PROPOSED.

Memory and plan signals wait until an agent that has them is connected.

Hallucination and overconfidence need a judge. The current judge is not validated, so they are advisory only and never affect a release.

Every signal records: rule id, rule version, thresholds, source event ids and visibility level. Baseline and candidate are always measured with the same rule versions.

### 10.1 How detectors run

1. Detectors run in the background after the run ends. The agent never waits for them. A release decision does.
2. Detectors do not depend on each other and may run in parallel. Statistics and relationship analysis wait for all of them. Root cause analysis waits for both.
3. The existing detectors (latency, route change, tool usage drift, confidence drop) are enabled only when a real source and a baseline exist. Until then they return `NO_DATA`, `NOT_APPLICABLE` or `NOT_OBSERVABLE`, and never stay silent.
4. Thresholds come from the baseline of the same agent. Signals of different agents are never compared.

### 10.2 When a signal rule can be trusted

1. It can be recomputed from the stored events with the same result.
2. It finds a fault planted on purpose, and it stays quiet on a healthy version. Both error rates are recorded with the rule version.
3. A rule without these measurements is advisory.
4. When many signals are tested in one comparison, the result is corrected for the number of tests.
5. A rule is measured on labelled runs, good and bad. Found, missed and false alarms are counted separately, and `NO_DATA` is never counted as correct silence.
6. The label describes the behaviour. The final state of the data is recorded separately, because bad behaviour can end well.
7. A held-out set is labelled and reviewed by the owner before the rule is changed. It is run once on the finished rule. After a rule is changed because of its result, a new held-out set is needed.
8. Counts on scripted runs show where a rule is wrong. They are not error rates of real agents.

### 10.3 What a signal may do to a release

1. A rule whose error rates are not measured changes nothing. It is shown as advisory.
2. A measured rule may move `ALLOWED` to `REVIEW` when the candidate shows the signal more than the baseline beyond normal variation. In v1 a behaviour signal never blocks by itself.
3. `hesitation` never changes a decision by itself.
4. This is a new version of the decision rules, 5.0.0, off by default. Decisions under 2.0.0, 3.0.0 and 4.0.0 and their hashes stay exactly as they are.

### 10.4 Volume

A run has a maximum number of events and a maximum payload size, both in the profile. Beyond them the adapter sends a summary, the run is marked `INCOMPLETE`, and a gap is recorded. Nothing is cut silently.

## 11. Comparing two versions

1. Run the same version twice on the same cases to measure normal variation.
2. Run baseline and candidate on the same cases, several repeats per case.
3. Report a change only when it exceeds normal variation.
4. Report the first step where the two paths differ.
5. Change one thing at a time. If the model and the prompt both changed, the cause is reported as not separable.
6. If the provider reports a different model than the one recorded for the baseline, the comparison says so. A model that the provider changed is not blamed on the agent.
7. Before an experiment starts, its cost is computed as versions x cases x repeats x calls per case. It does not start above the budget the owner set, and it stops when the budget is used. A stopped experiment is `INCONCLUSIVE`.

### 11.1 Relationship and cause

1. A relationship uses three sources: the trace (who called whom), statistics over many runs (what goes with failure more than chance), and the difference between the two versions.
2. Coming before something is never enough.
3. A hypothesis becomes a cause only by experiment: revert that one change and the problem disappears, then add it to the healthy version and the problem appears. Both are repeated.
4. The conclusion is "a cause under these conditions", never "the only cause".
5. The analysis is accepted when it finds a planted cause, does not accuse a planted decoy, and finds nothing when the same version is compared with itself. Shuffled delivery gives the same result.

### 11.2 Statistical validity

1. The case is the unit, not the run. Repeats of one case are combined into one value per case before any test. Ten cases with three repeats are ten observations, not thirty.
2. Both versions run the same cases, so every comparison is paired. An unpaired test on shared cases is refused.
3. The number of cases, the repeats, the signals to be tested and the decision rule are written down before the experiment. A pilot measures variation and cost only. Its cases do not enter the decision, and it cannot allow or block a release.
4. Looking at the result and adding cases until it is clear is not allowed. If early stopping is wanted later, it needs a sequential method chosen in advance.
5. Every result states the smallest change it could have detected. "No difference found" without that number is `INCONCLUSIVE`.
6. Missing runs are not random: a looping or crashing agent loses more events. The rate of incomplete runs is compared between the versions, and an unequal rate is itself a finding. Incomplete runs are never dropped silently.
7. A detector is trusted by its measured error rates with intervals. Zero false alarms in one healthy run proves almost nothing: 59 healthy runs with none are needed to say "below 5%" with 95% confidence.

### 11.3 Several changes at once

1. If a candidate contains several separable changes, revert half of them, then split the half that matters, until no smaller set reproduces the failure.
2. Each decision in this search uses repeated runs, because one run may fail or pass by chance.
3. If two changes fail only together, both are reported as a joint cause.

### 11.4 Properties every implementation must satisfy

These are tested with many generated inputs, not only hand-written examples:

| Property | Meaning |
|---|---|
| Order does not matter | Any delivery order gives the same completeness, signals and analysis |
| Repetition does not matter | Delivering anything twice changes nothing |
| Grouping does not matter | Batches of any size give the same result |
| Information only grows | A new event never makes the platform forget one it had |
| Concurrency is admitted | Two steps without a parent link between them are reported as unordered, not guessed |

## 12. When analysis starts

Three gates, in this order. None of them replaces another.

1. Are the events complete? Section 4.
2. Did every detector finish? The expected detectors are written down when the run starts. Each one reports that it finished and how many signals it produced, including zero. Reports are kept by detector name, so a redelivered report counts once. Analysis starts when every expected name is present and every declared signal count is stored.
3. Is the result still current? Every stored result carries a fingerprint of its inputs, rule versions and analyzer version. The same fingerprint reuses the result. PROPOSED: the fingerprint is compared again under the run lock before a result is stored, so an old computation that finishes late cannot replace a newer one.

There is no countdown. A duplicate would lower it twice, and a crashed detector would leave it above zero forever.

If the deadline passes with something missing, the result is `INCONCLUSIVE` and names what is missing.

### 12.1 Late signals

1. A late signal is always stored.
2. Only the results that depend on it are computed again, as a new revision. The earlier revision stays.
3. If a release decision was already made on the earlier revision, a new decision record supersedes it. The old record is never edited.
4. A late signal can only make a decision stricter by itself: `ALLOWED` becomes `REVIEW`. `BLOCKED` and `REVIEW` stay as they are, and `INCONCLUSIVE` needs a normal new evaluation. The owner is notified in every case.
5. If the version is already deployed, the platform alerts. It does not roll back by itself.

### 12.2 Why a signal was late

One timing record per expected detector per run, kept as data and not only as log lines:

| Stage | From | To |
|---|---|---|
| Transport | event happened | event received |
| Ingestion | event received | event stored |
| Run wait | last event stored | run ended |
| Queue wait | run ended | detector started |
| Compute | detector started | detector finished |
| Store | detector finished | signal stored |

The record also holds the attempt number, retry count, lease takeover, detector and rule version, number of events read, and whether the deadline was missed.

1. Stages inside the platform use the database clock. The transport stage uses the agent's clock and is marked approximate. A negative value is recorded as clock skew, not corrected.
2. The longest stage says where the time went, not why. A cause code is set only when a recorded fact supports it: `RETRY`, `LEASE_TAKEOVER`, `CONSUMER_LAG`, `QUEUE_BACKLOG`, `SLOW_COMPUTE`, `LATE_EVENT`. Otherwise it is `UNKNOWN`.
3. Reports use the median and the 95th percentile per stage and detector, never the average alone.
4. The deadline is chosen from measured timings and is versioned.
5. An optimization is accepted when the same workload is measured before and after and the signals are identical.

### 12.3 Data for training later

Training never reads the live tables. An export is a frozen snapshot with a version, a content hash, the contract and rule versions, and the list of runs. Labels come only from people or from deterministic checks, never from an unvalidated judge. Splits keep all runs of one case together.

## 13. Privacy and safety

- External agents run isolated from the platform's files, secrets and database.
- Synthetic or public data only.
- Secrets and personal data are removed by the adapter, before anything is sent.

## 14. Not in v1

Automatic promotion, trained detectors, robotics streams, live streaming, multi-agent scheduling. `session_id` and parents exist so that these can be added later.

## 15. Owner decisions recorded

1. The platform proposes new rules and event types. The owner approves them.
2. "Cause" is used only after the change was reverted and the problem disappeared. Before that it is a hypothesis.
3. New events no longer create a base signal. An event says what happened, a signal says what is unusual. Existing rows stay.
4. Machine learning comes later. It may propose and never decides.
5. A late signal returns an `ALLOWED` decision to `REVIEW`.

Approved on 2026-12-25:

- The agent input is stored in full for synthetic or public data, and as a hash otherwise.
- A pilot uses 10 cases. A decision uses 30 separate cases fixed in advance.
- A measured behaviour signal may move `ALLOWED` to `REVIEW` and never blocks by itself.
- An `UNKNOWN` run supports at most `REVIEW`, in decision rules 5.0.0 only.
- Relationship analysis is the first step inside root cause analysis. It only ranks suspects and never states a cause. If it cannot find a planted cause in phase 7, it is removed and the search uses halving (11.3).

Approved on 2026-12-26:

- The first external agent is a small synthetic shop built with smolagents. Its answers are checked by comparing the final database state, not the text.
- The second, different agent (phase 9) is a RAG agent over synthetic policy documents with a known source for each answer.
- A step refused in a `STEP_LIMIT` run keeps the stop reason `STEP_LIMIT` (section 4).
- Rules 1.5.0 (section 10).
- Behaviour is labelled apart from its outcome (section 10.2).

Settled by the code since draft 8: numbers start at 1, two different starts are `CONTRADICTORY`, and the gap kinds `TOOL_UNDECLARED` and `TOTALS_MISMATCH` exist.

PROPOSED, waiting for the owner:

- A run with events but without a `run_started` is marked `INCOMPLETE`. The platform does not check this today.
- Each signal declares the exact facts it needs (order, parents, results, times). V0 to V3 stay as a summary only.
- Stored agent inputs have a retention period, and deleting them keeps their hash. The length is the owner's choice.
- The late-computation rule in section 12.
- The `confirmation` event in section 10.
- An agent on its own fresh copy of synthetic data may keep its real `WRITE` tools (section 7).

## 16. Agreed but not built

State on 2026-12-26. A line is removed only when its code is committed and reviewed.

| Point | State today | Phase |
|---|---|---|
| Input stored as a hash unless synthetic or public (4.1) | True for the event. `runs.input_text` still holds the full text for every data class | 5C |
| Retention period for inputs | Nothing exists | 5C |
| `TOOL_UNDECLARED` | The kind exists, nothing writes it | 5C |
| List of frequent refusals with an example run (8.1) | The query exists, there is no command or page | 5C |
| Checker and platform give the same completeness | In progress | 5 |
| Stand-ins for `WRITE` tools, and refusal without one (7) | Built in `tools/standins`, not connected to a run | 5D |
| Isolation of the external agent (13) | A separate process, but the same user, so it can read the platform's files | 5D |
| A real model in the external agent | Scripted model only | 5D |
| `NOT_OBSERVABLE` in the ledger | Waits for a runtime caller of the signals | 6 |
| One profile, two schemas | The stored profile and the profile that the rules read have different fields (trust level, required tools, poll tools). A mapping is needed | 6 |
| A required tool that depends on the case | One profile per version cannot express it | 6 |
| Gates, late signals, timing record, fingerprints, rules 5.0.0 (10.3, 12) | Not built | 6 |
| `UNEXPLAINED_FAILURE` and the main coverage number (8.1) | Not built | 7 |
| Repeats per case, budget, power statement (11) | Not built | 7 |
| Revert experiments (11.1, 11.3) | Not built | 8 |
| Frozen export (12.3) | Not built | 10 |

Real data is not allowed while any 5C or 5D line is open.
