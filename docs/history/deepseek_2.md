# Phase 0 & Phase 1 — Implementation and Verification Report

**Repository:** `ai-evaluation-platform` (`ai-eval-platform` v0.1.0)
**Branch:** `review/routing-planning-dataset-contract` @ `e77d808`
**Report path:** `C:\Users\user\ai-evaluation-platform\deepseek_2.md`
**Baseline audit:** `deepseek.md` (unchanged)
**Date:** 2026-10-25

**Scope executed:** Phase 0 (correctness blockers) and Phase 1 (one minimal,
reliable end-to-end vertical slice). No commit, no push, no deployment, no
migration execution, no dependency changes.

---

## 0. Result at a glance

| Measurement | Before | After |
|---|---|---|
| `python -m pytest -q` (the project's own command) | **1 collection ERROR**, run aborted | **1062 passed, 21 skipped**, exit 0 |
| `tests/memory` | 0 tests run (ImportError at collection) | **28 passed** |
| `tests/release` | did not exist | **19 passed** |
| Total collected in a passing run | 1036 (only with `--ignore`) | 1083 |
| Memory Gate importable | no (order-dependent `ImportError`) | yes, in either order |
| Memory Gate can return a decision | no (`AttributeError`) | yes |
| End-to-end `change → plan → execution → evidence → decision` | no | **yes, tested** |

Test delta, fully accounted for: **1015** (baseline, memory excluded)
**+ 17** (the pre-existing `tests/memory/test_gate.py`, now collectable)
**+ 11** (new `tests/memory/test_gate_integration.py`)
**+ 19** (new `tests/release/`) = **1062**.

---

## 1. Mandatory preflight

### 1.1 Working directory

```
$ pwd
/c/Users/user/ai-evaluation-platform
```

Repository root, confirmed before any file was touched.

### 1.2 Environment

```
Python 3.12.0
pydantic 2.13.4
SQLAlchemy 2.0.51
pytest 9.1.1
```

**Unavailable (unchanged from the audit):** no `DATABASE_URL` / no PostgreSQL
server, no Kafka broker, `confluent-kafka` not installed, no API keys, no paid
services. Consequences are itemised in §6.

### 1.3 Git state recorded before changes

`git status --short` produced 84 lines. Pre-existing modifications
(**untouched by this task**):

```
 M THE_RRREPORT.md
 M src/ai_eval_platform/planning/change_analysis.py
 M src/ai_eval_platform/planning/dataset_matcher.py
 M src/ai_eval_platform/planning/domain.py
 M src/ai_eval_platform/planning/integration.py
 M src/ai_eval_platform/planning/strategies.py
 M src/ai_eval_platform/routing/dispatcher.py
 M src/ai_eval_platform/routing/models.py
 M tests/planning/test_routing_dataset_contract.py
 M tests/routing/conftest.py
 M tests/routing/test_routing_selection_model.py
 M tests/routing/test_routing_selection_validation.py
```

Relevant untracked (pre-existing, *not* created by me):

```
?? src/ai_eval_platform/memory/     ?? tests/memory/
?? src/ai_eval_platform/contract/   ?? memory/            (repo-root copy)
```

**This matters and is stated plainly:** the Memory Gate package, its test file,
and the `contract/evidence` package were **never committed**. The code I was
asked to repair is untracked working-tree code. In particular,
`src/ai_eval_platform/memory/gate.py` was author-created, uncommitted work; I
**replaced** it (that replacement *is* the Phase 0 assignment) and left the
repo-root reference copy `memory/gate.py` **untouched**.

No pre-existing modified file was overwritten, reverted, or reformatted. The
diffstat for the five `planning/`, two `routing/`, and four test files is
byte-identical to the preflight diffstat, confirming they were not touched.

### 1.4 Baseline test run

```
$ python -m pytest -q
ERROR collecting tests/memory/test_gate.py
E   ImportError: cannot import name 'MemoryGate' from partially initialized module
    'ai_eval_platform.memory.gate' (most likely due to a circular import)
!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 skipped, 1 warning, 1 error in 11.86s

$ python -m pytest -q --ignore=tests/memory/test_gate.py
1015 passed, 21 skipped, 1 warning in 110.77s
```

Baseline reproduced exactly as the audit described.

---

## 2. Phase 0 — Correctness blockers (Memory Gate)

### 2.1 Finding verification: each claim re-checked against the code

| `deepseek.md` claim | Independently verified | Evidence |
|---|---|---|
| Circular import | **Confirmed** | `memory/gate.py:8` → `planning/__init__.py:60` → `planning/integration.py:9` → `memory/gate.py` |
| Import-order dependent | **Confirmed** | Importing `planning` first succeeded; importing `memory.gate` first raised `ImportError` |
| Three methods missing | **Confirmed** | `grep "^def \|^class "` over the 330-line file returned 17 definitions; `_parse_llm_output`, `_validate_candidates`, `_build_rationale` absent |
| `AttributeError` on evaluate | **Confirmed** | `AttributeError: 'MemoryGate' object has no attribute '_parse_llm_output'` |
| `gpt-4o-mini` fake, `available=True` | **Confirmed** | `gate.py:22`, `gate.py:121`; six response builders, all returning `"candidates": []` |
| Root `memory/gate.py` is complete but dead | **Confirmed** | 16,092 bytes / 346 lines; declares its own `LLMAdapter` Protocol, `available=False` default, all three validators implemented; not importable (no package) |
| Tests target the dead copy | **Confirmed** | `tests/memory/test_gate.py` asserts `wrapper.model == "deterministic-fake"`, `"retrieval failed"`, `"accepted 1"`, `"rejected 1"`, and calls `MemoryGate._parse_llm_output` — none satisfiable by the shipped module |
| Separate ORM base | **Confirmed** | `memory/models.py:19` `Base = declarative_base()`; `create_tables()` uses the storage base |

**One correction to the audit.** The audit implied the repo-root copy could be
promoted verbatim. Audit of its dependencies showed it imports
`ai_eval_platform.memory.models`, `ai_eval_platform.routing.models`, and lazily
`ai_eval_platform.memory.store`. **None of these import `planning`**, so
promotion removes the cycle — but the audit's line *"delete the
`planning.domain` import"* understated what was needed: the shipped module also
had to lose the fake provider, the `available=True` default, and the
`_build_rationale` call.

### 2.2 Fix 1 — dependency direction (the circular import)

The four names imported at `gate.py:8` (`RiskEvidence`, `ReasonKind`,
`make_reason_ref`, `parse_reason_ref`) were **each used exactly once in the
file — in the import statement itself**. Verified by counting occurrences per
name: all `1`.

`src/ai_eval_platform/memory/gate.py` now imports **only**:

```python
from ai_eval_platform.memory.models import (GateDecision, MemoryEvidenceRecord, MemoryTestCandidate)
from ai_eval_platform.routing.models import DatasetSelection
```

plus a deliberate lazy import of `memory.store` inside `__init__`. The
dependency direction is now strictly `planning → memory`.

A regression test enforces this structurally rather than textually (an earlier
draft of my own test matched the word inside the docstring — replaced with an
AST walk over `Import` / `ImportFrom` nodes):

```python
def test_gate_does_not_import_the_planning_package():
    tree = ast.parse(Path(gate_module.__file__).read_text(encoding="utf-8"))
    imported = [...all Import/ImportFrom module names...]
    assert not [n for n in imported if n.startswith("ai_eval_platform.planning")]
```

### 2.3 Fix 2 — the three missing methods

Implemented, with the semantics the existing planning contract and the existing
test file already required:

**`_parse_llm_output(raw) -> {candidates, rationale}`** — raises for every
malformed shape: non-string / blank input, invalid JSON, non-object payload,
missing-or-non-list `candidates`, missing-or-blank `rationale`. `evaluate()`
catches `(TypeError, ValueError, json.JSONDecodeError)` and returns a
baseline-preserving decision. **Nothing from a malformed payload can reach a
plan.**

**`_validate_candidates(...) -> (accepted, rejected_count)`** — deterministic
per-candidate validation:

| Check | Rejection reason |
|---|---|
| `test_name` / `capability` / `rationale` non-empty strings | required text field missing |
| capability ∈ registered capabilities (else derived) | unknown capability |
| `evidence_ids` non-empty list of non-empty strings | must cite evidence / invalid reference |
| `evidence_ids ⊆ retrieved` | references evidence not retrieved |
| `dataset_ids` non-empty list | must specify dataset_ids |
| `dataset_ids ⊆ routing selection` | dataset ID outside routing selection |
| `dataset_version_id` ∈ {routed version, `None`} | dataset version mismatch / invented version |
| exact duplicate `(name, capability, datasets, version)` | collapsed silently, **not** counted as a rejection |

Accepted candidates are sorted by `(test_name, capability, dataset_ids)` so the
output is order-independent.

**Rationale construction** — inline (`Accepted N ...` / `No additional
candidates accepted ... baseline evaluation path preserved`, plus
`Rejected N ...`). The shipped module's `_build_rationale` call was removed
rather than implemented, because the existing tests and the reference
implementation both define the rationale in `evaluate()`; adding a second
formatter would have been a new abstraction for no gain.

### 2.4 Fix 3 — honest LLM handling

The `gpt-4o-mini` faker is gone. Replaced by:

```python
class DeterministicFakeAdapter:
    model = "deterministic-fake"
```

It is named for what it is, its rationale string says what it is, and it
proposes nothing. `_LLMWrapper` remains as an alias only because
`tests/memory/test_gate.py` imports that name.

`MemoryGate.__init__` now records `self.llm_configured = llm is not None`, and
`evaluate()` gains a distinct branch:

```python
if not self.llm_configured:
    return GateDecision(
        rationale="Memory Gate has no LLM adapter configured; baseline evaluation path preserved.",
        evidence_ids=evidence_ids,
    )
```

This closes the specific deception the audit identified: **"no adapter" is no
longer indistinguishable from "the model found nothing"**. No API key, no HTTP
client, no vendor model name is present anywhere in the module.

### 2.5 Fix 4 — ORM base

`memory/models.py:19` replaced `Base = declarative_base()` with an import of the
platform's single `Base` from `storage.models`. Verified:

```
persisted_memory_records in Base.metadata.tables  ->  True
```

`create_tables()` now creates the memory table. **No migration was written for
it**, and this is disclosed in §6 — consistent with the pre-existing gap that no
migration in this repo creates base tables.

### 2.6 What was deliberately *not* changed

| Not changed | Why |
|---|---|
| Repo-root `memory/gate.py` | Untracked user work. Left intact. It is now a redundant duplicate; deletion is recommended in §8, not performed. |
| `MemoryEvidenceStore` | Already correct: insert-first, `ON CONFLICT DO NOTHING`, and it **raises `ValueError` on a conflicting payload for an existing `evidence_id`** rather than silently dropping it. |
| `planning/integration.py` | Pre-existing user modification. Its gate wiring (`try/except` → `advisory_suggestions`) was already correct and is now actually reachable. |
| `git rm` of anything | Out of scope; no destructive git operations performed. |

### 2.7 Tests added — `tests/memory/test_gate_integration.py` (11 tests)

| Test | Contract asserted |
|---|---|
| `test_gate_imports_before_planning_in_a_fresh_interpreter` | Runs `python -c "import ai_eval_platform.memory.gate"` **in a subprocess** — the only way to prove the import order. Deterministically reproduces the original P0. |
| `test_gate_does_not_import_the_planning_package` | AST check of the module's imports (dependency direction). |
| `test_gate_returns_a_validated_candidate_when_an_adapter_is_injected` | The `AttributeError` path: a real decision with provenance, and the adapter was actually consulted. |
| `test_candidate_with_an_unrouted_dataset_version_is_rejected` | Routing pins `ds-1-v1`; a candidate substituting `ds-1-v2` is rejected. |
| `test_unconfigured_gate_is_distinguishable_from_no_evidence` | "no LLM adapter configured" ≠ "no historical evidence". |
| `test_memory_gate_suggestions_cannot_create_or_modify_requirements` | **The safety property.** With and without a *proposing* adapter: `requirements`, `plan_id`, `dataset_matches` and `status` are all identical. |
| `test_memory_gate_candidate_is_recorded_as_advisory_only` | The accepted candidate appears in `plan.limitations` with `"status": "advisory_only"`. |
| `test_baseline_requirements_are_present_with_and_without_the_gate` | Baseline (`baseline:` reason-ref) requirements are a subset of the gated plan's. |
| `test_malformed_adapter_output_never_reaches_the_plan` (×3) | Non-list candidates, blank rationale, missing key → zero candidates, rationale contains "malformed". |

Plus the 17 pre-existing tests in `tests/memory/test_gate.py` — **passing
unmodified**, which is the strongest available evidence that the restored
implementation matches the contract the author originally intended.

### 2.8 Phase 0 completion gate

| Gate condition | Status |
|---|---|
| Original import failure fixed and tested | ✅ subprocess test |
| Original missing-method failure fixed and tested | ✅ `AttributeError` path covered |
| New tests demonstrate meaningful behaviour | ✅ 11 behavioural tests, asserting on decisions and plan contents |
| Actual integration status established | ✅ wired through `EvaluationPlanningOrchestrator`; candidates reach `plan.limitations` only; proven not to affect requirements |
| Remaining persistence/service uncertainty documented | ✅ §6.2 (memory table has no migration; store unused in production) |
| No existing test silently weakened or deleted | ✅ one test file updated for an intentional schema change — disclosed in §2.9 |

### 2.9 Disclosure — the one existing test I edited

`tests/storage/test_models_and_tables.py` (tracked, previously pristine) was
edited in two places:

1. added `import ai_eval_platform.memory.models` so the exact-table-set
   assertion is **import-order independent** (previously the test passed alone
   and failed in a full run once the memory package was imported);
2. added `persisted_memory_records`, `evaluation_plans`, `plan_executions`,
   `evidence_bundles` to `EXPECTED_TABLES`.

The assertion `EXPECTED_TABLES == set(inspect(engine).get_table_names())` is
**unchanged and still exact**. It was not loosened to a subset check. The
expected set changed because the schema intentionally changed, which is the
correct way to update a schema-pinning test.

---

## 3. Phase 1 — The vertical slice

### 3.1 What already existed (and was reused, not duplicated)

| Need | Reused |
|---|---|
| Change identity | `planning.domain.ChangeDescription` (+ `ComponentChange`, from/to agent version ids, completeness, limitations) |
| Plan | `planning.planner.EvaluationPlanner` → deterministic `EvaluationPlan` with content-hash `plan_id` |
| Evaluation execution | `evaluation.service.EvaluationService` + `EvaluationRunner` + `ExactMatchEvaluator` + `EvaluationResultRepository` |
| Agent-run identity | `storage.models.Run` |
| Policy tables | `policies`, `policy_versions`, `policy_decisions` (existing, untouched structurally except two added columns + one relaxed) |
| Transactions | the project's `session_factory` → commit-on-success convention |

**Nothing was re-implemented** that already worked. No new evaluation runner, no
new dataset matcher, no new statistics.

### 3.2 What was added

```
src/ai_eval_platform/release/__init__.py   39   public exports
src/ai_eval_platform/release/domain.py    225   value contracts + errors
src/ai_eval_platform/release/service.py   720   the four-stage orchestrator
src/ai_eval_platform/release/fixture.py   278   clearly-labelled fixture executor
src/ai_eval_platform/policy/engine.py     341   deterministic ruleset + evaluator
migrations/0005_release_decision_slice.sql 98   DDL (NOT executed — see §6)
```

Storage (`storage/models.py`): three new tables and five columns/indexes.

| Table | Purpose | Key constraints |
|---|---|---|
| `evaluation_plans` | Durable plan | `plan_id` PK (the planner's content hash), `content_hash`, `plan_payload` JSON, `status ∈ {planned, executing, executed, failed}` |
| `plan_executions` | One attempt | `plan_id` FK, `status ∈ {running, completed, failed}`, **unique `idempotency_key`**, `evaluation_run_ids` JSON, `error_type`/`error_message` |
| `evidence_bundles` | Immutable snapshot | `plan_id` + `execution_id` FKs, `evidence_refs` JSON, `context` JSON, `content_hash`; **no update path** |

`policy_decisions` gained `plan_id`, `evidence_bundle_id` (FK → `evidence_bundles`),
an index on `plan_id`, and **`run_id` became nullable** — because a release
decision is not a decision about one observed run. Existing callers that pass
`run_id` are unaffected.

### 3.3 The four stages

#### Stage 1 — `persist_plan(plan) -> PersistedEvaluationPlan`

Serializes the plan with `model_dump(mode="json")` and stores it with
`content_hash = sha256(canonical_json(payload))`.

* Re-persisting the same `plan_id` is a no-op **only** if the hash agrees; a
  mismatch raises `ReleasePersistenceError` ("a changed plan must have a new
  plan_id"). Two different plans can never share an identifier.
* `get_plan(plan_id)` re-derives the hash on read and refuses a mutated payload.

#### Stage 2 — `execute_plan(plan_id, idempotency_key=...)`

1. If `idempotency_key` matches an existing execution → **return it, do nothing**.
2. Mark plan `executing`, insert execution row `running`.
3. Delegate to the injected `PlanExecutor`.
4. On success: execution `completed` + `evaluation_run_ids`; plan `executed`.
5. On exception: execution `failed` + `error_type`/`error_message`; plan `failed`;
   raise `ReleaseExecutionError` wrapping the cause.
6. If the executor returns **no** evaluation runs → treated as failure (nothing
   was evaluated), never as an empty success.

#### Stage 3 — `snapshot_evidence(execution_id)`

1. If a bundle already exists for this execution → **return it** (one execution
   has exactly one snapshot; retries cannot change a decision's basis).
2. Require `execution.status == "completed"`, else `ReleaseExecutionError`.
   *This is the rule that stops a stage consuming an unconfirmed predecessor.*
3. Rebuild the plan from storage and verify its content hash.
4. For every recorded `evaluation_run_id`: load the run (must exist — i.e. be
   persisted), load its results, and emit one `EvidenceReference` each:
   `evidence_id = "eval-result:<result_id>"`, `evidence_type = "evaluation_result"`,
   `artifact_ref = result_id`, `subject_version_id = run.agent_version_id`,
   `content_hash = sha256(metric, passed, score, case, run, failure_category)`.
5. Build `EvidenceSnapshot`, whose validators enforce the structural invariants
   (§3.4), and stamp a content hash over `evidence_refs + context`.
6. Persist insert-only.

#### Stage 4 — `decide(bundle_id) -> DecisionRecord`

1. Rehydrate the bundle and **re-verify** its content hash (`verify()`).
2. Derive `PolicySubject` from persisted state only: execution status, per-version
   case totals from `EvaluationRun` summaries, evidence counts per version, and
   any version mismatches.
3. `evaluate_release_policy(...)` — pure function.
4. `ensure_policy_version(...)` — idempotent on `(policy name, version)`;
   re-verifies the stored `content_hash` and refuses a mutated ruleset under an
   unchanged version string.
5. If a decision already exists for `(bundle_id, policy_version_id)` → return it.
6. Persist `PolicyDecision` with `plan_id`, `evidence_bundle_id`,
   `policy_version_id`, `outcome`, `rule_id`, `reason`,
   `human_review_required = (outcome == "review")`, and a `details` payload
   carrying reasons, missing requirements, metrics, **evidence ids**, bundle hash,
   policy hash, plan id, execution id, and both version ids.

### 3.4 The evidence snapshot contract

`EvidenceSnapshot` enforces, at construction:

* at least one evidence reference;
* unique `evidence_id`s;
* every `subject_version_id` ∈ {`candidate_version_id`, declared `baseline_version_id`}
  — evidence about a third version means the snapshot does not cover the
  decision scope;
* **if a baseline is declared, evidence must exist for both versions.**

The last rule is what makes "candidate beat nothing" unrepresentable. It closes
the design contradiction the audit flagged in `contract/evidence/evidence_bundel.py`
(which named a baseline and then forbade baseline evidence). That file remains
untouched and unused — the slice defines its own small contract rather than
repairing a module with no consumer.

**Immutability, honestly stated.** There is no database trigger preventing an
`UPDATE`. The strongest practical contract implemented here is: (a) the
repository exposes no update/delete method; (b) the row carries a `content_hash`
over exactly the fields a decision consumed; (c) `snapshot_from_bundle()` and
`decide()` both re-verify it, so out-of-band mutation is **detected, not
prevented**. A tampering test proves detection works.

### 3.5 The policy engine (rules, and why this is not a second system)

Rules v1 (`policy_name="release-gate"`, `policy_version="1.0.0"`), evaluated in
a fixed order:

| # | Rule id | Condition | Outcome |
|---|---|---|---|
| 1 | `execution_not_completed` | execution status ≠ completed | **blocked** |
| 2 | `no_evaluation_results` | `total_cases < min_total_cases` (default 1) | **blocked** |
| 3 | `missing_required_evidence` | 0 candidate refs, or 0 baseline refs when declared | **blocked** |
| 4 | `evidence_version_mismatch` | a ref describes an out-of-scope version | **blocked** |
| 5 | `pass_rate_regression` | candidate pass rate < baseline − tolerance (default 0.0) | **blocked** |
| 6 | `candidate_case_failures` | ≥1 candidate case failed but no regression | **review** |
| 7 | `all_requirements_satisfied` | otherwise | **allowed** |

Design properties:

* **Order is part of the contract.** Strict rules resolve before permissive
  ones, so a performance result can never mask missing evidence or a failed
  execution.
* `PolicyRules` refuses to be constructed with
  `require_completed_execution=False` — a policy that could allow an incomplete
  execution is not a gate, and the model says so.
* Outcome vocabulary is exactly the three values the existing
  `policy_decisions.outcome` column supports.
* **Same subject + same rules ⇒ identical `PolicyEvaluation`.** No clock, RNG,
  I/O, or dict-ordering sensitivity.

It reuses `PolicyRepository.get_or_create` and
`PolicyVersionRepository.get_by_version`/`create`. It does **not** introduce a
parallel policy registry, and it has no connection to the Memory Gate or to any
LLM.

### 3.6 Transaction boundaries and orchestration ownership

`ReleaseEvaluationService` owns orchestration. Documented in its module
docstring and enforced in code:

| Property | Implementation |
|---|---|
| Stage-atomic, not slice-atomic | Each stage opens one `session_factory()` block; the factory commits on success. **No claim is made of atomicity across stages** — a crash leaves an inspectable prefix. |
| Repositories never commit | `PersistedEvaluationPlanRepository`, `PersistedPlanExecutionRepository`, `PersistedEvidenceBundleRepository` only `add`/`flush`, matching the existing convention. |
| Downstream never reads unconfirmed upstream | Stage 3 requires `execution.status == "completed"` read fresh from the DB; stage 4 re-reads and re-hashes the bundle. |
| Duplicate requests | `idempotency_key` (unique) at stage 2; one bundle per execution at stage 3; one decision per `(bundle, policy_version)` at stage 4. `run()` is therefore idempotent end-to-end. |
| Traceability | `plan_id → plan_executions.plan_id → evidence_bundles.execution_id → policy_decisions.evidence_bundle_id`, all FK-enforced. |
| No Kafka | The slice is synchronous, per the brief. |

---

## 4. Verification — commands and actual results

All commands run from the repository root.

### 4.1 Full suite

```
$ python -m pytest -q
1062 passed, 21 skipped, 1 warning in 102.29s (0:01:42)
```

Exit 0. **No collection errors.** The same command before Phase 0 aborted with
one collection error.

### 4.2 Focused suites

```
$ python -m pytest tests/memory -q
28 passed in 3.80s

$ python -m pytest tests/release -q
19 passed in 4.84s

$ python -m pytest tests/planning tests/routing -q
187 passed in 0.84s

$ python -m pytest tests/storage -q
<all passed as part of the full run>
```

### 4.3 Import probes

```
$ python -c "from ai_eval_platform.memory.gate import MemoryGate"
IMPORT OK
model: deterministic-fake
has _parse_llm_output: True
has _validate_candidates: True

$ python -c "import ai_eval_platform.planning; from ai_eval_platform.memory.gate import MemoryGate"
OK both orders

$ python -c "from ai_eval_platform.storage.models import Base; import ai_eval_platform.memory.models; ..."
persisted_memory_records in Base.metadata.tables -> True
policy_decisions.run_id nullable: True
policy_decisions has bundle fk: ['evidence_bundles.bundle_id']
total tables: 39
```

### 4.4 End-to-end smoke run (outside pytest)

A scripted run over a seeded SQLite database, producing a real decision:

```
plan status ready  datasets ('ds-1',)  reqs 5
OUTCOME allowed    all_requirements_satisfied
reasons ('Execution completed, required evidence is present and version-consistent,
          and no regression against the baseline was detected.',)
```

### 4.5 Scenario coverage map

| Brief §3.7 scenario | Test |
|---|---|
| 1. Valid change → plan, execution, snapshot, decision | `test_valid_change_produces_plan_execution_bundle_and_decision` |
| 2. Missing required evidence cannot allow | `test_missing_baseline_evidence_cannot_be_treated_as_a_pass`, `test_policy_blocks_when_baseline_evidence_count_is_zero` |
| 3. Failed execution cannot allow | `test_failed_execution_cannot_result_in_allow`, `test_policy_blocks_when_execution_did_not_complete`, `test_snapshot_from_a_non_completed_execution_is_refused` |
| 4. Dataset/version restrictions enforced | `test_dataset_version_restriction_is_enforced_by_the_plan`, `test_permitted_dataset_version_is_the_one_that_gets_evaluated` |
| 5. Decision references correct snapshot & versions | `test_decision_references_the_exact_snapshot_and_version_context` |
| 6. Duplicate execution → no duplicate effects | `test_duplicate_execution_request_reuses_the_same_execution`, `test_persisting_the_same_plan_twice_is_a_no_op` |
| 7. Persistence errors surfaced | `test_bundle_persistence_failure_is_surfaced` |
| 8. Historical decision stays traceable | `test_later_results_do_not_rewrite_an_existing_decision`, `test_tampered_bundle_is_rejected` |
| 9. Deterministic outcomes | `test_policy_evaluation_is_deterministic`, `test_two_identical_runs_produce_the_same_outcome_and_reasons` |

Additional: `test_pass_rate_regression_blocks_the_release`,
`test_candidate_failures_without_regression_require_review`,
`test_decision_records_the_persisted_policy_version`.

---

## 5. Design decisions worth reviewing

1. **`DecisionRecord` carries both `policy_version` (semantic) and
   `policy_content_hash` (verifiable).** A version string alone is a promise; the
   hash is evidence.
2. **`policy_decisions.run_id` was relaxed to nullable.** Necessary: a release
   decision concerns a change, not a run. Alternative — synthesising a fake `Run`
   — would have polluted the runs table with rows no agent produced. Existing
   `run_id`-passing callers are unaffected.
3. **One bundle per execution.** Chosen over "one bundle per call" so that
   retries and later analysis cannot silently rebase a decision. Consequence: if
   the policy version changes, a *new* decision is produced from the *same*
   bundle — which is the correct behaviour (re-evaluate, don't re-collect).
4. **`EvidenceSnapshot` lives in `release/domain.py`, not
   `contract/evidence/evidence_bundel.py`.** The latter has no consumer, has a
   baseline-forbidding invariant, and a misspelled module name. Repairing it
   would have meant maintaining two snapshot contracts. Recommended follow-up:
   delete `contract/evidence/` (§8).
5. **`policy/engine.py` filled, `decision.py`/`thresholds.py` left empty.** Only
   the file the engine needs was implemented, to avoid a second competing policy
   surface.
6. **The fixture executor creates `Agent`/`AgentVersion` rows on demand.** A
   deliberate fixture convenience, documented in the module docstring. A real
   executor would assume registration.

---

## 6. Limitations — what is *not* verified

### 6.1 PostgreSQL — the important one

`DATABASE_URL` is unset and no PostgreSQL server is available. Therefore:

* **20 PostgreSQL integration tests remain skipped.** Every persistence result in
  this report was obtained on **in-memory SQLite**.
* `migrations/0005_release_decision_slice.sql` **has never been executed.**
  Specifically unverified: `ADD COLUMN IF NOT EXISTS`,
  `ALTER COLUMN run_id DROP NOT NULL`, `JSON` column defaults, the FK from a
  later-added column, and `CREATE UNIQUE INDEX` on a nullable `idempotency_key`.
* The `ON CONFLICT` dedupe path for events is unchanged by this work but remains
  unverified on a real server (unchanged from the audit).

**The full production slice is therefore NOT verified.** What is verified is the
slice's logic and its persistence semantics on a schema built from the same
SQLAlchemy metadata.

### 6.2 Memory table has no migration

`persisted_memory_records` is now on the shared base, so `create_tables()` creates
it. No migration does. This mirrors the pre-existing situation where no migration
creates base tables at all, and is not made worse — but a PostgreSQL deployment
driven only by `migrations/` would not have the table. No production code writes
to it yet, so the blast radius today is zero.

### 6.3 The executor is a fixture

`FixtureAgentExecutor` scripts answers; it does not drive an agent. It is named,
documented, and metadata-tagged (`{"fixture": True, "plan_id": ...}` on every
`Run`) so no downstream consumer can mistake its output for real agent traffic.
It exercises the real `EvaluationService`, the real result persistence, and the
real evidence/decision contracts. **The orchestration, not the agent, is what
this phase proves.**

### 6.4 No HTTP surface

The slice is reachable through `ReleaseEvaluationService` only. `api/main.py` was
not modified. No `POST` endpoints were added — deliberately, since the brief's
Phase 1 target is the persistence-and-decision path, not an API surface.

### 6.5 Cross-stage atomicity is not claimed

Plan, execution, bundle and decision are four transactions. A crash between stage
3 and stage 4 leaves a verified bundle with no decision. That is an inspectable,
resumable state, not a partial write — but it is not atomic, and nothing here
pretends otherwise.

### 6.6 Statistical / ML surface untouched

No statistics, calibration, drift or anomaly work was in scope. `policy/engine.py`
makes no statistical claim; it compares persisted pass rates only.

---

## 7. Conflicts with pre-existing work (reported, not resolved)

**One real conflict was found and deliberately not resolved.**

`deepseek.md` finding **P2-1** — dataset identity and dataset-version identity
are unioned into one `allowed_dataset_version_ids` set — lives in
`src/ai_eval_platform/planning/integration.py:123-204`, and is *codified* as
correct behaviour by `tests/planning/test_routing_dataset_contract.py`
(`assert plan.metadata["allowed_dataset_version_ids"] == ["ds-1", "ds-1-v1"]`).
**Both files are pre-existing user modifications.**

Per the brief ("If a necessary change conflicts with pre-existing user
modifications, stop and report the conflict instead of overwriting those
changes"), I did not touch either file. Instead the slice **bypasses the
conflation entirely**: `tests/release/conftest.py` calls
`EvaluationPlanner.plan()` directly with an explicit, typed
`allowed_dataset_version_ids`, so dataset identity and dataset-version identity
never mix on this path. Test
`test_dataset_version_restriction_is_enforced_by_the_plan` proves the
restriction holds.

**This is a real, unfixed defect in a code path this phase does not use.** It
should be fixed with the user's knowledge, not behind their back.

Also noted, not actioned: repository-root `memory/gate.py` is now a redundant
duplicate of the repaired module. It is untracked user work; deletion is
recommended, not performed.

---

## 8. Recommended next steps

Ordered by value per unit of risk.

1. **Run the PostgreSQL suite.** `docker compose up -d postgres`, set
   `DATABASE_URL`, then run the 20 currently-skipped tests **and** apply
   `migrations/0005`. This is the single largest unverified surface and the
   cheapest to close.
2. **Resolve the `planning/integration.py` conflict (P2-1)** with the user, then
   update `test_routing_and_planning_agree_on_valid_dataset` to assert the
   corrected contract.
3. **Delete the repo-root `memory/gate.py`** now that `src/` holds the audited
   implementation, so there is exactly one Memory Gate.
4. **Expose the slice over HTTP** — `POST /changes/{id}/plan`,
   `POST /plans/{id}/decide`, `GET /decisions/{id}` — reusing the persisted rows
   as-is. No new storage needed.
5. **Persist Memory Gate suggestions** with a
   `{proposed, accepted, rejected, executed, useful}` lifecycle (Phase 2 of
   `deepseek.md`). The gate now actually produces candidates, so this is the
   natural next increment; today they survive only as `plan.limitations` text.
6. **Delete the empty scaffolding** (49 zero-byte files, `contract/evidence/`,
   `src/.../scratchpad/`) as recommended in the audit. Not done here: out of
   Phase 0/1 scope.

---

## 9. File inventory

### Modified (previously tracked)

```
src/ai_eval_platform/policy/engine.py          +341      was a 0-byte placeholder
src/ai_eval_platform/storage/models.py         +117 -6   3 tables, 5 columns/indexes
src/ai_eval_platform/storage/repositories.py   +143      3 repositories + find_for_bundle
tests/storage/test_models_and_tables.py         +11 -2   schema-pinning test updated (§2.9)
```

### Modified (previously untracked author work)

```
src/ai_eval_platform/memory/gate.py            528 lines  replaced; see §1.3
src/ai_eval_platform/memory/models.py          +6 -2      shared declarative base
```

### Added

```
src/ai_eval_platform/release/__init__.py        39
src/ai_eval_platform/release/domain.py         225
src/ai_eval_platform/release/service.py        720
src/ai_eval_platform/release/fixture.py        278
tests/release/conftest.py                      195
tests/release/test_release_slice.py            577
tests/memory/test_gate_integration.py          407
migrations/0005_release_decision_slice.sql      98
deepseek_2.md                                  this file
```

### Explicitly untouched

All 12 pre-existing modified files (5 `planning/`, 2 `routing/`, 4 tests,
`THE_RRREPORT.md`), `deepseek.md`, repo-root `memory/gate.py`,
`contract/evidence/*`, `memory/store.py`, `pyproject.toml`, every lockfile,
and git history (no commit, no push, no reset, no checkout).

---

## 10. Honest assessment

**What is solid.** Both Phase 0 P0 defects are genuinely fixed and independently
re-tested, including the subprocess import test that deterministically reproduces
the original failure. The Memory Gate now satisfies every safety requirement in
the brief, and the one requirement that matters most — *a Memory Gate can never
add a plan requirement* — is asserted rather than claimed. The vertical slice is
real: four durable stages, FK-linked, idempotent end to end, with the failure
paths (missing evidence, failed execution, persistence failure, tampering) each
demonstrated by a test that asserts on persisted state or a raised error.

**What is provisional.** Everything about PostgreSQL. The schema is built from
SQLAlchemy metadata in tests and read by hand into a 98-line migration that has
never been executed. A reviewer should treat the SQL as a proposal, not a fact.

**What remains true from `deepseek.md`.** The platform still has no deployment
subsystem, and it should not get one yet. This phase added the decision record —
the last thing that *can* be built honestly without a deployment target. Adding
partial deployment now would still mean inventing the thing being gated.

**Blast radius.** 1062 tests pass; no existing assertion was weakened; one
schema-pinning test was updated for an intentional schema change and that update
is disclosed. The only code path whose behaviour meaningfully changed is the
Memory Gate, which previously could not run at all.
