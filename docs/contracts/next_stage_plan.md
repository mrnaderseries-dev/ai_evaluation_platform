# Next stage plan

Companion to `agent_event_contract_v1.md`. State on 2026-12-29. Owner: Nader Nassreddine. A layer is finished only when a real run passes through it and reaches the next layer.

## Goal

An open source platform that can evaluate almost any agent that answers a question over HTTP. The agent does not change: its owner writes a small adapter and a profile. The more the adapter shows (`V0` to `V3`), the more is checked. What cannot be seen is reported as unknown, never as passed. Long conversations, voice and screen control are later work.

No system is free of errors. The promise that is tested is: **a failure is visible, and it never becomes `ALLOWED`.**

## Rules of work

1. One layer at a time, discussed before it is built. The question it answers, its input and output, today's defects, the options and their price, and the test that proves it.
2. One agent owns each file. Only Claude Code writes migrations.
3. Sonnet writes slices whose steps and tests are fully specified. Opus writes migrations, transactions, leases, concurrency, statistics, policy and root cause analysis.
4. Every slice is reviewed on disk before the owner commits. Agents run no Git commands.
5. Synthetic or public data only.
6. Each agent works in its own Git worktree and folder. The owner creates and merges them.
7. One full test suite at a time on this laptop. Other agents run only their own tests.
8. Cursor is optional and only reviews. It writes no code in this stage.
9. No commit from a folder while an agent is writing in it. Files are added by name, never by folder.
10. CI on GitHub runs the full suite. Agents run only the affected folders.
11. A rule is never changed by a session that has read the held-out set.

## Phases

| # | Phase | State | Done when |
|---|---|---|---|
| 1 | Trace from API to worker | Done | - |
| 2 | Silent event loss in ingestion | Done | - |
| 3A | Lifecycle, producers, real step times | Done, 2f9f146 | - |
| 3B | Inputs, answering model, agent refusal | Done, d73acc2, except input privacy and retention, moved to 5C | - |
| 3C | Profile, unknown types, gap ledger, limits, resolutions, plan and memory events, `derived_from` | Done, dcc4df5, except the refusal list command, moved to 5C | - |
| 4 | Six behaviour signals and the mapper from stored events | Done, e68113b, rules 1.4.0 | - |
| 5A | Step events over HTTP | Done, eb2bf85. Runs above 1,000 events are read in full, a82a78a | - |
| 5B | Steps of a run that hits its step limit | Done and reviewed, 2026-12-26 | - |
| 5C | Input privacy in `runs`, retention period, `TOOL_UNDECLARED`, command for frequent refusals | Done | - |
| 5D | Real model in the shop agent, isolation, write handling, one complete local run | Built and reviewed | The comparison of v3 and v1 with a real model has run through the platform |
| 5E | Conformance checker aligned with the platform | Done | - |
| 5F | Two evaluators in a plan, requested metrics, import commands, shop agent v3, comparison command | In progress, Claude Code | Reviewed, pushed, and CI is green |
| 6A | Safety: rules 5.0.0 (off by default) in which missing or contradictory events never give `ALLOWED`; checks chosen from the profile instead of the agent type; the shop agent registered as what it is; a do-nothing agent in CI; the decision names evidence that only the agent claims | Next, Claude Code | A planted missing event no longer gives `ALLOWED`, an empty answer passes no case, and an agent that is not `agentic_rag` gets a decision |
| 6B | Signals: runtime, one profile mapping, three gates, late signals, fingerprints, required tools per case, a first detector of false success claims (advisory until phase 7), the time of every stage, trace to the outbox relay, stored baseline and repaired robust z-score | Not started, Claude Code | A late signal returns `ALLOWED` to `REVIEW`, its delay has a stage, and the slowest stage of a complete run is known from measurements |
| 7 | Error rates per signal, repeats and `pass^k`, paired statistics, the e-value stopping rule, fixed in advance, budget, one failing case does not stop the others, the same case in other words, partial tool results, relationship with Ochiai as the first step of the cause search, Isolation Forest as an offline experiment, check of false claims in the answer | Started early: 30 labelled runs, 24 held-out runs, measurement tool, rules 1.5.0 | Planted cause found, decoy not accused, same version against itself is quiet, at least 59 healthy runs without a false alarm |
| - | Stop point | Owner | If 7 fails, 8 does not start |
| 8 | Root cause by experiment on versions: repeat both versions unchanged, revert one change in the new version, add the same change to the old one | Not started | In a version with three changes, the one real cause is proven in both directions and the two harmless ones are not accused; "unknown" is a valid result |
| 9 | Other agents: RAG over synthetic policy documents, and one agent that shows only its answer (`V0`). A tool proxy, so that tool calls are observed instead of claimed | Not started. The RAG agent may be prepared beside 6B | Profile and adapter only, no core change |
| 10 | Adapter template, quick start, licence, contribution and security files, check of the Git history for secrets, frozen export and full demo | Not started | The demo runs from a clean machine, and a new agent is connected by following the guide only |

Phase 5 closes when 5A to 5F are done and the contract's section 16 has no line for phase 5.

## Known defects and where they are fixed

| Defect | Phase |
|---|---|
| Two different events with one number: the second is lost | Fixed, 2 and 3A |
| A failed agent call leaves no run | Fixed, 3A |
| All events of a run share one time | Fixed, 3A |
| Worker events miss required fields, such as tool success | Fixed, 3A |
| Model and tokens are never recorded on the real path | Fixed, 3B |
| A run above 1,000 events lost its last event, so a refusal became `ALLOWED` | Fixed, a82a78a |
| First refresh of the gauges never ran on a machine that started less than one interval ago | Fixed, 0c1e923 |
| `continued_after_bad_result` accused 3 of 16 correct runs | 1.5.0 |
| Three lists cut silently: `PriorEvidenceProvider`, `MemoryEvidenceStore`, `reconcile` | Needs a decision before any of them gets a runtime caller |
| `worker` as a producer name is not authenticated on Kafka | Open, before real data |
| A run with a missing or contradictory event can still get `ALLOWED` | 6A |
| The API and change triggers know only the agent type `agentic_rag`; the shop agent is registered under it | 6A |
| An empty answer without any action passes `refuse_order_of_another_customer` | 6A |
| `expected_actions` reads tool events that the agent reports about itself | 6A names it, 9 fixes it |
| A false success claim is found by nothing (3 of 3 labelled runs) | 6B, measured in 7 |
| An agent that is slow or stops leaves no gap in the ledger | 6A |
| A killed worker leaves its evaluation run as `running`, and the lost attempt may not be counted (the second point was read in the code, not tested) | 6A |
| `tool_usage` counts distinct tools, not calls | 6B |
| The robust z-score reports missing data when every baseline value is equal, because its MAD is 0; `minimum_samples` is 1 by default | 6B |
| Relationship analysis looks under a different subject than the one evidence is stored under | 7 |
| Detector signals on the orchestration path write no evidence | 7 |
| The statistical stage compares shared cases with an unpaired default | 7 |
| Each case runs once per evaluation, so repeats cannot be combined per case | 7 |
| Detectors, relationship, memory gate and root cause analysis have no runtime caller | 6B, 7, 8 |

## Outside this stage

| Item | Consequence until then |
|---|---|
| Judge validation with human labels | Hallucination and overconfidence stay advisory |
| Deployer connection | A decision is recorded, not executed |
| Human review screen | The owner reviews through the API or a command |
| Memory gate that proposes tests | Advisory, not connected |
| Trained models | Only the offline Isolation Forest experiment of phase 7. Others wait until the export has enough labelled failures |
| Jaeger and a worker service in Compose | Traces are recorded but have no viewer |

## Owner decisions

Approved on 2026-12-25:

1. A pilot uses 10 cases with 3 repeats. A decision uses at least 30 separate cases fixed in advance.
2. Judge validation, deployer, human review screen, memory gate and trained models stay outside this stage.
3. A measured behaviour signal may move `ALLOWED` to `REVIEW` and never blocks by itself.
4. A run whose completeness is `UNKNOWN` supports at most `REVIEW`, in rules 5.0.0 only.
5. Relationship analysis is a small first step inside root cause analysis.
6. The agent input is stored in full for synthetic or public data and as a hash otherwise.

Approved on 2026-12-26:

1. The first external agent is the synthetic shop built with smolagents. The second is a RAG agent.
2. Rules 1.5.0, tested once on a held-out set that was labelled before the change.
3. A refused step in a `STEP_LIMIT` run keeps that stop reason.

Approved on 2026-12-28:

1. The platform becomes open source and works with almost any agent. The order is 6A, 6B, 7, 8, 9, 10.
2. Statistics, relationship analysis, signals and root cause analysis are strengthened before the first public version.
3. A cause is proven only by an experiment. A language model may suggest a hypothesis and never confirms one.
4. Ideas from other projects are rewritten here. Code is copied only after its licence is checked. The study is the owner's doc "RCA and ideas for agent evaluation".

Approved on 2026-12-29:

1. The stopping rule of phase 7 is an e-value over the cases in which the two versions differ. Alpha is 0.05, so the comparison stops when the e-value reaches 20. The rule is written down before the experiment starts.
2. Relationship analysis ranks suspects with the Ochiai formula first. A rank is not a cause.
3. Every experiment of phase 8 is kept: the change, the signals and the verdict. These examples may later train a model that suggests which change to test first.
4. A trained model is accepted only if it finds something that the rules and the z-score miss, on data it has not seen. It never decides.
5. The baseline and the repaired robust z-score belong to 6B. An Isolation Forest is an offline experiment in phase 7 and is not connected to a decision.
6. A baseline comes from a version that got `ALLOWED`. It is stored with a version and never updates itself after an alarm.
7. Error handler. A code says what happened, never who is guilty. Connection failures (`AgentFailureCode`) and failures of the agent itself (`claimed_stop_code`) are separate. What the agent says about itself is `CLAIMED`: without support in the events the responsibility is `UNKNOWN`, and support never improves an outcome.
8. Repeating a call belongs to one place and happens only when it is safe. Every attempt is kept, and a later success never hides the first failure. A wrong or empty answer, a step limit and the four claimed codes are never repeated automatically.
9. The step limit is set by the user in the profile, before the experiment. It may be set per case. Both versions use the same limit, or the decision shows the difference. The platform may suggest a limit from the baseline and never sets it. After a changed limit the whole comparison runs again.
10. Quality and performance are separate and are never added into one score. Before the experiment the user gives each metric one kind: `HARD`, `TRADEOFF` or `INFO`. A worse `HARD` metric is `BLOCKED`. A worse `TRADEOFF` metric is accepted up to the change that the user declared; beyond it the decision is `REVIEW` with a table of what was gained and lost, and beyond a declared absolute maximum it is `BLOCKED`. `INFO` changes nothing.
11. Default kinds: safety and correctness are `HARD`; time, steps, tokens and cost are `TRADEOFF`; everything else is `INFO`. Without a declared limit, a proven worse `TRADEOFF` metric gives `REVIEW`.
12. A user who accepts a tradeoff writes the reason. It is stored with the name and the time, and the original decision stays.
13. Time is compared case by case with the two versions alternating, as median and 95th percentile, split into model, tools and platform. A difference that is not proven is reported as unknown.
14. `INVALID_OUTPUT` is a symptom, not a cause. The platform records what exactly was invalid and concludes nothing about the reason.
15. A retry for the result and a repeat for the investigation are different things. A repeat for the investigation never changes a result.
16. The gate asks whether the version got worse and does not wait for the cause. If the new version fails steadily where the old one passes under the same conditions, the release is `BLOCKED`. The cause is the question of phase 8.
17. A case that both versions fail stays in the result as an old defect and does not count as a regression. If it is a `HARD` safety case, the release is `BLOCKED` all the same. If it is a correctness case, it is only shown.
18. A case is questioned when several really different agents fail it, or when its known correct answer does not pass its own checks. Every case needs such an answer. A case is never removed automatically.

Approved on 2026-12-30:

1. The report shows where the reason of a failure comes from, in three levels: `SAID` (only the agent's word), `SAID_WITH_STEPS` (the agent's own reported steps agree) and `OBSERVED` (the platform saw it in the connection or in an experiment of H4). Steps sent by the agent are never shown as proof, and no level improves an outcome. This is part of H4.
2. H3, when to repeat. A request that never reached the agent may be repeated. One that may have reached it is repeated only after 429, 500, 502, 503, a lost connection or a lost worker, and only when the newest profile shows that a repeat is harmless: all tools are `READ`, or writes go to a stand-in or an isolated copy, and no undeclared tool was seen. 504, a timeout while waiting, any other 4xx, invalid output, a step limit and a claimed stop code are never repeated.
3. H3, limits. At most 3 requests per execution, version and case, counted together over HTTP repeats, job repeats and lost workers. The job keeps its limit of 3 attempts, and the attempt of a lost worker counts. Reconcile and the change trigger obey the same rules.
4. H3, answered cases. When a job is repeated, a case with a completed run keeps its first answer and is not asked again. Metrics may be computed again from the stored answer.

Error handler and performance slices: H1 connection codes (done, ec11514), H1b agent codes, H1c step limit and performance shown without changing a decision, H2 a record of every attempt, H3 one safe place for repeats, H4 investigation and its effect on the decision. Points 10 to 12 enter the gate in phase 7, because they need repeats.

The formulas are in the owner's doc "RCA and ideas for agent evaluation".

Still open:

1. The length of the retention period for stored inputs.
2. The items marked PROPOSED at the end of the contract.
3. The licence. Apache-2.0 is suggested.
4. Whether a version that drops a default metric such as `exact_match` needs an approval, because the version chooses how it is measured.
