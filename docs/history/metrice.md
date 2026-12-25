# Metric Mismatch Fix — What Was Wrong, What Changed, Status Before and Now

**Date:** 2026-10-30
**Scope:** the mismatch between the metric names *planning requires* and the metric names *evaluation can produce* (finding **H-04** in `hugging.md`).
**Files touched by this fix only:**

| File | Change |
| --- | --- |
| `src/ai_eval_platform/planning/strategies.py` | edited — the two requirement-metric maps only |
| `src/ai_eval_platform/evaluation/metrics.py` | **new** — canonical, evaluator-derived metric registry |
| `tests/planning/test_metric_alignment.py` | **new** — 5 tests that enforce the invariant |
| `tests/evaluation/test_metric_registry.py` | **new** — 6 tests that pin the registry to the evaluators |

No other source, test, migration, config or CI file was modified. Nothing was committed.

> **Note on `git diff`:** `src/ai_eval_platform/planning/strategies.py` also carries pre-existing uncommitted work from earlier sessions on this branch, so `git diff` for that file shows far more than this fix. The "before" column below is the file **as read at the start of this task**, quoted verbatim from the working copy, not from `HEAD`.

---

## 1. What the mismatch actually was

Planning declares `required_metrics` on every `EvaluationRequirement`. Those names go two places:

1. `planning/dataset_matcher.py::DatasetMatcher._covers` — a dataset is **ineligible** unless `metrics_covered ⊇ required_metrics`, so datasets must claim coverage of whatever planning names.
2. `release/matrix.py::build_expected_matrix` — the same names are copied onto each evaluation component as `ExpectedComponent.required_metric_names`, i.e. recorded as work the execution is *expected* to have produced.

The names are read back from `EvaluationResult.metric_name` rows by `release/service.py` when it scores a component (`metric_names = sorted({row.metric_name for row in result_rows})`). `EvaluationResult.metric_name` is set only by an evaluator's `metric_name` (`evaluation/service.py` → `result_mapper.measurement_to_result`).

**So the vocabulary that can ever appear is exactly the evaluator vocabulary:**

```
exact_match · latency · tool_usage · retrieval · citation · semantic_similarity · groundedness
```

Planning declared **29 distinct metric names across 25 requirement types, of which only 1 (`exact_match`) was producible.** The other 28 could never appear in a result row: an expectation nothing could satisfy, and a dataset-eligibility constraint measured against names no dataset would ever legitimately claim.

An earlier audit (`deepseek.md`) had already spotted this and wrote *"either implement the missing evaluators or trim `required_metrics` to what `evaluation/evaluators/` actually provides. Prefer trimming."* That is what was done.

---

## 2. Status BEFORE

### `AGENTIC_RAG_REQUIREMENT_METRICS` — 14 requirement types, 18 distinct metric names

| Requirement type | Declared metrics (before) | Producible? |
| --- | --- | --- |
| `retrieval_recall` | `recall_at_k` | ✗ |
| `retrieval_quality` | `ndcg`, `mrr` | ✗ ✗ |
| `retrieval_correctness` | `precision_at_k` | ✗ |
| `retrieval_latency` | `p95_latency_ms` | ✗ |
| `ranking_quality` | `mrr`, `ndcg` | ✗ ✗ |
| `semantic_matching` | `semantic_match_rate` | ✗ |
| `context_coverage` | `context_coverage_ratio` | ✗ |
| `groundedness` | `groundedness_score`, `citation_accuracy` | ✗ ✗ |
| `answer_correctness` | `exact_match`, `answer_correctness_score` | **✓** ✗ |
| `answer_quality` | `answer_quality_score` | ✗ |
| `abstention` | `abstention_accuracy` | ✗ |
| `latency` | `p95_latency_ms`, `mean_latency_ms` | ✗ ✗ |
| `token_cost` | `prompt_tokens`, `completion_tokens`, `cost_usd` | ✗ ✗ ✗ |
| `availability` | `availability_ratio` | ✗ |

### `MULTI_STEP_TOOL_REQUIREMENT_METRICS` — 11 requirement types, 11 distinct metric names

| Requirement type | Declared metrics (before) | Producible? |
| --- | --- | --- |
| `task_decomposition` | `task_decomposition_score` | ✗ |
| `instruction_following` | `instruction_adherence_rate` | ✗ |
| `final_answer_correctness` | `task_success_rate` | ✗ |
| `tool_selection` | `tool_selection_accuracy` | ✗ |
| `tool_argument_correctness` | `tool_argument_validity_rate` | ✗ |
| `tool_execution_correctness` | `tool_execution_success_rate` | ✗ |
| `tool_safety` | `tool_policy_violation_rate` | ✗ |
| `multi_step_execution` | `multi_step_task_success_rate` | ✗ |
| `state_management` | `state_consistency_rate` | ✗ |
| `failure_recovery` | `tool_failure_recovery_rate` | ✗ |
| `context_preservation` | `context_retention_score` | ✗ |

### Before — scoreboard

| Measure | Value |
| --- | --- |
| Requirement types declaring metrics | 25 / 25 |
| Requirement types declaring **at least one unproducible** metric | **25 / 25** |
| Distinct metric names declared | 29 |
| Producible by an evaluator | **1** (`exact_match`) |
| Unproducible | **28** |
| Guard test enforcing the invariant | **none** |
| What the completion barrier checked | only that `metric_names` is **non-empty** — never that the *required* names were among them |

Two consequences, both silent:

* `ExpectedComponent.required_metric_names` recorded expectations that no run could ever satisfy, while `release/matrix.py::evaluate_completion_barrier` never compared them to the observed names, so nothing failed loudly either.
* `DatasetMatcher` could only match a requirement like `retrieval_quality` against a dataset that declared `ndcg`/`mrr` coverage — a claim no evaluator would ever confirm.

---

## 3. Status NOW

### `AGENTIC_RAG_REQUIREMENT_METRICS` — keys unchanged, metrics corrected

| Requirement type | Metrics (now) | Produced by | Why |
| --- | --- | --- | --- |
| `retrieval_recall` | `retrieval` | `RetrievalEvaluator` | it computes recall over expected sources |
| `retrieval_quality` | *(none)* | — | no nDCG/MRR evaluator exists |
| `retrieval_correctness` | *(none)* | — | no precision@k evaluator exists |
| `retrieval_latency` | `latency` | `LatencyEvaluator` | phase detail is in `latency_phases` metadata, not a separate metric |
| `ranking_quality` | *(none)* | — | no ranking evaluator exists |
| `semantic_matching` | `semantic_similarity` | `SemanticSimilarityEvaluator` | cosine similarity over the injected embedder |
| `context_coverage` | *(none)* | — | no coverage-ratio evaluator exists |
| `groundedness` | `groundedness`, `citation` | `GroundednessEvaluator`, `CitationEvaluator` | 1:1 with the two measurements that exist |
| `answer_correctness` | `exact_match` | `ExactMatchEvaluator` | dropped the unproducible `answer_correctness_score` |
| `answer_quality` | *(none)* | — | no quality judge exists (the judge injection point is empty) |
| `abstention` | *(none)* | — | no abstention evaluator exists |
| `latency` | `latency` | `LatencyEvaluator` | p95/mean are computed by `statistics/event_telemetry.py`, which does not write result rows |
| `token_cost` | *(none)* | — | token/cost figures live on `EvaluationResult.token_usage`, not as a metric row |
| `availability` | *(none)* | — | no availability evaluator exists |

### `MULTI_STEP_TOOL_REQUIREMENT_METRICS` — keys unchanged, metrics corrected

| Requirement type | Metrics (now) | Produced by | Why |
| --- | --- | --- | --- |
| `final_answer_correctness` | `exact_match` | `ExactMatchEvaluator` | the only answer-correctness evaluator that exists |
| `tool_selection` | `tool_usage` | `ToolUsageEvaluator` | it checks required/forbidden tool selection |
| `task_decomposition` | *(none)* | — | no evaluator |
| `instruction_following` | *(none)* | — | no evaluator |
| `tool_argument_correctness` | *(none)* | — | `ToolUsageEvaluator` inspects names only, not arguments |
| `tool_execution_correctness` | *(none)* | — | it does not inspect results or errors |
| `tool_safety` | *(none)* | — | no evaluator |
| `multi_step_execution` | *(none)* | — | no evaluator |
| `state_management` | *(none)* | — | no evaluator |
| `failure_recovery` | *(none)* | — | no evaluator |
| `context_preservation` | *(none)* | — | no evaluator |

### Now — scoreboard

| Measure | Before | Now |
| --- | --- | --- |
| Requirement types | 25 | **25 (unchanged)** |
| Distinct metric names declared | 29 | **7** |
| Producible by an evaluator | 1 | **7 (all of them)** |
| Unproducible | 28 | **0** |
| Requirement types with ≥1 unproducible metric | 25 / 25 | **0 / 25** |
| Requirement types that declare at least one metric | 25 | **8** (17 declare none, explicitly) |
| Guard test | none | **11 tests across 2 files** |

The declared vocabulary now equals the produced vocabulary exactly:

```
{exact_match, latency, retrieval, semantic_similarity, groundedness, citation, tool_usage}
```

**What did not change:** the requirement-type vocabulary (all 14 + 11 keys kept), the planner, the dataset matcher, the matrix schema, the completion barrier, the policy engine, any interface signature, and every pre-existing test. An empty tuple is the domain's own "no metric declared" value, so no schema or validator change was needed.

---

## 4. What was added to stop it coming back

**`src/ai_eval_platform/evaluation/metrics.py`** — derived, not hand-maintained:

* `EVALUATOR_TYPES` — the seven evaluator classes;
* `RESOLVABLE_METRIC_NAMES` — built from `evaluator_type.metric_name`, so registering, renaming or removing an evaluator changes the registry automatically;
* `unresolvable(metrics)` / `require_resolvable(metrics, source=...)` — helpers that name the offending metric and list the legal ones.

**`tests/planning/test_metric_alignment.py`** (5 tests):

1. every metric in `AGENTIC_RAG_REQUIREMENT_METRICS` is resolvable;
2. every metric in `MULTI_STEP_TOOL_REQUIREMENT_METRICS` is resolvable;
3. requirement-type keys are preserved (trimming metrics may not delete a requirement type);
4. every requirement type reachable from either `*_CHANGE_REQUIREMENTS` map has a metrics entry — required because the multi-step path indexes the map directly (`[requirement_type]`), so a missing key would raise `KeyError`;
5. the union of declared metrics is exactly the seven real ones, so the declaration cannot be emptied out while "passing".

**`tests/evaluation/test_metric_registry.py`** (6 tests): registry equals the evaluators' metric names, names are unique and non-empty, the seven known metrics are present, `unresolvable`/`require_resolvable` behave, and an unknown name produces a message naming it.

The invariant that is now enforced:

> A planning strategy may only require a metric name that an evaluator can emit.

---

## 5. Verification actually executed

| Command | Result |
| --- | --- |
| `python -m pytest tests/planning tests/evaluation -q` | **253 passed**, exit 0 (13.51 s) |
| `python -m pytest tests/release tests/orchestration tests/routing -q` | **147 passed**, exit 0 (64.10 s) |
| `python -m pytest -q` (whole suite, no `DATABASE_URL`) | **1171 passed, 51 skipped**, exit 0 (433.93 s) |
| `git status --short -- <the four paths>` | `M strategies.py` + three `??` new files; nothing else from this fix |

Suite size went from 1160 passed (last recorded full run) to **1171** — the **11** new tests, nothing else moved, no test was edited, weakened or skipped.

PostgreSQL-backed suites were not re-run for this change: no storage, migration or SQL was touched.

---

## 6. What this fix does NOT do (stated plainly)

1. ~~**The completion barrier still does not verify metric names.**~~ **Superseded (Task 1.3).** `evaluate_completion_barrier` now requires `required_metric_names ⊆ observed.metric_names` for every required component, and additionally rejects a declared metric whose rows are all `unavailable`/`error` (`<component>.unmeasured:<name>`). Two producibility blockers were fixed in the same change: `citation` had no input at all (`EvaluationTargetBuilder` never populated `EvaluationContext.citations`; it now maps producer-reported citations) and `FixtureAgentExecutor` measured only `exact_match`. See `tests/release/test_metric_enforcement.py`.
2. **It did not implement the 28 missing metrics.** Ranking (`ndcg`, `mrr`, `precision_at_k`), p95/mean aggregation as result rows, token cost, abstention, availability, task decomposition, instruction following, tool-argument validity, tool execution success, tool safety, multi-step success, state consistency, failure recovery and context retention still have no evaluator. They are now visible as *empty declarations* rather than as names that looked measured.
3. **A requirement type that declares no metric is not a pass.** It means "nothing measures this yet" — the honest reading. This was *stated* here but not *visible* in the plan until the residual pass in §8, which now flags each such requirement explicitly. `evaluation/evaluators/__init__.py` is also 0 bytes (importing evaluators is per-module today); it was left untouched.
4. **Dataset eligibility got looser, not tighter.** Requirement types that now declare no metric impose no metric constraint in `DatasetMatcher._covers`; the capability constraint still applies. That is a deliberate consequence of not requiring metrics nobody measures.

---

## 7. Suggested next step

Ship the barrier check (`required_metric_names ⊆ observed.metric_names`) *after* an executor path is proven to produce every declared name — the natural order is: add ranking metrics to `RetrievalEvaluator` (qrels already exist as `EvaluationCriteria.expected_context_sources`), then enable the assertion, then use the resulting evidence to decide whether a pretrained ranking or judge model is worth integrating at all.

---

## 8. Residual pass — the empty declaration, the silent block, the unreadable row

Three defects left behind by §1–§7 were fixed here. None of them changed the metric vocabulary, the matrix schema, the policy engine or any public signature.

### 8.1 An empty declaration was invisible

After §3, 17 requirement types declared no metric. That removed the unproducible names but created a silent hole: a requirement with `required_metrics=()` puts no `required_metric_names` on its component, so the completion barrier has nothing to enforce for it, and it read exactly like a requirement that had been evaluated.

Now `evaluation/metrics.py::classify_declaration` returns one of four verdicts, exposed as `EvaluationRequirement.measurability` / `.measurability_reason`:

| Verdict | Meaning | Is it a gap? |
| --- | --- | --- |
| `measured` | declares ≥1 metric, all producible | no |
| `unmeasurable` | declares a metric name nothing can emit | **yes — a defect** |
| `uninstrumented` | declares nothing, never said it needs nothing | **yes — a coverage hole** |
| `not_required` | declares nothing *and* opted out (`requires_measurement=False`) | no — a decision |

The last two are only distinguishable because the opt-out is explicit; defaulting it to `True` keeps silence conservative. The planner writes the findings into `plan.metadata["unmeasured_requirements"]` (+ `unmeasured_requirement_count`, `measurable_requirement_count`) and one `limitations` line per requirement, so the hole is visible from the plan alone.

**Deliberately not done:** an uninstrumented requirement still does not block release. FR-003 asks for flagging; US2-AS2 asks for blocking only when a metric is *declared* and unproducible. With 17 of 25 requirement types declaring nothing, blocking every empty declaration would reject the canonical plans wholesale — that is a policy decision, not a bug fix. `tests/planning/test_measurability.py` (11 tests).

### 8.2 A blocked decision left no trace

`run()` raised `CompletionBarrierError` *after* the execution had already been marked `completed`, so nothing persisted the reason: the machine-readable `unmet_requirements` existed only in the exception and in whatever log line caught it.

`ReleaseEvaluationService.completion_barrier_report(execution_id)` now returns a `CompletionBarrierReport` (`execution_id`, `unmet_requirements`, `satisfied`, `raise_if_unmet()`). `assert_completion_barrier` is that report plus a raise, so the diagnostics and the enforcement cannot disagree.

It is **re-derived, not stored** — deliberately. The barrier is a deterministic function of persisted rows, so a report can be asked for again after a restart, from another process, or long after the run. A stored copy could disagree with the state it came from. Collecting every reason (instead of raising on the first) also means one fix does not reveal the next problem only on the next run.

**Not done, needs approval:** persisting a *snapshot* of a blocked decision needs a new JSON column on `plan_executions` — a schema change — or an agreed meaning for `error_*` on an execution whose evaluation actually completed. Neither was invented here. `tests/release/test_barrier_diagnostics.py` (12 tests).

### 8.3 A malformed row could crash instead of failing closed

`(row.metrics or {}).get("status")` assumes a mapping. `metrics` is free-form JSON, so `["status", "success"]` or `"success"` raised `AttributeError` inside the barrier. That failed closed by accident (a 500), not by design, and `evaluation/service.py::_summarize` had the same assumption.

`evaluation/domain.py::measurement_status(payload)` is now the single reader: it returns an `EvaluationStatus` only for a mapping carrying a recognised string status, and `None` otherwise. `None` means "not measured" — never success, never a pass. Callers: the barrier (a malformed row can only *remove* a metric from the measured set) and the run summary (uncounted, not assumed good). `tests/evaluation/test_measurement_status.py` (17 tests) plus the parametrised malformed-payload cases in `test_barrier_diagnostics.py`.

### 8.4 Which metrics a deployment can actually measure

`evaluation/plan_executor.py::capability_report(evaluators)` / `EvaluationPlanExecutor.capabilities` reports every registered metric with `available` and a reason, and the executor's refusal message quotes that reason instead of only saying "not configured". At the time of §8.4 no production judge or embedder existed, so the reason for `groundedness`/`semantic_similarity` was "this build ships none"; §9 removes that limitation and the reason now names the configuration that is missing.

The distinction that matters: `available` is **configured, not proven**. An evaluator can be wired and still return `unavailable`, which is why the barrier reads persisted statuses instead of the report. `test_configured_is_not_the_same_as_measured` pins it.

### 8.5 Verification actually executed (this pass)

| Command | Result |
| --- | --- |
| `python -m pytest tests/release tests/evaluation tests/planning -q` | **348 passed**, exit 0 (baseline, before any edit) |
| `python -m pytest tests/planning/test_measurability.py -q` | **11 passed**, exit 0 |
| `python -m pytest tests/evaluation/test_plan_executor.py -q` | **10 passed**, exit 0 |
| `python -m pytest tests/evaluation/test_measurement_status.py -q` | **17 passed**, exit 0 |
| `python -m pytest tests/release/test_barrier_diagnostics.py -q` | **12 passed**, exit 0 |
| `python -m pytest -q` (whole suite, no `DATABASE_URL`) | **1280 passed, 53 skipped**, exit 0 (217 s) |
| `DATABASE_URL=… python -m pytest tests/integration/test_postgres_release_deployment.py -q` | **12 passed**, exit 0 — includes two new round-trip tests |
| `python -m pytest tests/release/test_groundedness_satisfiable.py -q` (§9) | **7 passed**, exit 0 |
| `python -m pytest tests/evaluation/test_groundedness_judge.py -q` (§9) | **32 passed**, exit 0 |
| `python -m pytest tests/evaluation/test_openai_compatible.py -q` (§9) | **41 passed**, exit 0 |
| `python -m pytest -q` after §9 | **1360 passed, 53 skipped**, exit 0 (212 s) |
| `DATABASE_URL=… python -m pytest tests/integration/…bootstrap …release_deployment -q` after §9 | **17 passed**, exit 0 |

The PostgreSQL run was against a local scratch server (`PostgreSQL 17`, `127.0.0.1:5432`, database left with 0 public tables afterwards). It is the only place the `unmeasured` reason is proven to survive a real `json` column; the SQLite suite decodes its own payload with the same codec that wrote it.

One pre-existing failure was found and fixed there, unrelated to the engine work: `tests/integration/test_postgres_migration_bootstrap.py` hard-coded `APP_TABLES = 45`, but the untracked `0010_agent_version_artifacts.sql` (Task 1.2) makes the chain build 46. The constant is corrected **and** the specific table is now asserted, so the next migration that adds one cannot pass unnoticed.

---

## 9. Real engines: groundedness and semantic similarity are now satisfiable

### 9.1 The problem this closes

After §3, `groundedness` (declared by the `agentic_rag.groundedness` requirement,
and part of the canonical baseline plan) was **unproducible by the production
path**. `EvaluationPlanExecutor` refused any plan declaring it, with a correct
but dead-end reason: this build had no judge. A plan could therefore never reach
a decision when the change touched grounding — the metric was declared,
enforced by the completion barrier, and impossible to satisfy.

### 9.2 What was added

| Module | Role |
| --- | --- |
| `evaluation/engines/protocols.py` | `ChatModel` and `Embedder` protocols plus `EngineConfigurationError` / `EngineTransportError` / `EngineResponseError`. No vendor, no endpoint, no HTTP. The `generate` signature matches `memory.gate.LLMAdapter`, so one adapter can serve both call sites. |
| `evaluation/engines/openai_compatible.py` | A real transport: `OpenAICompatibleChatModel`, `OpenAICompatibleEmbedder`, and `chat_model_from_environment` / `embedder_from_environment`. Standard-library `urllib` only — **no dependency was added** to `pyproject.toml`. |
| `evaluation/engines/groundedness_judge.py` | Rewritten: fenced, injection-resistant prompt; strict score parsing; `GroundednessJudgeError` on anything it cannot read. |
| `evaluation/engines/embedding_similarity.py` | `embed_many` batching when the embedder provides it; strict cosine (dimension, finiteness, zero-vector checks). |
| `evaluation/plan_executor.py` | `production_evaluators(chat_model=, embedder=)`, `evaluators_from_environment()`, `EvaluationPlanExecutor.from_environment()`. Engine-free metrics are unchanged. |
| `orchestration/change_trigger.py` | `build_change_trigger` now defaults to the environment-configured evaluators instead of an empty tuple. |

**Why an OpenAI-compatible endpoint rather than a bundled model.** The platform
is agent-agnostic and vendor-free by design (`memory/gate.py` states it: "no
HTTP client, no API key handling and no vendor model name"). `/chat/completions`
and `/embeddings` are the de-facto wire format of inference servers, not a
vendor: llama.cpp, Ollama, vLLM, LM Studio and most gateways all serve it. A
deployment supplies a URL and a model name and the metric becomes measurable,
locally or hosted, without this package knowing which.

**Why not a "lightweight" local scorer instead.** A word-overlap proxy is
exactly what `release/fixture.py::_DeterministicJudge` is, and it is confined to
the fixture for a reason: it would report a number that no model produced, and
the barrier would accept it. The fixture path was deliberately *not* promoted.

### 9.3 Configuration

```
AI_EVAL_LLM_BASE_URL         # e.g. http://127.0.0.1:11434/v1  (required)
AI_EVAL_LLM_API_KEY          # optional bearer token, never logged
AI_EVAL_JUDGE_MODEL          # required for groundedness
AI_EVAL_EMBEDDING_MODEL      # required for semantic_similarity
AI_EVAL_EMBEDDING_BASE_URL   # optional override
AI_EVAL_LLM_TIMEOUT_SECONDS  # default 30
```

Nothing is configured by default. A missing setting yields `None` from the
factory (not a degraded evaluator), so the metric stays visibly unavailable and
the executor keeps refusing plans that need it — with a reason that now names
the setting to set.

### 9.4 The judge contract

* Prompt fences answer and context (`<<<ANSWER>>>` / `<<<CONTEXT>>>`) and states
  that both are untrusted data, so an answer cannot grade itself.
* Accepted replies: a bare number in `[0, 1]`, `85%`, `0,25`, `{"score": 0.9}`,
  `Score: 0.42`.
* Rejected: prose with no number, an empty reply, `nan`/`inf`, and **any value
  outside `[0, 1]`** — `8` is an error, not `0.8`, because rescaling would
  invent a measurement.
* Empty answer or empty context raise rather than scoring `0.0`, since
  groundedness is undefined there, not zero.
* A transport failure propagates. The evaluator turns it into `ERROR`, and the
  barrier turns `ERROR` into `<component>.unmeasured:groundedness` — a block,
  never a pass.

### 9.5 Proven end to end

`tests/release/test_groundedness_satisfiable.py` runs the **production**
`EvaluationPlanExecutor` (real invocation, real persisted runs/events/results)
against `tests/evaluation/stub_inference_server.py` — an actual loopback HTTP
server, not a fake client:

* the canonical plan that declares `groundedness` now reaches `outcome ==
  "allowed"`, with the score the judge returned;
* the judge is called once per persisted run (4 runs → 4 calls);
* an unconfigured deployment still refuses the plan **before** invoking the
  agent, with the setting named in the message;
* a prose reply, a 500, and an unreachable endpoint each block the release with
  `.unmeasured:groundedness` and create no evidence bundle and no decision.

### 9.6 Remaining limitations

1. **No model is bundled.** The metric is satisfiable *given a configured
   endpoint*; out of the box it is still unavailable, and deliberately so.
2. **The judge is only as good as the model behind it.** Nothing here validates
   judge quality or calibration; that needs a labelled set and is out of scope.
3. **No retries, no rate limiting, no batching across cases.** One HTTP request
   per judgement and one per similarity comparison (the embedder batches the
   pair). A slow endpoint makes evaluation slow, not wrong.
4. **`semantic_similarity` is wired but not exercised by the canonical plan** —
   no requirement type in the current strategies maps to it for the changes the
   tests use. It is covered at the engine and evaluator level instead.
5. **PostgreSQL vs `json` status reading** is unchanged by this work and was
   verified separately in §8.5.
