# Next stage plan

Companion to `agent_event_contract_v1.md`. Owner: Nader Nassreddine. A layer is finished only when a real run passes through it and reaches the next layer.

## Rules of work

1. One layer at a time, discussed before it is built. The question it answers, its input and output, today's defects, the options and their price, and the test that proves it.
2. One agent owns each file. Only Claude Code writes migrations.
3. Sonnet writes slices whose steps and tests are fully specified. Opus writes migrations, transactions, leases, concurrency, statistics, policy and root cause analysis.
4. Every slice is reviewed on disk before the owner commits. Agents run no Git commands.
5. Synthetic or public data only.
6. Each agent works in its own Git worktree and folder. The owner creates and merges them.
7. One full test suite at a time on this laptop. Other agents run only their own tests.
8. Cursor is optional and only reviews. It writes no code in this stage.

## Phases

| # | Phase | Who | Done when |
|---|---|---|---|
| 1 | Trace from API to worker | Claude Code | Done, 2026-12-25 |
| 2 | Silent event loss in ingestion | Claude Code | Every event is stored, scheduled for retry, or in the dead-letter queue |
| 3A | Lifecycle, producer, real step times, validated worker events, run created before the agent is called | Claude Code | A failed agent call leaves a complete failed run |
| 3B | What went in, the model that answered, tokens, agent refusal | Claude Code | Two models can be told apart from stored events alone |
| 3C | Profile, unknown types, gap and refusal ledger, base signal stopped for new events | Claude Code | An unknown type and a refusal are both visible and neither stops a run |
| 4 | Six behaviour signals as pure functions, plus planted-fault fixtures | DeepSeek | Each finds its planted fault and stays quiet on the healthy case |
| 5 | First external agent and its adapter, with stand-ins for write tools and a trace header sent to the agent | Antigravity | Real runs at visibility V2 or higher, on cases whose answers can be checked without a judge |
| 6 | Decision rules 5.0.0 (off by default), three gates, timing record, fingerprints, late signals, event telemetry service connected, evaluator spans named by metric, trace carried to the outbox relay | Claude Code | A late signal returns `ALLOWED` to `REVIEW`, and its delay has a stage |
| 7 | Repeats per case, statistics and relationship, including the wrong evidence address | Claude Code | Planted cause found, decoy not accused, same version against itself is quiet, and the method is also tried on a public failure-attribution dataset if its license allows |
| - | Stop point | Owner | If 7 fails, 8 does not start |
| 8 | Root cause by revert experiment | Claude Code | One cause proven in both directions |
| 9 | Second, different agent | DeepSeek | Profile and adapter only, no core change |
| 10 | Frozen export and full demo | Claude Code | The demo runs from a clean machine |

Phase 4 runs beside 2 and 3. Phase 5 starts after 3B.

## Known defects and where they are fixed

| Defect | Phase |
|---|---|
| Two different events with one number: the second is lost | 2, then 3A keeps both |
| A failed agent call leaves no run | 3A |
| All events of a run share one time | 3A |
| Worker events miss required fields, such as tool success | 3A |
| Model and tokens are never recorded on the real path | 3B |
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

1. PROPOSED CHANGE, not approved yet: 10 cases with 3 repeats are a pilot only, for variation and cost. The decision experiment uses at least 30 separate cases fixed in advance. The earlier rule "grow only if the result is not clear" is withdrawn because it raises false alarms.
2. The five items agreed as outside this stage stay outside: judge validation, deployer, human review screen, memory gate, trained models.
3. Still open: which external agent. Needed before phase 5. Its cases need answers that can be checked without a judge, because the judge is not validated.
4. PROPOSED, not approved yet: a measured behaviour signal may move `ALLOWED` to `REVIEW` and never blocks by itself in this stage.
5. PROPOSED, not approved yet: a run whose completeness is `UNKNOWN` supports at most `REVIEW`.
