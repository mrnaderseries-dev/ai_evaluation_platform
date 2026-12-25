# FIX_1 — Groundedness now grades retrieved text, not resource identifiers

**Repository:** `C:\Users\user\ai-evaluation-platform`
**Branch:** `review/routing-planning-dataset-contract` (HEAD `e77d808`, unchanged — no commit, no push)
**Fixes:** finding **C-1** in `production_readiness_audit.md`
**Status:** implemented, tested, verified end to end; PostgreSQL integration re-run

---

## 1. What was wrong

The audit captured the exact prompt the judge received through the production path:

```
--- JUDGE CONTEXT BLOCK SENT TO MODEL (before) ---
<<<CONTEXT>>>
- doc-1
- doc-2
<<<END CONTEXT>>>
```

The platform asked a language model *"is this answer supported by `doc-1` and `doc-2`?"*. The model
had no text to check against. Whatever number it returned was stored as a `success`
`EvaluationResult`, which satisfied the completion barrier — so an unanswerable question was
converted into a passing metric.

Root cause was structural, in three places:

| Layer | File:line (before) | Problem |
| --- | --- | --- |
| Event contract | `schemas/events/context_events.py:8-14` | `ContextResource` had `resource_id`, `resource_type`, `source`, `relevance_score`, `metadata` — **no content field**, so the text could not travel |
| Target building | `evaluation/target_builder.py:110-121` | `ContextSource.items` was built from `resource["resource_id"]` — the only thing available |
| Evaluation | `evaluation/evaluators/groundedness.py:33,44` | passed `context_source.items` to the judge as the context |

Nothing in that chain was a "bug" in isolation: each layer did the only thing it could. The metric
was therefore enforced, recorded, and meaningless.

---

## 2. What "fixed" means here

The fix separates two facts that had been collapsed into one field, and then makes the missing fact
**loud** instead of silently substituting the wrong one.

* **Identity** — *which* chunks were retrieved. Needed by `RetrievalEvaluator`, which intersects
  these against `criteria.expected_context_sources` (`evaluators/retrieval.py:30`). Kept as
  `ContextSource.items`, unchanged.
* **Content** — *what those chunks say*. Needed by the judge. Now carried as
  `ContextSource.contents`.
* **Absence** — "no text reached the platform". Now produces `UNAVAILABLE`, which the completion
  barrier reports as `<component>.unmeasured:groundedness` and blocks, instead of grading ids.

### 2.1 Why not simply replace `items` with text

That would have silently broken retrieval recall: `RetrievalEvaluator` compares `items` against the
ids in `criteria.expected_context_sources`, so substituting prose for `doc-1` would turn every
recall computation into a guaranteed miss. Two different consumers need two different facts; the
data model now states that instead of forcing a choice.

### 2.2 Why fail closed instead of falling back to identifiers

A fallback would have preserved exactly the defect being fixed: the system would keep producing a
number that no evaluator could justify. Falling back is *convenient* and *wrong*. The honest
outcome — "we cannot measure groundedness because no text reached us" — is what the barrier is
built to express, and it now says so explicitly in the evaluator feedback:

> `Retrieved context text is unavailable; groundedness cannot be measured from resource identifiers.`

### 2.3 Why the field is optional, not required

Not every producer has the chunk text: an agent that only reports provenance, or a deployment that
may not persist retrieved documents, still produces a valid run. `content: str | None = None` keeps
those events valid (the pydantic validator accepts them unchanged) while making groundedness
unmeasurable for them — a visible, blocking gap rather than a fabricated score.

### 2.4 Why no database migration

`events.payload` is already a JSON column (`storage/models.py:216`) and payloads are validated
against the pydantic event models (`ingestion/event_validator.py:65-95`). Adding an optional field
is therefore a contract change only: no `ALTER TABLE`, no migration, no backfill. Historical events
without content remain readable and simply cannot be re-graded for groundedness.

### 2.5 Why not use `ContextResource.metadata`

`metadata` is a free-form escape hatch; storing graded content there would make the contract
invisible, unvalidated, and easy to drop in a refactor. A first-class optional field is validated
by the same model that documents it, which is what the audit's "Option B" recommended.

---

## 3. What was changed

| File | Change | Why |
| --- | --- | --- |
| `schemas/events/context_events.py` | `ContextResource.content: str | None = None` with a docstring stating ids ≠ text and that absence means "cannot measure" | Gives the text a place to travel; additive, so existing events stay valid |
| `src/ai_eval_platform/evaluation/domain.py` | `ContextSource.contents: tuple[str, ...] = ()`, documented as *not* index-aligned with `items` | Carries text to evaluators without overloading identity |
| `src/ai_eval_platform/evaluation/target_builder.py` | `_context_source` also collects `content` from resources that have non-empty text; explicit comment that absent content is **not** substituted with the id | The mapping point where the defect lived |
| `src/ai_eval_platform/evaluation/evaluators/groundedness.py` | Uses `context_source.contents`; returns `UNAVAILABLE` when empty; metadata now records both `context_items` (texts) and `context_item_ids` | The judge can no longer be handed identifiers |
| `src/ai_eval_platform/evaluation/plan_executor.py` | `AgentAnswer.context_contents: tuple[str, ...] = ()`, paired by index with `context_resources` via `_context_resource_payloads`; emits `{"resource_id", "content"}` | The production producer must be able to supply text |
| `src/ai_eval_platform/release/fixture.py` | `FIXTURE_CONTEXT_TEXT` + content in the fixture's `context_assembled` payload | Otherwise the fixture's own groundedness would be unmeasurable (and the barrier would say so) |
| `tests/evaluation/test_target_builder.py` | +3 tests: text mapped to `contents`; ids without text leave `contents` empty; mixed/blank/non-string content contributes only what is text | Pins the mapping in both directions |
| `tests/evaluation/test_evaluation_layer.py` | Target fixture carries `contents`; `test_groundedness_uses_judge` asserts the judge receives `contents`; **new** `test_identifiers_without_text_are_unavailable` | The old assertion compared against `items` — i.e. it asserted the bug |
| `tests/evaluation/test_groundedness_judge.py` | `_target()` supplies `contents` | Same reason |
| `tests/release/test_groundedness_satisfiable.py` | Invoker reports `context_contents`; **new** test asserts the judge prompt contains the text and not `doc-1`/`doc-2`; **new** test asserts an ids-only agent blocks with `.unmeasured:groundedness` | Release-level regression guards for the whole defect |

### 3.1 Why existing tests had to change (and why that is not weakening them)

Eight tests failed the moment the fix landed, and that failure was the intended signal — every one
of them had been asserting behaviour that depended on grading identifiers:

* `test_evaluation_layer.py` — its `ContextSource` put *prose* in `items`, and
  `test_groundedness_uses_judge` asserted `context == items`. The fixture now separates the two
  fields and the assertion follows the judge's real input (`contents`).
* `test_groundedness_judge.py::_target` — context was `items=("doc-1",)`. Now also carries text.
* `test_groundedness_satisfiable.py` — the stub invoker reported ids only, so groundedness became
  `UNAVAILABLE` and the barrier correctly refused the release. The invoker now reports text, which
  is what a real agent integration must do.

No assertion was relaxed: the changed tests assert *more* than before (the judge's input is now
pinned to text), and three new tests were added that fail on the old behaviour.

---

## 4. Verification

### 4.1 Before / after, same harness

**Before** (recorded in `production_readiness_audit.md` §2.2):

```
<<<CONTEXT>>>
- doc-1
- doc-2
<<<END CONTEXT>>>
```

**After** (production `EvaluationPlanExecutor`, real HTTP judge, in-memory SQLite):

```
OUTCOME: allowed | barrier: True
--- JUDGE CONTEXT (after fix) ---
<<<CONTEXT>>>
- 4 is the sum of 2 and 2.
- 6 is the sum of 3 and 3.
<<<END CONTEXT>>>
groundedness scores: {0.9}
```

The score `0.9` is the judge's reply; the context it graded is the retrieved text. Resource ids
(`doc-1`) survive in `ContextSource.items`, so retrieval recall is untouched.

**Fail-closed proof** (new test `test_an_agent_that_reports_only_identifiers_blocks_the_release`):
an invoker that reports `context_resources` with **no** `context_contents` produces no judge calls
at all, and the release is refused with
`evaluation:v2:ds-1.unmeasured:groundedness`, with zero policy decisions created.

### 4.2 Commands actually run

| Command | Result |
| --- | --- |
| `python -m pytest tests/evaluation tests/release -q` | **285 passed**, exit 0 |
| `python -m pytest tests/evaluation/test_target_builder.py tests/release/test_groundedness_satisfiable.py -q` | **47 passed**, exit 0 |
| `python -m pytest tests/orchestration -q` | **64 passed**, exit 0 |
| `python -m pytest -q` (whole suite) | **1366 passed, 53 skipped**, exit 0 (176 s) |
| `DATABASE_URL=… python -m pytest tests/integration/test_postgres_release_deployment.py tests/integration/test_postgres_migration_bootstrap.py -q` | **17 passed**, exit 0 |

Suite size moved 1360 → **1366**: exactly the six new tests (3 mapping, 1 evaluator, 2 release).
No test was skipped or deleted.

### 4.3 Honest note: one transient failure observed

On the first `tests/orchestration` run after the change,
`test_the_application_lifespan_starts_the_trigger` failed once. It waits 10 s
(`test_change_trigger.py:453`) for a background thread to complete a full evaluation, so it is
load-sensitive. It passed in isolation and in **three consecutive** full-module runs afterwards
(64 passed each). The test was not modified, and the behaviour it exercises — a trigger built with
no engine configuration — is identical before and after this change (`evaluators_from_environment()`
with no `AI_EVAL_*` settings yields the same five default evaluators the constructor used to
produce). Recorded as a load-sensitive flake, not a regression.

---

## 5. Deployment impact (read before enabling)

1. **A producer that emits only `resource_id` will now block.** A plan requiring `groundedness`
   will fail the completion barrier with `<component>.unmeasured:groundedness`. That is the point,
   but it is a behaviour change on the release path.
2. **Rollout order:** teach the agent integration to populate `context_contents` (or emit
   `content` on the `context_assembled` resources) **first**, verify one execution produces a
   groundedness `success` row, and only then rely on groundedness requirements. Until then,
   consider dropping the requirement or accepting the block.
3. **Historical runs cannot be re-graded.** Events ingested before this change carry no content, so
   re-evaluating them would produce `UNAVAILABLE`. New evaluations of old versions are unaffected
   (the events are emitted per run).
4. **Payload size:** retrieved text now travels inside the `context_assembled` payload. The judge
   bounds what it sends (20 items / 6 000 characters), but the event and the JSON column do not —
   a deployment with large chunks should truncate at the producer.

---

## 6. What this does NOT fix

The audit's second blocker and its High findings remain open, by design — this task was scoped to
C-1 only:

| Finding | Still open | Why it matters |
| --- | --- | --- |
| **C-2** — no measured score gates a release | **Closed afterwards** — see §8 | `PolicyRules.metric_thresholds` now blocks on a measured mean, and a deployment can enable it without editing Python. |
| **H-1** — judge reliability unmeasured | Yes | The contract is tested; agreement with humans, stability, and Arabic behaviour are not. |
| **H-2** — one success masks N failures | Yes | Per-row aggregation unchanged. |
| **H-4** — no judge provenance | Yes | Model name / prompt digest / raw reply are still not persisted. |
| M-1 … M-6, L-1 … L-6 | Yes | Unchanged. |

The natural next task remains the one the audit named: per-metric thresholds in `PolicyRules`, now
that the groundedness number is about something real. Gating before this fix would have made a
meaningless number load-bearing; gating after it is a genuine safety improvement. That follow-up
has since been implemented — see §8.

---

## 7. Git safety

No commit, no push, no reset, no branch switch. No schema migration, no dependency change, no CI
change. Files touched by this fix are listed in §3; every other modification in the working tree
(161 changed paths before this task) predates it and is untouched.

`production_readiness_audit.md` remains the authoritative statement of what is still missing.

## 8. Follow-up — C-2 closed (per-metric thresholds)

C-1 made the groundedness number mean something. C-2 makes a number that fails its bar *stop a
release*. Both halves are needed: gating first would have made a meaningless score load-bearing.

### 8.1 The rule

`PolicyRules.metric_thresholds: dict[str, float]` (bounded to `[0, 1]`, bumped to policy version
`1.1.0`) is evaluated as rule 7 of `evaluate_release_policy`, after evidence validation and pass-rate
regression and before the human-review fallback:

* the mean is taken over rows whose status is `success` **and** that carry a numeric value — an
  `unavailable` or `error` row is never averaged into a pass;
* a metric named by a threshold that nothing measured is `blocked`
  (`metric_threshold_not_measured`), because a declared-but-unenforced threshold would *weaken* the
  gate it was meant to tighten;
* a below-threshold mean is `blocked` (`metric_below_threshold`) with the mean, the row counts and
  the bar in the reason, and `metric.threshold:<name>` in `missing_requirements`;
* `ReleaseEvaluationService` derives the measurements from persisted `EvaluationResult` rows of the
  candidate's runs (`_metric_measurements_for_version`), so a threshold can only be satisfied by
  evidence the execution actually produced;
* the observed threshold values are recorded on the `PolicyDecision` whether the release is allowed
  or blocked, so a *met* threshold is as auditable as a missed one.

### 8.2 Enabling it without editing Python

A gate that only exists in a test is not a gate, but a threshold the platform invents is not a
product decision either. The ruleset therefore stays unthresholded unless a deployment asks for
thresholds, and it can ask via the environment:

```bash
AI_EVAL_POLICY_METRIC_THRESHOLDS="groundedness=0.7,semantic_similarity=0.85"
AI_EVAL_POLICY_VERSION="2026.11.0"   # optional; defaults to 1.2.0
```

`DEFAULT_RULES` is `rules_from_environment()` resolved once at import, so the planning default,
the trigger's default and the service's default all carry the same version — a plan pinned to a
different version than the service's ruleset is refused before execution. A malformed spec raises
at startup rather than silently dropping a threshold.

### 8.3 Unchanged when unconfigured

With neither variable set, `DEFAULT_RULES` is the previous ruleset — same version (`1.1.0`), same
content hash, same decisions. The thresholds are an explicit operator decision, which is why the
default map is empty rather than populated with numbers this project has no evidence for.

### 8.4 Verification

| Command | Result |
| --- | --- |
| `python -m pytest tests/policy tests/release/test_metric_thresholds.py -q` | **32 passed**, exit 0 |
| `python -m pytest tests/release tests/planning tests/policy tests/orchestration -q` | **356 passed**, exit 0 |
| `python -m pytest tests/policy -q` (after adding the import-time check) | **18 passed**, exit 0 |
| `python -m pytest -q` (whole suite) | see the run recorded in the change that introduced the rule: **1381 passed, 53 skipped** |

New tests (`tests/policy/test_metric_threshold_config.py`) cover parsing, empty-spec behaviour,
malformed specs, versioning, the content hash, a fresh process whose planning default agrees with
its ruleset, and the rule blocking/allowing a measured score.
