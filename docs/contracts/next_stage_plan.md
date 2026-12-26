# Next stage plan

Companion to `agent_event_contract_v1.md`. State on 2026-12-26. Owner: Nader Nassreddine. A layer is finished only when a real run passes through it and reaches the next layer.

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
| 5C | Input privacy in `runs`, retention period, `TOOL_UNDECLARED`, command for frequent refusals | Next, Claude Code | A confidential question is found only in its dataset case, and an undeclared tool is visible in the ledger |
| 5D | Real model in the shop agent, isolation, stand-ins connected | After 5B and 5C | 10 cases with 3 repeats run with a real model, and the agent cannot read the platform's files, secrets or database |
| 5E | Conformance checker aligned with the platform | In progress, DeepSeek | Checker and platform give the same completeness on real exported runs |
| 6 | Runtime for the signals, one profile mapping, three gates, late signals, timing record, fingerprints, rules 5.0.0 (off by default), required tools per case, trace to the outbox relay | Not started, Claude Code | A late signal returns `ALLOWED` to `REVIEW`, and its delay has a stage |
| 7 | Error rates per signal, repeats, statistics, budget, one failing case does not stop the others, relationship as the first step of the cause search, check of false claims in the answer | Started early: 30 labelled runs, 24 held-out runs, measurement tool, rules 1.5.0 | Planted cause found, decoy not accused, same version against itself is quiet, at least 59 healthy runs |
| - | Stop point | Owner | If 7 fails, 8 does not start |
| 8 | Root cause by revert experiment | Not started | One cause proven in both directions |
| 9 | Second agent: RAG over synthetic policy documents | Not started | Profile and adapter only, no core change |
| 10 | Frozen export and full demo | Not started | The demo runs from a clean machine |

Phase 5 closes when 5A to 5E are done and the contract's section 16 has no line for phase 5.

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
| `tool_usage` counts distinct tools, not calls | 6 |
| Relationship analysis looks under a different subject than the one evidence is stored under | 7 |
| Detector signals on the orchestration path write no evidence | 7 |
| The statistical stage compares shared cases with an unpaired default | 7 |
| Each case runs once per evaluation, so repeats cannot be combined per case | 7 |
| Detectors, relationship, memory gate and root cause analysis have no runtime caller | 6, 7, 8 |

## Outside this stage

| Item | Consequence until then |
|---|---|
| Judge validation with human labels | Hallucination and overconfidence stay advisory |
| Deployer connection | A decision is recorded, not executed |
| Human review screen | The owner reviews through the API or a command |
| Memory gate that proposes tests | Advisory, not connected |
| Trained models | After the export has enough labelled failures |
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

Still open:

1. The length of the retention period for stored inputs.
2. The items marked PROPOSED at the end of the contract.
