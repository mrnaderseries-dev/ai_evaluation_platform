# Deep Architecture & Feasibility Audit

**Repository:** `ai-evaluation-platform` (`ai-eval-platform` v0.1.0)
**Branch audited:** `review/routing-planning-dataset-contract`
**Working tree:** dirty — 12 tracked files modified, many untracked documents/directories (see §2)
**Audit date:** 2026-10-25
**Audit type:** static inspection + executed test runs. **No source, test, config, migration, or git state was modified.** Only this file (`deepseek.md`) was created.

---

## Legend used throughout

Every finding below is tagged with how it was established:

| Tag | Meaning |
|---|---|
| **[RUN]** | Executed on this machine; actual command output quoted. |
| **[STATIC]** | Established by reading source/tests/migrations. Not executed. |
| **[LIMITATION]** | Cannot be verified here (no PostgreSQL, no Kafka broker, no API keys, no external service). |

Severity:
- **P0** — the system as shipped is broken or a headline capability is unreachable.
- **P1** — a claimed capability is absent or cannot function; or a correctness/integrity risk that will surface in production.
- **P2** — real defect or misleading artifact with bounded blast radius.
- **P3** — hygiene, staleness, documentation drift.

---

## 1. Executive Summary

The repository is **substantially further along than a demo, and simultaneously less integrated than its documentation implies.** Two statements are both true:

1. **The core reliability spine is genuinely implemented and well-engineered.** Event envelope → validation → routing → idempotent persistence → observation projection → base signal → evidence record → detectors → statistics → RCA → persisted report → read API. The primitives are careful, defensive, and mostly honestly documented. Statistical code is correct where it exists (Wilson intervals, Mann–Whitney with rank-biserial effect size, bootstrap with a minimum-resample floor, Holm step-down correction, matched-pairs handling). RCA has a real domain contract that *refuses* to claim causality without a confirmed causal validation method. Ingestion has a considered failure taxonomy, a bounded DLQ, retry topics with attempt counters in headers, and offset-commit-after-confirmed-side-effect ordering.

2. **The "decision" half of the platform does not exist, and the historical-memory half is broken in a way that hides itself.** `policy/` and `deployment/` are **empty files**. `EvidenceBundle`/`Collection` are unused type scaffolds — and `Collection` cannot even be imported. The Memory Gate — the single most emphasized capability in the brief — **fails to import at all** (circular import) and, when forced past that, **raises `AttributeError` on every successful LLM call** because three of the methods it calls were never written. Its "LLM" is a canned prompt-substring faker that reports a model name (`gpt-4o-mini`) it never contacts and always returns zero candidates.

Headline numbers:

| Metric | Value | Source |
|---|---|---|
| Python source in `src/` | 187 files, **24,654** lines | [RUN] |
| Test files | 87 | [RUN] |
| Tests passing | **1015** | [RUN] |
| Tests skipped | **21** (20 × no `DATABASE_URL`, 1 × no `confluent-kafka`) | [RUN] |
| Tests erroring at collection | **1 file** (`tests/memory/test_gate.py`) — aborts the default `pytest` run | [RUN] |
| Empty (0-byte) files under `src/` | **28** | [RUN] |
| Empty files in `ml/`, `batch/`, `sdk/`, `producers/`, `configs/` | **18** (14 `.py` + 4 `.yaml`) | [RUN] |
| Empty files in scope (`src/ ml/ batch/ sdk/ producers/ configs/ schemas/ .github/`) | **49** (52 incl. `docker-compose.yml`, `Makefile`, `.env.example`) | [RUN] |

**Verdict in one paragraph.** Continue. The project is worth pursuing and the direction is sound, but it is currently two disconnected halves: a trustworthy *observation-and-analysis* system, and an aspirational *decision-and-memory* system that is either empty or broken. The cheapest path to a genuinely impressive artifact is **not** to add Kafka, LLM providers, or ML — it is to (a) delete or complete the broken scaffolding so the repository stops lying about itself, (b) fix the P0 Memory Gate defects, and (c) build **one** honest end-to-end path from change declaration to an auditable decision record, using the primitives that already work. Details in §13–§16.

---

## 2. Repository and Environment Inspected

### 2.1 Environment [RUN]

```
Python 3.12.0
pydantic 2.13.4
SQLAlchemy 2.0.51
pytest 9.1.1
```

Declared dependencies (`pyproject.toml`): `pydantic`, `SQLAlchemy`, `fastapi`, `psycopg[binary]`, `numpy`, `scipy`; dev: `pytest`, `httpx2`; optional `kafka`: `confluent-kafka`, `PyYAML`.

Not installed here: `confluent-kafka`, `psycopg2`. No `DATABASE_URL` configured. **No PostgreSQL server and no Kafka broker were available**, so every integration test that requires them was skipped, not passed.

### 2.2 Working-tree state [RUN]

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

plus dozens of untracked root-level `.md` documents and two untracked **nested git repositories** (`ai_evaluation_platform/`, `ai_agent_evaluation/`). The audit describes the working tree as it stands, which is what `pytest` runs against.

### 2.3 What was actually read

Source (all of it structurally, these files line-by-line): `storage/models.py`, `storage/repositories.py` (event/repository paths), `storage/postgres.py`, `ingestion/*` (validator, router, handler, delivery classifier, consumer), `monitoring_integration.py`, `run_lifecycle.py`, `analysis/{engine,service,evidence_adapter}.py`, `statistics/{hypothesis,confidence,effect_size,bootstrap,analyzer}.py`, `planning/{domain,planner,dataset_matcher,integration}.py`, `routing/{models,dispatcher}.py`, `memory/{gate,models,store}.py`, `contract/evidence/*`, `root_cause/{service,domain}` (key regions), `api/*`, `monitoring/{orchestration/runner,detectors/strategies/*}`.

Tests: `tests/memory/test_gate.py`, `tests/planning/test_routing_dataset_contract.py`, `tests/routing/conftest.py`, `tests/contract/test_domain_contract.py`, `tests/storage/test_rca_end_to_end.py` (header), `tests/integration/test_postgres_pipeline.py` (skip guards), `tests/storage/conftest.py`.

Infrastructure: all four SQL migrations, `pyproject.toml`, `.github/workflows/*`, and a 0-byte-file sweep across `src/ ml/ batch/ sdk/ producers/ configs/ schemas/ so far.

---

## 3. Current Architecture — Verified Facts

### 3.1 Layering that genuinely exists

```
schemas/events/*            versioned event envelopes (pydantic), 26 EventType values
        │
        ▼
ingestion/event_validator   bytes → typed AIEvent | ValidationFailure (never raises)
ingestion/event_router      EventType → RouteKind → handler; startup-time completeness check
ingestion/handler           per-layer handlers → repository.insert_from_envelope
ingestion/delivery_classifier  error → ACCEPT | RETRY | DLQ
ingestion/retry_policy, retry_publisher, retry_consumer, dlq
        │
        ▼
storage/repositories        flush-only; session_scope() is the sole commit point
        │  insert_ignore_duplicates → ON CONFLICT (event_id) DO NOTHING
        ▼
_event projection (coupled to the write path)
   Event → EventObservation (unique source_event_id+projection_version)
         → base Signal (dedupe_key unique) → PersistedEvidenceRecord
        │
        ▼
monitoring/detectors + orchestration/runner
   DetectorRun outcomes: SIGNALS | NO_FINDING | NO_DATA | INSUFFICIENT_SAMPLES |
                         DISABLED | INVALID_INPUT | CONFIGURATION_ERROR | DETECTOR_FAILED
        │
        ▼
analysis/  (SignalSummaryEngine, AnalysisContext builders, relationship analyzer)
statistics/ (descriptive, Wilson CI, Mann–Whitney+rb, bootstrap, Holm, run comparison)
        │
        ▼
root_cause/ (RCAAnalyzer → RCAReport contract → RCAReportService persistence)
        │
        ▼
api/  GET /health/live, /health/ready, /runs/{id}/observations, /runs/{id}/signals,
         /reports/{investigation_id}, /analyses/{analysis_id}/report
```

Separately, and **not connected to the above**:

```
routing/   registry + dispatcher + DatasetSelection
planning/  StrategyRegistry, EvaluationPlanner (deterministic), DatasetMatcher, ChangeAnalyzer
           EvaluationPlanningOrchestrator (routing → planning, optional Memory Gate)
memory/    MemoryGate (broken), MemoryEvidenceStore (unused), separate ORM Base
contract/evidence/  EvidenceRef, EvidenceBundle, BundleLineage, Collection (unimportable)
policy/    (empty)         deployment/   (empty)
```

### 3.2 Run vs Event distinction — **implemented, correctly**

`storage/models.py` defines `Run` (`run_id` PK, agent/agent_version FKs, status, timings, monitoring claim fields) and `Event` (`event_id` PK, `run_id` FK, `sequence_number` with `UniqueConstraint("run_id","sequence_number")`, `event_type`, `occurred_at`, `recorded_at` server-defaulted, `payload` JSON). `Run.events` is ordered by `Event.sequence_number`. The two are distinct tables with distinct identity and distinct lifecycle. This is not merely nominal. **[STATIC]**

### 3.3 Idempotency — **implemented, with a documented and real boundary**

`EventRepository.insert_ignore_duplicates` (`storage/repositories.py:470`) uses dialect-aware `INSERT ... ON CONFLICT DO NOTHING` on `index_elements=["event_id"]`. The docstring explicitly states the intended semantics: a conflict on **both** `event_id` and `uq_event_run_sequence` is skipped, but a *different* `event_id` reusing a run's `sequence_number` **still raises `IntegrityError`** — i.e. genuine ordering violations are not swallowed. `DeliveryClassifier._is_duplicate_event` then maps a duplicate-`event_id` `IntegrityError` to `ACCEPT` (commit the offset, do not retry, do not DLQ). `PersistedSignal` has both a unique `dedupe_key` index and a unique `(source_event_id, origin, projection_version)` index. `EventObservation` has unique `(source_event_id, projection_version)`. **[STATIC]**

This is a materially better design than "catch IntegrityError, treat as success".

### 3.4 Transaction ownership — **implemented and explicit**

`storage/postgres.py` `session_scope()` is documented as "the ONLY place a transaction is committed"; repositories only `flush()`. The Kafka consumer wraps `handler_factory(session).route(event)` in `with self._session_factory() as session` and commits the broker offset only **after** that block exits successfully (`ingestion/kafka_consumer.py`, `_process_event` / `_commit`). On DLQ publish failure the outcome is `committed=False` (record redelivered); on DLQ publish success the offset is committed. This ordering is correct for at-least-once with deduplicated effects. **[STATIC]**

### 3.5 Planning determinism — **implemented and testable**

`planning/planner.py` computes `plan_id` as `sha256` over a canonical JSON payload of agent identity, both agent versions, change id/completeness, strategy name+version, policy version, requirements (including acceptance criteria and reason refs), dataset matches, and coverage gaps. No clock, no RNG. `_merge_requirements` merges by `requirement_type` while unioning `reason_refs` (never dropping a reason) and taking max priority. `_status` is a fixed three-way rule (`blocked` on any gap, `draft` on incomplete change description, else `ready`). `tests/planning` (135 tests) passes. **[STATIC] + [RUN]**

### 3.6 Statistics — **implemented, correct on inspection**

- `wilson_interval` — standard Wilson score formula, bounds clamped, with a post-validation that the interval contains the observed proportion.
- `compare_independent_groups` — Mann–Whitney U, two-sided, `method="auto"`, with `rank_biserial_correlation` effect size and a model validator that forces `statistically_significant == (p < alpha)`.
- `bootstrap_median_difference_interval` — percentile bootstrap, **minimum 200 resamples enforced** (the module docstring names this as an audit finding F6), seeded, and — notably — sorts the arrays for the *independent* design so that permuted input yields identical intervals from the same seed (documented as finding F8), while deliberately *not* sorting the paired design.
- `comparison.py` — Holm step-down with an explicit available-case policy, `adjusted_p_value`, `decision_p_value_source`, and validators that `adjusted_p_value >= raw_p_value`.
- `EvaluationRunComparisonService` persists a `DifferentialAnalysis` row; 37 tests in `tests/storage/test_evaluation_run_comparison.py` pass.

This is the strongest part of the repository.

### 3.7 RCA — **implemented, with the right epistemics**

`root_cause/domain.py` encodes the claim in types: `conclusion_level == "validated_causal"` requires a hypothesis whose validation is `outcome == "confirmed"` **and** whose method is a causal method (e.g. `rollback_test`); `conclusion_type == "no_supported_cause"` cannot coexist with a supported hypothesis; a `supported` hypothesis requires at least one `supporting` evidence reference; evidence `source_type` must carry a matching reference (`relationship` → `relationship_id`, etc.). `tests/contract/test_domain_contract.py` exercises exactly these refusals and all pass. `RCAAnalyzer` (~1,946 lines) builds hypotheses from signals, differential analyses, relationships, events, CI/CD artifacts, and statistical results, then computes an order-independent evidence fingerprint. `RCAReportService.persist_report` re-validates the persisted payload round-trips (`RCAReport.model_validate(stored.report) != report` → raises). **[STATIC] + [RUN]**

This satisfies the brief's requirement that "RCA should combine deterministic rules and statistical evidence" and that an LLM "must not be the authority that establishes causality" — by simply not having an LLM anywhere in RCA.

### 3.8 Run lifecycle / crash recovery — **implemented**

`RunLifecycleService.complete_run` uses a **claim with a lease**: `claim_monitoring(run_id, claim_id, claimed_at, expires_at)`, and on contention re-reads the row after `session.expire()` and returns `contended` or `skipped` rather than double-monitoring. Post-monitoring it calls `mark_monitoring_completed(run_id, now, claim_id)`; if that fails and `monitoring_completed_at` is still unset it raises `MonitoringClaimLostError`. On any exception it releases the claim in a suppressed best-effort block. This is a real distributed-ish recovery design, not a comment. **[STATIC]**

`tests/monitoring/test_run_lifecycle_hardening.py` exists; the PostgreSQL-specific hardening tests **self-skip** without `DATABASE_URL`.

---

## 4. Architecture Feasibility Matrix

Statuses are from §4 of the brief.

| # | Capability | Status | Complexity | CPU/RAM | External deps | Testing difficulty | Main risk |
|---|---|---|---|---|---|---|---|
| A1 | Versioned event envelope | **Implemented and verified** | Low | Low | none | Low | schema drift vs. storage columns |
| A2 | Run vs Event separation | **Implemented and verified** | Low | Low | DB | Low | none found |
| A3 | Idempotent ingestion (ON CONFLICT) | **Implemented and verified** (SQLite); **[LIMITATION]** unverified on PostgreSQL | Medium | Low | PostgreSQL for full proof | Hard (concurrency) | duplicate/lost effects under real concurrency untested |
| A4 | Transaction ownership (`session_scope`) | **Implemented and verified** | Low | Low | DB | Medium | correct as designed |
| A5 | Retry topics + bounded DLQ | **Implemented** (unit-tested); never run against a broker | High | Low | Kafka | Hard | [LIMITATION] no broker test executed |
| A6 | Kafka as transport (not dispatcher) | **Implemented as intended** — Kafka only in `infrastructure/kafka/` + `ingestion/` | Medium | Low | Kafka | Hard | no runtime entrypoint exists; see P1-6 |
| A7 | Transactional outbox | **Designed but not implemented** — model + repo + migration exist; **nothing creates an `OutboxEvent` outside a test** | Medium | Low | DB + broker | Medium | gives false confidence; see P1-4 |
| B1 | Observation projection | **Implemented and verified** | Low | Low | DB | Low | coupled to write path (deliberate) |
| B2 | Signal persistence + provenance | **Implemented and verified** | Medium | Low | DB | Medium | dedupe key correctness |
| B3 | Evidence registry + lineage | **Implemented** (`evidence_records`, `persisted_relationships`, `relationship_evidence`) | Medium | Low | DB | Medium | second, disconnected evidence index (Memory) |
| B4 | Explicit processing/persistence status | **Partially implemented** — detector outcomes are explicit; **there is no persisted "analysis completed / persistence pending / persistence failed" state machine for analyses or evidence production** | Medium | Low | DB | Medium | crash mid-analysis leaves no resumable record |
| C1 | Data-quality validation | **Designed but not implemented** (`batch/data_quality.py` is 0 bytes) | — | — | — | — | claims in docs unsupported |
| C2 | Data/training drift detection | **Designed but not implemented** (`ml/drift/distribution_detector.py` 0 bytes) | — | — | — | — | — |
| C3 | Behavioural / tool-usage drift | **Partially implemented** — `DriftDetector` compares *absolute frequency deltas*; **no statistical test** (no KS, χ², PSI, Wasserstein anywhere) | Low | Low | none | Easy | `minimum_samples` counts *feature names*, not observations (P2-4) |
| C4 | Anomaly detection | **Partially implemented** — `AnomalyDetector` is a fixed absolute-deviation threshold; `ml/anomaly/isolation_forest.py` is 0 bytes | Low | Low | none | Easy | "anomaly detection" overstates a threshold check |
| C5 | Statistical version comparison | **Implemented and verified** | High | Medium (bootstrap) | none | Medium | bootstrap on small n |
| C6 | Confidence intervals + effect sizes | **Implemented and verified** | Medium | Low | none | Low | none found |
| C7 | Calibration (Brier/ECE/log-loss) | **Not implemented** — no occurrence in `src/` | Low–Medium | Low | labels | Medium | would need labelled confidence |
| C8 | Regression detection | **Implemented** (`EvaluationRunComparisonService` + RCA) | High | Medium | DB | Medium | needs non-degenerate samples |
| C9 | Latency p95 | **Implemented** (`descriptive.py` p95; `metrics/calculator.py` percentiles) | Low | Low | none | Low | p99 not a first-class field |
| C10 | Precision/recall on ground truth | **Partially implemented** — `recall@k` / `precision@k` exist in retrieval evaluators; no first-class classification precision/recall/confusion matrix | Low | Low | labels | Low | metric names in strategies exceed implementations |
| C11 | RCA from persisted evidence | **Implemented and verified** | High | Low | DB | Hard | hypothesis ranking is heuristic |
| D1 | Generic A/B change engine | **Implemented and verified** (`ChangeAnalyzer` with fingerprints, redaction, completeness) | High | Low | none | Medium | relies on self-declared snapshots |
| D2 | Evidence↔version association | **Partially implemented** — `EvidenceBundle` insists every evidence `subject_version_id == candidate_version_id`, so baseline evidence cannot enter the bundle at all | Medium | Low | DB | Medium | see §12 |
| E1 | Dataset/dataset-version identity | **Implemented** as types; **enforced only via a union set that mixes the two namespaces** | Medium | Low | DB | Medium | see P2-1 |
| E2 | Dataset eligibility rules | **Implemented and verified** (inactive, ineligible quality status, agent-type support, allow-list) | Low | Low | none | Low | — |
| E3 | Routing decision + rationale | **Implemented and verified** | Low | Low | none | Low | — |
| E4 | Planning / dataset selection | **Implemented and verified** (135 tests) | High | Low | none | Medium | not reachable from any entrypoint |
| E5 | Explicit unsupported/unavailable/incompatible handling | **Implemented** as coverage gaps + `blocked` status + limitations strings | Medium | Low | none | Medium | gaps do not distinguish *why* (absent vs. ineligible vs. unrouted) |
| E6 | Dataset registry persistence | **Implemented** (`datasets`, `dataset_versions`, `evaluation_cases`) but **no loader** connects descriptors to rows | Medium | Low | DB | Medium | planner takes descriptors as function args |
| F1 | Memory retrieval + relevance | **Broken** — circular import; store never populated | Medium | Low | DB | Medium | P0-1, P0-3 |
| F2 | Memory candidate validation | **Broken** — the validating methods do not exist in the shipped module | Medium | Low | none | Medium | P0-2 |
| F3 | Memory → planning integration | **Implemented but inert** — `EvaluationPlanningOrchestrator` calls the gate and records candidates **only as `limitations` text** | Medium | Low | none | Medium | gate has zero effect on requirements |
| F4 | Test provenance for accepted/rejected/executed/useful | **Not implemented** for gate candidates. A separate `advisory_suggestion_count` metadata field exists | Medium | Low | DB | Medium | — |
| G1 | Evidence Profile / not-applicable semantics | **Designed but not implemented** — `ComponentStatus`/`AnalysisOutcome` modules **do not exist** | Medium | Low | none | Medium | P1-1 |
| G2 | Collection Orchestrator | **Designed but not implemented**; `runner.py` orchestrates *detectors*, not evidence components | Medium | Low | none | Medium | naming collision |
| G3 | Evidence Validator | **Designed but not implemented** — the three evidence modules have no schema/provenance/version validator | Medium | Low | none | Medium | — |
| G4 | EvidenceBundle (immutable snapshot) | **Designed but not implemented**; class exists, **unused, untested, unimplementable for A/B** | Medium | Low | none | Medium | P1-2 |
| H1 | Policy + policy versioning | **Designed but not implemented** — `policy/*.py` empty; *storage tables* `policies`, `policy_versions`, `agent_policies`, `policy_decisions` exist | High | Low | DB | Medium | schema without engine |
| H2 | Decision records (allow/block/review) | **Partially** — `PolicyDecision` table exists and `PolicyDecisionRepository` can write; **nothing computes a decision** | Medium | Low | DB | Medium | repository tests ≠ policy engine |
| H3 | Evidence completeness/freshness gating | **Not implemented** | Medium | Low | none | Medium | — |
| H4 | Separation collection/policy/execution | **Not implemented** (three of three sides missing) | — | — | — | — | — |
| I1 | Mesh of partial deployment | **Not implemented** — `deployment/*.py` empty | High | Low | deployment target | Very hard | see §8 |
| I2 | Dependency constraints / cycles | **Not implemented** in code. `docs`/`.md` describe it only | High | Low | none | Hard | — |
| I3 | Review-scope policy (hold affected, ship safe) | **Not implemented** | High | Low | none | Hard | — |

---

## 5. End-to-End Flow and Integration Gaps

The brief asks to trace 12 flows. Here is where each one actually terminates.

| Flow | Real entry point | Terminus | Gap |
|---|---|---|---|
| 1. Event ingestion | `KafkaEventConsumer.process(record)` | DB commit + offset commit | **No runnable entrypoint.** `grep "__main__"` over `src/ sdk/ producers/ batch/ ml/` → **zero** hits. Nothing constructs `KafkaEventConsumer` outside tests. Producers are 0-byte files. |
| 2. Signal creation/persistence | `EventRepository._project_event_by_id` (couples projection to the write path) | `persisted_signals` + `evidence_records` | Works; verified via `tests/ingestion` (132 passed) and `tests/storage`. |
| 3. Analysis/evidence production | `AnalysisService.summarize_agent`, `RunLifecycleService.complete_run` | `persisted_signals`, `evidence_records`, `persisted_relationships` | Works. `run_lifecycle` is the only thing that calls `monitor_completed_run`. |
| 4. CI/CD evaluation | `evaluation/service.py` (offline runner) | `evaluation_runs`, `evaluation_results` | Works (107 tests). **But**: `/api/evaluations.py` is a **0-byte file**, so nothing exposes it. |
| 5. RCA + historical evidence | `RCAAnalyzer.analyze`, `RCAReportService.persist_report` | `root_cause_analyses` + `GET /reports/{id}` | Works (2 end-to-end tests pass). Historical evidence is *fed in by the caller* as artifacts; no automatic retrieval path from prior analyses. |
| 6. Memory Gate retrieval/proposal | `EvaluationPlanningOrchestrator.plan` | `plan.limitations` text | **Unreachable.** P0-1/P0-2. And `MemoryEvidenceStore` is **never instantiated in `src/`** — the memory index is never written. |
| 7. Evaluation planning + dataset selection | `EvaluationPlanningOrchestrator.plan` / `EvaluationPlanner.plan` | In-memory `EvaluationPlan` | **The plan is never persisted.** No `evaluation_plans` table, no repository, no endpoint. A plan is returned to whoever called Python. |
| 8. Evidence collection + validation | — | — | **Absent.** P1-1, P1-2. |
| 9. EvidenceBundle construction | — | — | **Absent.** `EvidenceBundle` has zero references outside its own module. |
| 10. Policy decision | `PolicyDecisionRepository.create` (write-only) | `policy_decisions` | **No engine.** Nothing evaluates thresholds against a bundle. |
| 11. Deployment planning/execution | — | — | **Absent.** `deployment/` is 4 empty files. |
| 12. Recovery/retries/audit history | retry consumer, DLQ, `RunLifecycleService` claim/lease | DLQ records, run state | Implemented for ingestion/lifecycle. **Not** implemented for analysis or planning (no resumability). |

### 5.1 The single most important integration fact

There is **one continuous, working, tested spine**:

> event bytes → validation → routing → idempotent persist → observation → signal → evidence → detectors → statistics → RCA → persisted report → HTTP read

…and there is **a second, well-tested but headless spine**:

> routing → planning → deterministic plan (returned as a Python object)

…and there is **a third spine that is entirely absent**:

> evidence bundle → policy → deployment

The three are not connected to each other. `evaluation_runs` (spine 1's evaluation output) is consumed by `EvaluationRunComparisonService` and by RCA artifacts — that link is real. But **no plan from spine 2 is ever executed to produce the `evaluation_runs` that spine 1 analyses.** The loop `change → plan → execute → evaluate → evidence → decision` is broken at exactly the two places that would make it a platform: *plan execution* and *the decision*.

---

## 6. Memory Gate Audit

The brief lists six "critical requirements" for the Memory Gate. Here is the point-by-point answer, followed by the defects.

### 6.1 Requirement-by-requirement

| Requirement | Verdict | Evidence |
|---|---|---|
| Suggestions must not override mandatory baseline tests | **Satisfied** | `planner._collect_requirements` always prepends `strategy.baseline_requirements()`; `advisory_suggestions` are never turned into `EvaluationRequirement`s anywhere. `_evidence_requirements` explicitly documents "Advisory suggestions never appear here". `[STATIC]` |
| LLM tests must not authorize deployment | **Satisfied trivially** | There is no deployment subsystem to authorize. `policy/` and `deployment/` are empty. |
| Historical correlation ≠ causation | **Satisfied** | Gate candidates carry `rationale` + `evidence_ids` as strings; RCA forbids causal language without causal validation. `[STATIC]` |
| System safe/useful when LLM unavailable | **Intended, and the *dead* implementation achieves it** | `memory/gate.py` (repo root copy) defaults to `_LLMWrapper(available=False)` and returns a baseline-preserving `GateDecision`. The **shipped** `src/ai_eval_platform/memory/gate.py` defaults to `available=True` and has no such guarantee. |
| Dataset restrictions, provenance, duplicate evidence, version compatibility, reproducibility explicit | **Only in the dead copy** | The root copy's `_validate_candidates` enforces: capability in registry, evidence ⊆ retrieved, dataset_ids ⊆ routing selection, `dataset_version_id` must equal routing's or be `None`, dedupe on `(test_name, capability, dataset_ids, version)`. **None of this exists in `src/`.** |
| Historical evidence must actually influence planning | **No** | Even if it worked, candidates appear only inside `plan.limitations` as JSON text. `plan_id` does not include them. Requirements, matching, and status are unaffected. |

### 6.2 P0-1 — Circular import makes the Memory Gate unimportable, and aborts the whole test suite **[RUN]**

`pytest` (default, no args) does not run 1058 tests. It aborts:

```
ERROR collecting tests/memory/test_gate.py
ImportError while importing test module 'tests\memory\test_gate.py'.
tests\memory\test_gate.py:7: in <module>
    from ai_eval_platform.memory.gate import MemoryGate, _LLMWrapper
src\ai_eval_platform\memory\gate.py:8: in <module>
    from ai_eval_platform.planning.domain import RiskEvidence, ReasonKind, make_reason_ref, parse_reason_ref
src\ai_eval_platform\planning\__init__.py:60: in <module>
    from .integration import (
src\ai_eval_platform\planning\integration.py:9: in <module>
    from ..memory.gate import MemoryGate
E   ImportError: cannot import name 'MemoryGate' from partially initialized module
    'ai_eval_platform.memory.gate' (most likely due to a circular import)
!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 skipped, 1 warning, 1 error in 27.49s
```

The cycle is:

```
memory.gate           → planning.domain
planning.__init__     → planning.integration
planning.integration  → memory.gate          ← cycle
```

**It is import-order dependent**, which is why it hides:

```
$ python -c "import ai_eval_platform.planning; from ai_eval_platform.memory.gate import MemoryGate"
planning OK 55
gate after planning OK

$ python -c "from ai_eval_platform.memory.gate import MemoryGate"
ImportError: cannot import name 'MemoryGate' from partially initialized module
```

Any consumer that imports the gate first — including its own test file — crashes. **Practical impact:** on a fresh clone the project's own CI command (`python -m pytest`) fails at collection. The CI workflow comment claims "828 passed, 21 skipped" as the expected result, which cannot currently be produced.

**Remediation.** `memory/gate.py:8` imports four names from `planning.domain` and uses **none** of them (verified: `RiskEvidence`, `ReasonKind`, `make_reason_ref`, `parse_reason_ref` do not appear anywhere else in the file). Deleting that import removes the cycle entirely. The correct dependency direction is `planning → memory`, never the reverse.

### 6.3 P0-2 — Three called methods were never written **[RUN]**

`MemoryGate.evaluate` (`src/ai_eval_platform/memory/gate.py:153-160`):

```python
llm_output = self._prompt_llm(relevant, change_context, routing_selection)
...
candidates = self._parse_llm_output(llm_output)              # :156
validated = self._validate_candidates(candidates, relevant, routing_selection)  # :157
...
rationale = self._build_rationale(len(validated), relevant)  # :159
```

None of `_parse_llm_output`, `_validate_candidates`, `_build_rationale` exist on the class:

```
$ python -c "... MemoryGate ..."
RAISED: AttributeError 'MemoryGate' object has no attribute '_parse_llm_output'
```

`grep -n "^class \|def "` over the 330-line file returns 17 definitions and **none** of these three. The file also ends with ~14 lines of **orphaned, unreachable code** after `return self.llm.generate(prompt)` — a duplicated `_extract_change_capabilities` body indented under the `return`. This is the signature of a botched edit: the method bodies were truncated and the tail was pasted into the wrong scope.

**Practical impact:** the Memory Gate cannot return a decision for any agent that has relevant evidence. It only "works" on the three early-return paths (no evidence / no relevant evidence / `RuntimeError` from the LLM).

### 6.4 P0-3 — The "LLM" is a prompt-substring faker labelled as a real model **[RUN] + [STATIC]**

```python
# src/ai_eval_platform/memory/gate.py:22
def __init__(self, *, available: bool = True, model: str = "gpt-4o-mini") -> None:

# :26-44
def generate(self, prompt: str, *, temperature: float = 0.0) -> str:
    if not self.available:
        raise RuntimeError("LLM unavailable")
    prompt_lower = prompt.lower()
    if "no relevant memory" in prompt_lower or "no evidence" in prompt_lower:
        return self._empty_response()
    ...
```

- No HTTP client, no API key, no network call is imported anywhere in the module.
- Every one of the six response builders (`_empty_response`, `_insufficient_response`, `_invalid_response`, `_duplicate_response`, `_baseline_only_response`, `_default_response`) returns `"candidates": []`. **No code path in `_LLMWrapper` can ever produce a candidate.**
- The docstring claims the class "handles provider errors, malformed output, and unexpected response structures explicitly. Does not silently treat an LLM failure as a successful analysis." It cannot — it never contacts a provider.
- The default `model="gpt-4o-mini"` names a real paid vendor model that is never used. This is a directly misleading artifact given the brief's explicit "no paid APIs" constraint.
- Bonus defect: the prompt built by `_prompt_llm` contains the literal string `"unregistered capabilities"`, so `"unregistered" in prompt_lower` matches and the wrapper always takes the `_invalid_response()` branch — it would report *"LLM rejected the proposal as invalid or unregistered"* on every call.

**A second, complete implementation exists at the repository root: `memory/gate.py` (16,092 bytes, 346 lines).** It defines an `LLMAdapter` `Protocol`, a `_LLMWrapper` explicitly documented as "Deterministic fake adapter for tests; it does not call a real LLM", defaults to `available=False`, and implements `_parse_llm_output`, `_validate_candidates`, `_build_rationale`. It is **not importable**: `memory/` is not a package, contains no `__init__.py`, and is not on `sys.path` — so it is dead code that happens to be the only correct version.

`tests/memory/test_gate.py` was written against **that** version. It asserts `wrapper.model == "deterministic-fake"`, `"retrieval failed" in rationale`, `"accepted 1" in rationale`, `"rejected 1" in rationale`, and calls `MemoryGate._parse_llm_output(...)` directly. **None of these can pass against the shipped module.** The test file is not merely failing — it is testing a different program.

**Remediation (choose one, do not keep both):** promote the root implementation into `src/ai_eval_platform/memory/gate.py` (removing the `planning.domain` import), delete the fake `gpt-4o-mini` wrapper, and make `MemoryGate.__init__` require an injected `LLMAdapter` with **no** working default. Keeping a default "available" fake is the single most dangerous pattern in the codebase: it manufactures a success signal.

### 6.5 P1-4 — The memory evidence index has its own ORM metadata and is never written **[STATIC]**

`src/ai_eval_platform/memory/models.py:19` declares an **independent** declarative base:

```python
Base = declarative_base()
```

whereas `storage/models.py` defines `class Base(DeclarativeBase)`. `storage/postgres.py::create_tables()` calls `Base.metadata.create_all(...)` on the *storage* base. Consequence: **`persisted_memory_records` is never created** by any code path — not by `create_tables()`, and not by any of the four SQL migrations (none mentions it).

Compounding this, `MemoryEvidenceStore` (`memory/store.py:13`) is referenced **only inside its own module** — no production code instantiates it, no code path calls `upsert`. The gate is documented to retrieve via `MemoryEvidenceStore.fetch_for_agent()`; the shipped gate instead takes an opaque `evidence_store: Any | None` and returns `()` when it is `None` (which is always, in production).

**Net effect: the entire Memory Gate subsystem reads from a table that is never created, is never populated, and is written by no code.** It is a closed loop of unreachable code.

### 6.6 Design contradiction: four evidence stores

The system has:
1. `evidence_records` (`storage/models.py`, populated on every event and signal write).
2. `persisted_relationships` + `relationship_evidence` (analysis output).
3. `persisted_memory_records` (Memory Gate's own index — never written, never created).
4. `RootCauseAnalysis.report` JSON + `suspected_causes`.

`PriorEvidenceProvider` (`planning/integration.py:36`) reads (1) and filters `source in {"signal","rca_finding"}`. `MemoryGate` reads (3). Two different "historical evidence" abstractions with different schemas, different kinds (`ReasonKind` vs `_ALLOWED_KINDS`, which happen to coincide today by copy-paste), and different query semantics. **This must be unified** — see §13.

### 6.7 What *is* correct about the Memory Gate design

To be fair to the intended design, the **interface shape** is right:
- `GateDecision` is frozen, with validators rejecting blank rationale and duplicate `evidence_ids`.
- `MemoryTestCandidate` requires non-empty `evidence_ids` and `dataset_ids`, rejects duplicates, and is explicitly documented as "not an executable test definition and does not authorize execution".
- `EvaluationPlanningOrchestrator.plan` wraps the gate call in `try/except Exception` and appends `"Memory Gate failed; baseline evaluation planning was preserved."` — genuine fail-open.
- Candidates are serialized with `"status": "advisory_only"`.

The design is right. The implementation is absent.

---

## 7. Evidence, Statistical Validity, and RCA Audit

### 7.1 Data-quality validation — **not implemented**

`batch/data_quality.py` is 0 bytes. No schema validation of dataset content, no duplicate-case detection, no label integrity check. `DatasetDescriptor.quality_status` is a **self-declared string** on a dataclass field; `INELIGIBLE_QUALITY_STATUSES = {"invalid","failed","rejected","expired","deprecated"}` filters on that string but nothing computes it.

**Impact:** the planner can mark a requirement "covered" by a dataset whose only credential is a `quality_status="validated"` string supplied by the caller. There is no path from stored dataset content to `quality_status`. This is the most significant soundness gap on the planning side.

### 7.2 Drift detection — threshold, not statistics

`monitoring/detectors/strategies/drift.py`:

```python
delta = abs(current_value - reference_value)
if delta > threshold:
    findings.append((name, reference_value, current_value, delta))
```

and

```python
sample_count = len(set(input_data.reference_distribution) | set(input_data.current_distribution))
if sample_count < self.policy.minimum_samples:
    return []
```

Two problems:
1. **No distributional test.** `grep` for `ks_2samp|chi2_contingency|wasserstein|population_stability` over `src/` and `tests/` returns **zero hits**. "Drift" here is an absolute frequency delta per tool name.
2. **P2-4 (correctness defect):** `sample_count` counts the size of the union of *dictionary keys* — i.e. the number of distinct tool names — not the number of observations. `minimum_samples` therefore guards "how many distinct tools exist", not "how much data we have". A downstream with 10 tools and 3 total calls passes the guard; a downstream with 2 tools and 100,000 calls is refused. The field name and the guard's intent agree; the code does not implement it.

`ml/drift/distribution_detector.py` (presumably the intended real implementation) is 0 bytes.

### 7.3 Anomaly detection — threshold, not a model

`AnomalyDetector` compares `observed_value` to `expected_value` against a static `absolute_threshold`. `ml/anomaly/isolation_forest.py` is 0 bytes. There is no trained model, no persisted baseline artifact, and `select_run_assignments` explicitly *defers* the anomaly detector with the reason `"no baseline reference for run latency"` — i.e. **in the only wired orchestration path, the anomaly detector never runs.**

### 7.4 Statistical comparisons — sound

Covered in §3.6. Additional points the brief asks about:

- **Multiple comparisons:** addressed. `MultipleTestingFamily(correction="holm")` is a persisted, typed object; `adjusted_p_value` is validated `>= raw_p_value`; `decision_p_value_source` must be `"adjusted_p_value"` for a decision.
- **Unequal groups:** `GroupComparisonResult` records both group sizes; `rank_biserial_correlation` uses `2U/(n₁n₂) − 1`, which is valid for unequal n.
- **Paired data:** `bootstrap_median_difference_interval(paired=True)` requires equal lengths and refuses to sort (correctly — sorting would break pairing). `matched_pairs_rank_biserial` discards zero differences with `zero_method="wilcox"` convention and returns `None` when undefined rather than `0.0` — the honest choice.
- **Missing data:** the Holm family uses an explicitly documented **available-case** policy, and the module notes it is "less conservative than R's `p.adjust(..., "holm")` default". That is a real, disclosed methodological choice.
- **Correlation vs. causation:** `CorrelationResult.interpretation_limitations` is a default tuple containing *"Correlation does not establish causation."* and *"A non-significant result does not prove independence."* — attached to the result object, not buried in docs. Good.
- **Sample-size limitations:** `MIN_BOOTSTRAP_RESAMPLES = 200` is enforced with an explanatory message; `CorrelationResult` requires `sample_size >= 3`; `validate_values` enforces minimums.

**Remaining statistical risks (not defects, but unaddressed):**
- **No power analysis or minimum-detectable-effect reporting.** A "no significant difference" verdict on n=20 is indistinguishable from an underpowered test. The system has `sample_size` on results but no guardrail on the *decision*.
- **Independence assumption is unexamined.** `compare_independent_groups` will happily compare 200 cases from the *same* run. Nothing enforces that the unit of analysis is independent. For LLM evaluation this is the classic pseudo-replication trap.
- **No calibration.** A word-boundary search for the metric names returns nothing:
  `grep -rnoE "\b(brier|expected_calibration_error|ece_score|log_loss|roc_auc|auroc)\b" --include=*.py src` → **no output**. (An unanchored `ece` substring search does match `recency`/`received`, so the anchored form is the meaningful one.) If the platform wants to evaluate a system that emits confidences, calibration is the metric that matters, and `ConfidenceDropDetector` already consumes confidence values — but no calibration analysis exists.
- **Bootstrap on tiny samples** is allowed (`validate_values(minimum_size=1)`); only `resamples` is floored, not `n`. A 95% percentile interval over n=2 is arithmetically producible and will be presented with full nominal confidence.

### 7.5 RCA

**Strengths** — see §3.7. The domain contract is the best-designed artifact in the repo: it makes causal claims *unrepresentable* rather than merely discouraged.

**Weaknesses:**
1. **Hypothesis ranking is heuristic.** `_rank`/`_recompute_strength`/`_merge_hypotheses` combine string-keyed signals; the brief's requirement that RCA "combine deterministic rules and statistical evidence" is met in the *input* sense (statistical results arrive as artifacts) but the *combination* is not itself statistically calibrated. `confidence: float | None` is persisted as `None` by `RCAReportService.persist_report` — the column exists and is never populated.
2. **No historical-evidence retrieval.** RCA takes artifacts from the caller. There is no `RCAReportService` method that says "for this agent/version, gather the last N related reports and see whether this regression recurs". The Memory Gate was supposed to be that, and it is broken.
3. **`artifact_from_cicd` exists but no CI system calls it.** `.github/workflows/evaluation.yml` is 0 bytes.

### 7.6 A concrete correctness defect worth fixing: `EvidenceBundle` forbids baseline evidence

`contract/evidence/evidence_bundel.py` declares `baseline_version_id: str | None` and then validates:

```python
if any(ref.subject_version_id != self.candidate_version_id for ref in self.evidence_refs):
    raise ValueError("All evidence references must match the candidate version.")
```

So a bundle *names* a baseline but **cannot contain evidence about it**. Any decision of the form "candidate is not worse than baseline" — the entire purpose of A/B change evaluation — is inexpressible. **[STATIC]**, confirmed by constructing a bundle:

```
OK 8c5e01d0-07e6-4069-b811-89529421f43f     # single-version bundle constructs fine
```

Nothing imports the class, so no test caught it.

---

## 8. Policy Engine and Partial Deployment Audit

### 8.1 Everything in section H and I of the brief is absent

**[RUN]** — file sizes:

```
48 bytes  src/ai_eval_platform/policy/__init__.py     (empty module)
 0 bytes  src/ai_eval_platform/policy/decision.py
 0 bytes  src/ai_eval_platform/policy/engine.py
 0 bytes  src/ai_eval_platform/policy/thresholds.py
33 bytes  src/ai_eval_platform/deployment/__init__.py  (empty module)
 0 bytes  src/ai_eval_platform/deployment/deployer.py
 0 bytes  src/ai_eval_platform/deployment/health.py
 0 bytes  src/ai_eval_platform/deployment/registry.py
 0 bytes  src/ai_eval_platform/deployment/rollback.py
```

`configs/policies.yaml` is 0 bytes. `.github/workflows/deploy.yml` is 0 bytes.

### 8.2 What exists is a schema, not a system

`storage/models.py` defines four policy tables with care:

- `Policy` (name unique, type, status, owner).
- `PolicyVersion` (unique `(policy_id, version)`, `rules` JSON, `content_hash`, `change_summary`, `created_by`, `is_active` index).
- `AgentPolicy` — **effective-dated binding**: `(agent_id, policy_version_id, effective_from)` unique, `effective_to`, `enabled`, `configuration_override`, plus `Index("ix_agent_policies_effective", "agent_id", "effective_from", "effective_to")`.
- `PolicyDecision` — `outcome` (`allowed`/`blocked`/`review`), `rule_id`, `reason`, `action`, `decided_at`, `human_review_required`, `human_review_outcome`, `details` JSON.

And `PolicyDecisionRepository` / `PolicyRepository` exist with create/get/list. `tests/storage/test_repositories.py` exercises them.

**But:** no code computes `outcome`. `grep` finds no evaluator. `PolicyDecision.event_id` is nullable and no producer sets it. The effective-dated binding table has no resolver ("which policy version was effective for agent X at time T"). The `rules` JSON has no schema, no versioned evaluator, and no tests.

### 8.3 The brief's policy audit questions, answered

| Question | Answer |
|---|---|
| Policy and policy-version management | **Tables yes, management no.** No API, no CLI, no service to create/activate a version, no uniqueness enforcement of "at most one active version per policy" (the `is_active` index is non-unique). |
| Policy assignment and precedence | **Table only.** `AgentPolicy` supports effective dating; **no precedence resolver exists**. Nothing prevents overlapping active bindings for one agent (the uniqueness key includes `effective_from`, so two bindings with different `effective_from` and open-ended `effective_to` both match). |
| Decision records with reasons + evidence refs | `PolicyDecision` has `reason`, `details` JSON, and `event_id`; **no `evidence_bundle_id` / `evidence_ids` column**. The brief's "evidence references" requirement is not representable. |
| Evidence completeness and freshness | **Not implemented.** No notion of bundle age, no required-component check at decision time. |
| Reproducibility of decisions | **Not achievable today.** A decision record cannot be tied to (a) the evidence set used, (b) the policy content hash, or (c) the plan. `policy_version_id` is recorded, which is necessary but not sufficient. |
| Separation of collection / evaluation / execution | **Structurally intended, operationally absent** — two of the three layers are empty files. |
| LLM must not have deployment authority | **Vacuously true.** There is no deployment authority to hold. |

### 8.4 Partial deployment — **should not be built now, and is currently unbuildable**

The brief wisely warns: "Do not claim partial deployment is feasible merely because the evaluation report can be divided into sections." Applying that test here:

1. **There is no deployment target.** No artifact store, no environment registry, no component inventory, no cluster/client. `deployment/registry.py` is empty. `Artifact`/`Lineage` tables exist but nothing writes an artifact. There is no notion of "what is currently deployed".
2. **Component identity does not exist.** `ComponentChange.component` is a free-form lowercased string (`"retriever"`, `"prompt"`). It is not bound to a deployable unit with its own version. `AgentVersion` has `code_hash`, `config` JSON, `prompt_version`, `model_provider`, `model_name` — a single immutable snapshot, not independently deployable components.
3. **"Dependencies satisfied by components already present in the target environment" is unrepresentable** because the target environment is unrepresented.
4. **Dependency cycles / required-together constraints** appear only in prose (`full_arch.md`, `ZIP.md`, etc.). No code, no tests.
5. **Evidence coverage of the exact change set** cannot be established because a plan is keyed to `from_agent_version_id → to_agent_version_id`, not to a change subset. `DifferentialAnalysis` keys on two `evaluation_run_id`s. There is no way to ask "is change #3 of 7 covered?".

**Verdict: `Technically feasible but unjustified for the current stage`, and additionally blocked by the absent deployment target.** Building partial deployment now would be inventing a deployment system in order to gate it — the definition of architecture for architecture's sake.

### 8.5 The review-scope idea is the *one* part worth keeping in the design

The brief's "affected changes may be held while independent, safe changes proceed" is a genuinely good policy concept. But note what it requires: a change-level (not version-level) evidence model, a deployable-component model, and a policy that can express per-change hold/ship. Two of those three do not exist. **Record it as a design note; do not implement it before the Phase 2 acceptance criteria in §15 are met.**

---

## 9. Data Integrity, Idempotency, and Recovery Risks

### 9.1 What is sound

| Property | Assessment |
|---|---|
| Event dedupe | `ON CONFLICT (event_id) DO NOTHING`; documented and deliberate asymmetry with `uq_event_run_sequence`. Good. |
| Signal dedupe | Unique `dedupe_key` **and** unique `(source_event_id, origin, projection_version)`. Good — idempotent re-projection is safe. |
| Observation dedupe | Unique `(source_event_id, projection_version)`. Good. |
| Evidence dedupe | `insert_ignore_duplicates` on `evidence_id`, where `evidence_id = sha256("signal:"+signal_id)`. Deterministic. Good. |
| Conflict handling on duplicate identity | `MemoryEvidenceStore.upsert` compares the persisted payload tuple to the incoming one and **raises `ValueError` on mismatch** rather than silently ignoring. This directly satisfies the brief's "avoid silently discarding conflicting payloads". The pattern is right; it is only used in the unused memory store. **Apply this pattern to `insert_ignore_duplicates` for events and signals — currently they silently drop a conflicting payload on the same `event_id`.** |
| Monitoring double-execution | Claim + lease + `MonitoringClaimLostError`. Good. |
| DLQ publish ordering | Offset committed only after DLQ publish confirmed; `committed=False` otherwise. Good. |
| Retry attempt counter | Carried in a Kafka header, survives restart; malformed header degrades to 0. Good. |

### 9.2 P1-7 — Migration/model drift *[STATIC]*

`migrations/0003_rca_report_persistence.sql`:

```sql
ALTER TABLE root_cause_analyses ADD COLUMN report_json JSON NOT NULL DEFAULT '{}';
ALTER TABLE root_cause_analyses ADD COLUMN scope_json  JSON NOT NULL DEFAULT '{}';
```

`grep -rn "report_json\|scope_json" src tests` → **zero hits**. The ORM model uses `report` (JSON) and has no scope column (scope is stored inside `report` and partly denormalised into `affected_slices`).

Consequences on a migrated PostgreSQL:
- `report_json` and `scope_json` exist and are never read or written (dead columns, `NOT NULL` with a default so inserts succeed).
- The ORM's `report` column does not exist unless `create_all()` is used.

And no migration creates base tables at all — 0001 is pure `ALTER TABLE`, which presupposes tables created elsewhere. **So the "migrations" directory is not a schema source of truth; it is a partial patch set over an implicit `create_all()`.** There is no migration runner, no `schema_version` table, no checksum.

**Remediation.** Either adopt a real migration tool (Alembic is already implied by the SQLAlchemy stack; it is free and CPU-light) and generate `0000_initial` from the models, or delete the `migrations/` directory and state plainly in the README that the schema is `create_all()`-only. Half a migration story is worse than none.

### 9.3 P1-8 — Two ORM metadata objects

Covered in §6.5. `memory/models.py` uses its own `declarative_base()`, so `create_tables()` never creates `persisted_memory_records`. Any future memory work will fail at runtime with `no such table` on PostgreSQL and SQLite alike.

### 9.4 P1-9 — Outbox exists as schema, repository, migration — and no producer

`storage/models.py:842` `OutboxEvent` with status lifecycle (`pending`/`published`), `attempts`, `last_error`, `published_at`, indexes on `(status, created_at)` and `(aggregate_type, aggregate_id)`. `OutboxEventRepository` provides `create`, `list_pending`, `mark_published`. `migrations/0004_outbox_events.sql` creates it.

`grep "OutboxEvent(" src tests` → **one hit in a test**, zero in production code. There is no publisher loop, no relay, no retry of `last_error`, and the event-write path (`EventRepository.insert_from_envelope`) does **not** write an outbox row.

**Impact:** the transactional outbox is a documented architecture claim that is 0% implemented. Worse, the brief itself warns that "an outbox stored in the same database does not independently solve a database outage" — which is correct — but the repository currently has no outbox *at all*, so the point is moot. Either implement it (Phase 2, if a second writer is needed) or delete it (recommended, see §13).

### 9.5 P1-10 — No entrypoint anywhere

`grep -rn "__main__\|if __name__" src sdk producers batch ml` → **zero hits**.

So:
- No way to start the FastAPI app (`api/main.py` defines `app` but nothing runs `uvicorn`; no `[project.scripts]` in `pyproject.toml`).
- No way to start the Kafka consumer.
- No way to run the batch jobs (all 0 bytes anyway).
- `docker/Dockerfile.api`, `Dockerfile.consumer`, `Dockerfile.batch` exist, but `docker-compose.yml` is **0 bytes** — there is no local PostgreSQL/Kafka topology to run them against.

**Impact:** "demonstrable end-to-end behavior" — a stated priority — currently requires the reader to write their own bootstrap. This is the cheapest high-value gap to close.

### 9.6 Recovery gaps that are genuinely missing

| Scenario | What happens today |
|---|---|
| Consumer crashes after DB commit, before offset commit | Event redelivered; dedupe makes it a no-op. **Correct.** |
| Consumer crashes mid-`_process_event` | `session_scope` rolls back; offset not committed; redelivered. **Correct.** |
| Analysis crashes mid-way | `Analysis` row (if created) is left with `status` as set at creation; no resumability, no "in progress" lease, no retry. **Not recoverable.** |
| Planning crashes | Plans are not persisted at all, so there is nothing to recover — arguably the safest possible state, but it means a plan can never be audited after the fact. |
| RCA persistence crashes after creating the `Analysis` row | `Analysis` row committed (if caller's scope), RCA row absent → an orphan `Analysis` with `analysis_type="root_cause_analysis"` and no report. `GET /analyses/{id}/report` would 404. **Inconsistent durable state.** |
| DLQ replay tooling | `ValidationCode` is documented as a stable DLQ contract ("replay tooling branches on them"), but **no replay tool exists**. `dlq.py` is 422 lines of publish/read; there is no CLI or function that consumes the DLQ back onto the main topic. |

### 9.7 The projection-coupling risk

`EventRepository.insert_ignore_duplicates` calls `_project_event_by_id` for every event and `_persist_event_evidence` afterwards, inside the caller's transaction. `_project_event_by_id` performs a `session.get(Run, ...)` and raises `RepositoryError` if the run is missing.

Consequence: **an event for a run that does not exist yet cannot be persisted** — the whole transaction (event + observation + signal + evidence) fails, the consumer classifies the `RepositoryError`... let's check: `DeliveryClassifier.classify` → not duplicate, not `IntegrityError`, not `RouterError`, not `HandlerError` (`RepositoryError` is not a `HandlerError`), not `OperationalError`, not `DBAPIError`, not `PublishError` → falls through to `RETRY` ("Unknown error; retry for safety"). It will retry, exhaust, and dead-letter. That is *acceptable* but expensive for a common ordering case (agent emits event before platform records the run).

Also note: `RepositoryError` being swallowed into generic RETRY means a **permanent** programming error is retried before dead-lettering. The classifier's default-to-RETRY is defensible for unknown errors, but `RepositoryError` is a known-permanent class.

---

## 10. Test Coverage and Verification Results

### 10.1 Exact commands and actual results [RUN]

**Command 1 — the project's own natural command:**

```
$ python -m pytest -q
```

```
ERROR collecting tests/memory/test_gate.py
E   ImportError: cannot import name 'MemoryGate' from partially initialized module
    'ai_eval_platform.memory.gate' (most likely due to a circular import)
!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
1 skipped, 1 warning, 1 error in 27.49s
```

**Result: FAILED at collection. Nothing else ran.** This is the single most important test result in this audit.

**Command 2 — with the broken module excluded:**

```
$ python -m pytest -q --ignore=tests/memory/test_gate.py
```

```
1015 passed, 21 skipped, 1 warning in 64.69s (0:01:04)
```

**Command 3 — skip reasons:**

```
$ python -m pytest -q --ignore=tests/memory/test_gate.py -rs
SKIPPED [1] tests\storage\test_run_lifecycle_postgres.py:324: DATABASE_URL not configured
...  (20 such lines, all "DATABASE_URL not configured")
SKIPPED [1] tests\integration\test_real_kafka_integration.py:63: confluent-kafka is not installed
```

**20 of 21 skips are PostgreSQL; 1 is Kafka.** Therefore **the PostgreSQL-specific behaviours — `ON CONFLICT` under the real dialect, `uq_event_run_sequence` under concurrency, and the `session_scope` commit boundary against a real server — were NOT verified.** Everything the suite proves about persistence is proved on **in-memory SQLite** (`tests/storage/conftest.py`: `sqlite+pysqlite:///:memory:`, `StaticPool`). SQLite's `ON CONFLICT` support and its locking model differ materially from PostgreSQL's.

**Command 4 — per-subsystem:**

```
$ python -m pytest tests/planning -q      → 135 passed in 0.67s
$ python -m pytest tests/routing -q       →  52 passed in 0.23s
$ python -m pytest tests/statistics -q    →  31 passed in 5.63s
$ python -m pytest tests/ingestion -q     → 132 passed in 3.16s
$ python -m pytest tests/storage/test_rca_end_to_end.py -q            → 2 passed in 4.70s
$ python -m pytest tests/storage/test_evaluation_run_comparison.py -q → 37 passed in 8.53s
$ python -m pytest tests/analysis -q      → 121 passed in 5.93s
$ python -m pytest tests/evaluation -q    → 107 passed in 3.58s
```

**Command 5 — targeted import probes:**

```
$ python -c "import ai_eval_platform.planning; from ai_eval_platform.memory.gate import MemoryGate"
planning OK 55
gate after planning OK
has _parse_llm_output: False
has _validate_candidates: False
has _build_rationale: False

$ python -c "from ai_eval_platform.memory.gate import MemoryGate"
ImportError: ... circular import

$ python -c "gate.evaluate(...)"    # with planning imported first
RAISED: AttributeError 'MemoryGate' object has no attribute '_parse_llm_output'

$ python -c "import ai_eval_platform.contract.evidence.collection"
ModuleNotFoundError: No module named 'ai_eval_platform.contract.evidence.analysis_outcome'
```

### 10.2 Test-quality assessment

**Genuinely good tests** (assert behaviour, not implementation):
- `tests/contract/test_domain_contract.py` — asserts that causal conclusions are *refused* without causal validation; that fingerprinting is order-independent; that naive datetimes are rejected. These are real invariant tests.
- `tests/ingestion/test_consumer_offsets.py` — asserts `committed` flags on `ProcessingOutcome` per failure class, including the "duplicate → ACCEPT and commit, do NOT retry" rule.
- `tests/ingestion/test_retry_crash_windows.py` — crash-window reasoning, which is exactly the right thing to test for at-least-once systems.
- `tests/planning/*` — 135 tests covering determinism (`plan_id` stability), gap reporting, reason-ref preservation, dataset identity/version separation.
- `tests/statistics/test_holm_adjust.py`, `test_matched_pairs_rank_biserial.py`, `test_bootstrap.py` — check numerical conventions against known values.

**Tests that cannot pass and should not be counted** (currently erroring, so invisible):
- `tests/memory/test_gate.py` — 17 tests written against a different implementation (the dead root `memory/gate.py`). Its very first assertion is `wrapper.model == "deterministic-fake"`, which the shipped module fails.

**Coverage holes [STATIC]:**
- **`contract/evidence/*` has zero tests.** `grep` over `tests/` finds no reference to `EvidenceBundle`, `Collection`, `EvidenceRef`, or `BundleLineage`. This is why the unimportable `collection.py` and the baseline-forbidding bundle invariant went unnoticed.
- **`policy/` and `deployment/` have zero tests** because they contain zero code.
- **`ml/`, `batch/`, `sdk/`, `producers/` have zero tests** because they contain zero bytes.
- **No test asserts the *absence* of a capability.** E.g. nothing asserts "no LLM client is imported by the memory gate", which is why the fake `gpt-4o-mini` wrapper survived.

**A note on what "1015 passed" does and does not prove.** It proves the primitives behave as their authors intended on SQLite with synthetic inputs. It does **not** prove: PostgreSQL compatibility, Kafka semantics, concurrent correctness, that any end-to-end user journey works, or that the memory/policy/deployment layers function. The CI workflow's expected-result comment ("828 passed, 21 skipped") is also stale relative to 1015 and, more importantly, unreachable because of the collection error. **[STATIC]** from `.github/workflows/ci.yml`.

---

## 11. Critical Findings — P0/P1/P2/P3

### P0 — the system as shipped is broken

---

**P0-1 · Memory Gate circular import aborts the entire default test run**
- **Evidence:** `src/ai_eval_platform/memory/gate.py:8` → `src/ai_eval_platform/planning/__init__.py:60` → `src/ai_eval_platform/planning/integration.py:9` → back to `memory.gate`.
- **Verified:** **[RUN]** — `python -m pytest -q` → `ImportError ... partially initialized module`; `Interrupted: 1 error during collection`.
- **Impact:** the project's own CI command fails on a clean clone. Any consumer importing the gate before `planning` crashes. The headline capability is unimportable.
- **Remediation:** delete the unused `from ai_eval_platform.planning.domain import RiskEvidence, ReasonKind, make_reason_ref, parse_reason_ref` at `gate.py:8` (none of the four names are used in the file). Enforce the dependency direction `planning → memory` only.
- **Trade-off:** none. This is a one-line deletion.

---

**P0-2 · `MemoryGate.evaluate` calls three methods that do not exist**
- **Evidence:** `gate.py:156` `_parse_llm_output`, `:157` `_validate_candidates`, `:159` `_build_rationale`. `grep "^class \|def "` over the 330-line file returns 17 definitions, none of them these. Lines 317–330 are orphaned, unreachable code pasted after `return`.
- **Verified:** **[RUN]** — `AttributeError: 'MemoryGate' object has no attribute '_parse_llm_output'` when `evaluate()` reaches the LLM step.
- **Impact:** the gate cannot produce a `GateDecision` for any agent that has relevant evidence. It is only "working" on three early returns. Candidate validation — the safety-critical part the brief emphasizes — does not exist at all.
- **Remediation:** restore the three methods from the root `memory/gate.py` copy (which has complete, correct implementations), then delete the root copy so only one version exists.
- **Trade-off:** none. The correct implementation already exists in the repo.

---

**P0-3 · The "LLM" is a prompt-substring faker posing as `gpt-4o-mini`, and can never emit a candidate**
- **Evidence:** `gate.py:22` `model: str = "gpt-4o-mini"`; `gate.py:26-44` dispatch on `"no evidence" in prompt_lower`, etc.; `gate.py:46-86` all six responders return `"candidates": []`; `gate.py:121` `self.llm = llm or _LLMWrapper(available=True)`; no HTTP client imported anywhere in the module. Its own prompt contains the word `"unregistered"`, so it always takes the `_invalid_response()` branch.
- **Verified:** **[RUN]** + **[STATIC]**. `json.loads(wrapper.generate("test prompt"))["candidates"] == []`.
- **Impact:** three separate harms. (a) The gate is *incapable* of the behaviour it exists for. (b) The default is `available=True`, so failure is not even signalled — it looks like a successful "no candidates" analysis. (c) The `gpt-4o-mini` label implies a paid vendor integration that does not exist, in a project whose constraints say no paid APIs.
- **Remediation:** remove `_LLMWrapper` entirely from `src/`. Require `llm: LLMAdapter` to be injected with **no** working default; when `None`, `evaluate()` must return a decision whose rationale explicitly says the gate is unconfigured (distinct from "no evidence found"). This is exactly what the root copy already does (`available=False` default).
- **Trade-off:** callers must pass an adapter. That is the point.

---

### P1 — a claimed capability is absent or cannot function

---

**P1-1 · `contract/evidence/collection.py` cannot be imported; the whole Evidence Profile/Collection layer is dead**
- **Evidence:** `collection.py:17-19` imports `.analysis_outcome`, `.component_status`, `.non_empty_string` — **none of these files exist** in `src/ai_eval_platform/contract/evidence/`.
- **Verified:** **[RUN]** — `ModuleNotFoundError: No module named 'ai_eval_platform.contract.evidence.analysis_outcome'`.
- **Impact:** the brief's section G (`ComponentStatus`, `AnalysisOutcome`, the "completed with findings / completed with no findings / not applicable / failed" distinction, the Collection Orchestrator, the Evidence Validator) has **no implementation**. Note the `__init__.py` is also missing from `contract/` and `contract/evidence/` — it works only as an implicit namespace package.
- **Remediation:** either implement the three missing modules and an `__init__.py`, or delete `collection.py` and record the Collection design as a design note. Do not leave it in a state where the file looks authoritative and cannot be imported.

---

**P1-2 · `EvidenceBundle` is unused, untested, and cannot represent an A/B decision**
- **Evidence:** `grep "EvidenceBundle" src tests` → only its own module. Invariant: every `ref.subject_version_id` must equal `candidate_version_id`, while `baseline_version_id` is a declared field.
- **Verified:** **[STATIC]** + **[RUN]** (single-version bundle constructs).
- **Impact:** the brief's "immutable snapshot of the evidence references and context used for one decision" has no implementation that could serve a version-comparison decision.
- **Remediation:** allow `subject_version_id` to be either the candidate or the declared baseline, and require **at least one** evidence ref per version when `baseline_version_id` is set. Add tests. Then actually use it (§13).

---

**P1-3 · Policy engine and deployment executor do not exist**
- **Evidence:** all 7 files under `policy/` and `deployment/` are 0 bytes except their `__init__.py`. `configs/policies.yaml` is 0 bytes.
- **Verified:** **[RUN]** (`wc -c`).
- **Impact:** there is no decision layer. "Allow / block / human review" is a database column, never a computation. There is no deployment plan, no dependency enforcement, no partial deployment, no rollback. Section H and I of the brief are 0% implemented.
- **Remediation:** §13/§14. Do not implement partial deployment.

---

**P1-4 · Transactional outbox: schema + repo + migration, zero producers**
- **Evidence:** `storage/models.py:842`, `repositories.py:2226`, `migrations/0004_outbox_events.sql`. `grep "OutboxEvent(" src tests` → one test, no production write. The event write path never creates an outbox row.
- **Verified:** **[STATIC]**.
- **Impact:** a documented reliability pattern that provides no reliability. Misleads a reviewer into believing published events are transactional.
- **Remediation:** delete the model, repository, and migration unless and until a second consumer requires durable publication. If kept, it must be written inside `insert_ignore_duplicates`'s transaction and drained by a real relay.

---

**P1-5 · No write surface: six GET routes and nothing else**
- **Evidence:** all route decorators in `src/`:
  ```
  health.py:8   @router.get("/health/live")
  health.py:13  @router.get("/health/ready")
  rca.py:47     @router.get("/reports/{investigation_id}")
  rca.py:55     @router.get("/analyses/{analysis_id}/report")
  runs.py:24    @router.get("/{run_id}/observations")
  runs.py:43    @router.get("/{run_id}/signals")
  ```
  `api/evaluations.py` is **0 bytes** yet is not even imported by `main.py`.
- **Verified:** **[RUN]** (`grep`).
- **Impact:** the platform is read-only over HTTP. There is no ingestion endpoint, no planning endpoint, no decision endpoint. Combined with P1-10, there is no way to put data in or get a plan out except by writing Python.
- **Remediation:** Phase 1 adds exactly two endpoints: `POST /changes/{change_id}/plan` and `POST /plans/{plan_id}/decide`.

---

**P1-6 · No runnable entrypoint; no local topology**
- **Evidence:** zero `__main__` / `if __name__` in `src sdk producers batch ml`. `pyproject.toml` has no `[project.scripts]`. `docker-compose.yml` is 0 bytes. `Makefile` is 0 bytes. `.env.example` is 0 bytes. `.github/workflows/deploy.yml` and `evaluation.yml` are 0 bytes.
- **Verified:** **[RUN]**.
- **Impact:** "reproducible" is claimed but not reproducible by a third party without reverse-engineering the test conftest. This is the gap between "a test suite" and "a system".
- **Remediation:** a 20-line `docker-compose.yml` (postgres + optional kafka), `.env.example` with the `DATABASE_URL` line, and two console scripts (`ai-eval-api`, `ai-eval-consumer`). All free, all CPU-light.

---

**P1-7 · Schema drift: migration 0003 targets columns the ORM does not have**
- **Evidence:** `migrations/0003_rca_report_persistence.sql` adds `report_json` and `scope_json`; `grep -rn "report_json\|scope_json" src tests` → zero hits; the model uses `report`.
- **Verified:** **[STATIC]**.
- **Impact:** on a migrated PostgreSQL, `create_all()` is required anyway (no migration creates base tables), and the two added columns are dead. The migration set is not a source of truth.
- **Remediation:** adopt Alembic (free, pure-Python) with a generated initial revision, or delete `migrations/` and document `create_all()`. Do not leave a half-migration.

---

**P1-8 · Memory ORM has its own metadata → its table is never created**
- **Evidence:** `memory/models.py:19` `Base = declarative_base()`, distinct from `storage/models.py::Base`; `create_tables()` uses the storage base; no migration mentions `persisted_memory_records`.
- **Verified:** **[STATIC]**.
- **Impact:** the memory table does not exist in any environment. Any future attempt to use `MemoryEvidenceStore` fails at runtime with `no such table`.
- **Remediation:** move `PersistedMemoryRecord` into `storage/models.py` (same `Base`), or make `create_tables()` iterate all known metadata objects. The former is simpler and keeps one schema.

---

**P1-9 · No plan persistence, so no plan can ever be audited or executed**
- **Evidence:** `EvaluationPlan` is returned from `EvaluationPlanner.plan`; there is no `evaluation_plans` table, no repository, no serializer, and no API route. `plan_id` is a deterministic hash — good — but it is the only durable-ish handle, and it is never stored.
- **Verified:** **[STATIC]**.
- **Impact:** the deterministic `plan_id` is wasted, plans cannot be reviewed, and nothing can reference "the plan that authorized this deployment".
- **Remediation:** add `evaluation_plans(plan_id PK, agent_id, from_version, to_version, strategy_name, strategy_version, policy_version, payload JSON, status, created_at)` and persist the full `model_dump()`. Idempotent insert on `plan_id`.

---

**P1-10 · Calibration and classification metrics are absent while strategy metric names imply them**
- **Evidence:** word-boundary search for `brier|expected_calibration_error|ece_score|log_loss|roc_auc|auroc` over `src/**/*.py` → **no output**. `planning/strategies.py` declares `required_metrics` including `p95_latency_ms`, `recall_at_k`, `precision_at_k`, `retrieval_recall` — but there is no confusion matrix, no first-class precision/recall over ground truth, and no calibration.
- **Verified:** **[STATIC]**, plus `[RUN]` grep.
- **Impact:** a plan can *require* a metric no evaluator produces → silent coverage gap at execution time (because execution does not exist) or a false sense of coverage.
- **Remediation:** either implement the missing evaluators or trim `required_metrics` to what `evaluation/evaluators/` actually provides. Prefer trimming.

---

### P2 — real defects with bounded blast radius

---

**P2-1 · Dataset identity and dataset-version identity are conflated in one allow-list**
- **Evidence:** `planning/integration.py:123` `allowed_version_ids: set[str]`; `:138` adds `dataset.dataset_version_id` for datasets whose `dataset_id` is in `selection.dataset_ids`; `:147` adds `selection.dataset_version_id` directly; `:204` passes `tuple(sorted(allowed_version_ids))` as `allowed_dataset_version_ids`.
- **Verified:** **[RUN]** — `tests/planning/test_routing_dataset_contract.py::test_routing_and_planning_agree_on_valid_dataset` asserts `allowed_dataset_version_ids == ["ds-1", "ds-1-v1"]` where only `"ds-1"` exists among the supplied descriptors. The test **codifies** the conflation as correct behaviour.
- **Impact:** exactly the risk the brief names. `DatasetSelection.dataset_version_id` is never validated against a supplied `DatasetDescriptor`. An unrouted-but-nonexistent version silently enters the allow-list; the only symptom is that all datasets excluding it are filtered out, producing blanket coverage gaps rather than a targeted "routing named an unknown version" limitation.
- **Remediation:** make `allowed_dataset_version_ids` a set of `dataset_version_id`s only, derived *solely* from descriptors that matched by `dataset_id`; validate `selection.dataset_version_id` against that set and, if absent, append an explicit limitation (`"Routing selected dataset version <id>, which is not among the supplied dataset descriptors; the constraint is ignored and coverage may be overstated."`) rather than silently honouring it. Then update the test to assert the corrected contract.

---

**P2-2 · `DriftDetector.minimum_samples` counts feature names, not observations**
- **Evidence:** `monitoring/detectors/strategies/drift.py:57` `sample_count = len(set(reference) | set(current))` — the union of *dict keys*.
- **Verified:** **[STATIC]**.
- **Impact:** the sample-size guard is meaningless. It should count observations. A 2-tool distribution with 10⁵ calls is refused; a 10-tool distribution with 3 calls is accepted.
- **Remediation:** add an explicit `observation_count` to `DriftDetectionInput` and compare that.

---

**P2-3 · `RepositoryError` from missing run is retried as unknown**
- **Evidence:** `EventRepository._project_event_by_id` raises `RepositoryError` when the run does not exist; `DeliveryClassifier.classify` has no branch for `RepositoryError`, falling through to `RETRY` ("Unknown error; retry for safety").
- **Verified:** **[STATIC]**.
- **Impact:** an event arriving before its run is created (a normal race, since the run is created by the agent's platform, not by ingestion) consumes the full retry budget and is dead-lettered. It is recoverable from the DLQ — except no replay tool exists (§9.6).
- **Remediation:** classify `RepositoryError` as DLQ-permanent, or — better — auto-create a placeholder `Run` on first event for an unknown `run_id` (the brief's "Run vs Event" separation does not require the run to pre-exist).

---

**P2-4 · `scratchpad` ships as an installed subpackage**
- **Evidence:** `src/ai_eval_platform/scratchpad/` contains 12 files (`fix_col.py`, `rewrite_col.py`, `concat_report.py`, `gen_diff.py`, …); `pyproject.toml`'s `packages.find` includes `ai_eval_platform*`, so these are installed.
- **Verified:** **[RUN]** (`find`).
- **Impact:** code-mutation scripts are importable production modules. One of them (`write_report1.py`) references `EvaluationPlanningOrchestrator`, so `grep`-based dependency analysis reports a usage that is actually a scratch script.
- **Remediation:** delete the directory (git history preserves it).

---

**P2-5 · 49 empty files pretend to be modules (52 including root ops files)**
- **Evidence:** 0-byte files under `src/` alone (28): `policy/{decision,engine,thresholds}.py`, `deployment/{deployer,health,registry,rollback}.py`, `features/{aggregations,builder,feature_store}.py`, `observability/{logging,metrics,tracing}.py`, `security/{auth,authorization,pii,secrets}.py`, `api/evaluations.py`, plus 8 empty `monitoring/system/**/__init__.py`. In addition: 14 empty `.py` in `ml/ batch/ sdk/ producers/`, 4 empty `.yaml` in `configs/`, 1 in `schemas/versioning/`, 2 in `.github/workflows/`, and 3 empty root ops files (`docker-compose.yml`, `Makefile`, `.env.example`).
- **Verified:** **[RUN]** (`find -size 0`).
- **Impact:** `security/auth.py`, `security/authorization.py`, and `security/pii.py` being empty is materially misleading for a platform that handles `input_text`, `final_answer`, and `predicted_answer`. It implies authorization exists. It does not.
- **Remediation:** delete every empty file that has no committed design intent; for those that do (security), replace with a `README.md` stating "not implemented" or a `NotImplementedError` stub that fails loudly. **Never leave a 0-byte `.py` in a package.**

---

**P2-6 · Two nested git repositories and dozens of untracked root artifacts**
- **Evidence:** `ai_evaluation_platform/.git/`, `ai_agent_evaluation/.git/` (untracked); ~40 untracked root `.md` files; stray files named `True`, `bject -First 180`, `tatistical analysis layers`, `_pytest_full.txt`.
- **Verified:** **[RUN]** (`git status`, `find`).
- **Impact:** reproducibility and reviewer trust. A nested repo can silently swallow paths from tooling.
- **Remediation:** add the nested dirs to `.gitignore`, move analysis documents to `docs/`, delete strays.

---

### P3 — hygiene and staleness

- **P3-1** `.github/workflows/ci.yml` states the expected result is `828 passed, 21 skipped`; actual is `1015 passed, 21 skipped` **plus a collection error**. The comment is stale and the expectation is unmet. `[STATIC]`
- **P3-2** `deploy.yml` and `evaluation.yml` are 0 bytes — empty "workflows" that read as intent. Delete or write. `[RUN]`
- **P3-3** `docs/audit_report.md`, `docs/implementation_report.md`, `docs/test_report.md` and ~20 root `.md` files make extensive architectural claims (partial deployment, dependency graphs, isolation analysis, Memory Gate behaviour) with no corresponding code. They are indistinguishable from specification and are the main source of the repository "lying about itself". `[STATIC]`
- **P3-4** `schemas/versioning/schema_policy.py` is 0 bytes, while `Event.schema_version` and `EventValidator.supported_schema_versions` exist and are enforced. There is no versioning *policy* — only a nullable set passed at construction. `[RUN]` + `[STATIC]`
- **P3-5** `handler.py` `BehaviorEventHandler` lost its docstring and now has a bare `class BehaviorEventHandler:` followed by whitespace — a cosmetic artifact of the same botched edit as P0-2. `[STATIC]`
- **P3-6** `evidence_bundel.py` is misspelled (should be `evidence_bundle.py`) and duplicates `NonEmptyString` rather than importing it from `evidence_ref.py`. `[STATIC]`
- **P3-7** Module-level inconsistency: `statistics/confidence.py` uses tabs; the rest of the codebase uses 4 spaces. `[STATIC]`

---

## 12. Design Contradictions and Unresolved Questions

### 12.1 Contradictions

1. **Two complete implementations of one component, and the good one is dead.** `memory/gate.py` (root, correct, unreachable) vs `src/ai_eval_platform/memory/gate.py` (shipped, broken). The tests target the dead one. This must be resolved by deletion, not by reconciliation.

2. **Two evidence indexes with different schemas.** `evidence_records` (populated, queried by `PriorEvidenceProvider`) and `persisted_memory_records` (never created, never written, queried by nobody). Both model "historical evidence"; `ReasonKind` and `MemoryEvidenceRecord._ALLOWED_KINDS` coincidentally contain the same four strings.

3. **"Historical evidence influences planning" is claimed twice, achieved twice, and both are inert.** `PriorEvidenceProvider` → `RiskEvidence` → `_evidence_requirements` **does** create real requirements — but only from `source ∈ {signal, rca_finding}` rows in `evidence_records`, with `requirement_type` taken from `evidence_kind`, which for signals is one of `observation|quantitative|pattern|error`. So an agent with a `pattern`-kind signal gets a requirement of type `pattern` — which **no dataset declares coverage of** (`DatasetDescriptor.requirement_types_covered` uses names like `answer_correctness`, `groundedness`). **Result: evidence-derived requirements are structurally almost certain to produce coverage gaps and a `blocked` plan.** This is a live semantic bug, not a design gap. `[STATIC]` — verified by reading `_signal_evidence_kind` (`monitoring_integration.py`) against `strategies.py` requirement types.

4. **`EvidenceBundle` names a baseline and forbids baseline evidence.** §7.6.

5. **`PolicyDecision` has no evidence reference column**, while the brief requires decisions to cite evidence. `policy_decisions` links to `event_id` and `run_id` only. A decision cannot point at the `EvidenceBundle` it was based on because (a) bundles are not persisted and (b) there is no FK.

6. **`plan.policy_version` is a free-floating string, disconnected from `policy_versions`.** `DEFAULT_POLICY_VERSION = "1.0.0"` is a module constant. `policies`/`policy_versions` tables exist with `content_hash`. Nothing links them. A plan records a version identifier for a policy that cannot be resolved.

7. **`change_completeness` is self-declared and steers the plan status.** `_status` returns `draft` unless `completeness == "complete"`. So an agent platform can upgrade its own plan from `draft` to `ready` by asserting `completeness="complete"`. `ChangeAnalyzer._completeness` computes it — but `PlanRequest` accepts any `ChangeDescription` from any caller, and nothing forces it through `ChangeAnalyzer`.

### 12.2 Unresolved questions (evidence insufficient)

1. **Does `ON CONFLICT (event_id) DO NOTHING` behave identically on PostgreSQL 17 and SQLite for the documented dual-conflict case?** The docstring claims "verified on PostgreSQL 17 and SQLite", but the PostgreSQL tests self-skip here. **Cannot be resolved without a PostgreSQL instance.** This is the single highest-value experiment to run.

2. **Does concurrent ingestion respect `uq_event_run_sequence`?** `next_sequence_number` allocates from `max()+1` with a single-writer caveat in the docstring. Under two consumers on the same `run_id`, the constraint is the only arbiter; whether the resulting `IntegrityError` is classified as retryable (it is: `IntegrityError` → DLQ, `_is_duplicate_event` requires `"event_id" in message`, so a sequence conflict → **DLQ**, permanently dead-lettering a valid event). **Unresolved; needs a real concurrency test.**

3. **Are there Kafka offset-commit ordering bugs under rebalance?** `retry_consumer.py` and `retry_dispatcher.py` are 242 + 371 lines, unit-tested against fakes. Real broker behaviour (rebalance, `max.poll.interval`) is untested. `[LIMITATION]`.

4. **Does the RCA hypothesis ranking produce stable, non-degenerate rankings on realistic evidence?** Two end-to-end tests pass on synthetic data. No evaluation of ranking quality exists. **Unresolved.**

5. **Is `PersistedSignal` projection idempotent when the projector's output changes (`projection_version` bump)?** The unique key includes `projection_version`, so a bump creates a second observation and a second base signal for the same event. That looks intentional but no migration/backfill story exists. **Unresolved.**

---

## 13. Recommended Minimal Architecture

The recommendation is deliberately **smaller** than the brief. The goal is one honest, auditable, fully-tested vertical slice — not breadth.

### 13.1 Keep (and do not rewrite)

| Component | Why keep |
|---|---|
| `schemas/events/*` + `ingestion/` + `delivery_classifier` + `retry_*` + `dlq` | Correct, well-tested, honest. The retry/DLQ reasoning is genuinely good. |
| `storage/models.py` + `repositories.py` + `session_scope()` | Right transaction ownership. The flush-only discipline is the correct call. |
| `monitoring/observations` + base-signal projection + `evidence_records` | This *is* the evidence foundation. |
| `analysis/` + `statistics/` | Strongest code in the repo. |
| `root_cause/` | The best-designed module. Keep the causal contract exactly as-is. |
| `planning/` + `routing/` | Deterministic, tested, and the `plan_id` design is right. |
| `run_lifecycle.py` claim/lease | Correct recovery design. |

### 13.2 Delete

- `memory/gate.py` at the repo root (the dead correct copy) **after** porting its three methods into `src/`.
- Every 0-byte `.py` file under `src/`, `ml/`, `batch/`, `sdk/`, `producers/`.
- `contract/evidence/collection.py` (unimportable) unless implemented this phase.
- `OutboxEvent` model + repository + `migrations/0004_outbox_events.sql` — until there is a second consumer that needs durable publication.
- `src/ai_eval_platform/scratchpad/`, `scratchpad/` (root), `ai_evaluation_platform/`, `ai_agent_evaluation/`.
- Empty `.github/workflows/{deploy,evaluation}.yml`.
- The ~20 root `.md` architecture documents, moved into `docs/design/` with a header stating **"DESIGN — NOT IMPLEMENTED"**.

### 13.3 Add — the minimum for a credible platform

```
┌────────────────────────────────────────────────────────────────────┐
│  1 change declaration  ──► ChangeAnalyzer ──► ChangeDescription     │
│                                                  │                  │
│  2 routing ──► DatasetSelection ─────────────────┤                  │
│  3 historical evidence (evidence_records, filtered) ─┤              │
│                                                  ▼                  │
│  4 EvaluationPlanner ──► EvaluationPlan ──► PERSIST (evaluation_plans)
│                                                  │                  │
│  5 EXECUTE the plan: for each selected dataset_version, run the     │
│    existing evaluation runner → evaluation_runs + evaluation_results │
│    (this is the missing link; the runner already exists)            │
│                                                  │                  │
│  6 EvidenceBundle: collect evidence_records for BOTH versions,       │
│    validate schema + provenance + version association → PERSIST      │
│                                                  │                  │
│  7 DecisionService: evaluate a versioned, hard-coded rule set over   │
│    the bundle → PolicyDecision (allowed | blocked | review)         │
│    + reason + evidence_ids  → PERSIST                                │
│                                                  │                  │
│  8 READ API: GET /plans/{id}, GET /decisions/{id}                   │
└────────────────────────────────────────────────────────────────────┘
```

Note what is **not** in this diagram: Kafka (optional transport, already abstracted behind `RecordSource`), an LLM (nothing needs one), ML (nothing needs one), partial deployment (needs a deployment target that does not exist).

**On the Memory Gate specifically.** After P0-1..P0-3 are fixed, the *minimum honest* integration is:

1. Unify on **one** evidence store (`evidence_records`). Delete `persisted_memory_records`.
2. `MemoryGate` takes an injected `LLMAdapter`; the default is `None` → `GateDecision(rationale="Memory Gate not configured; baseline plan used.")`.
3. Gate candidates are persisted as **`evaluation_plan_suggestions`** rows with `(plan_id, candidate, evidence_ids, status ∈ {proposed, accepted, rejected, executed, useful}, rejection_reason)`. This satisfies the brief's "record which evidence influenced a proposal and whether it was accepted, rejected, executed, or useful" without letting the LLM touch requirements.
4. **A test asserts the gate cannot change `plan.requirements`.** That is the safety property that actually matters.

**Do not** wire the gate into requirement generation. The current advisory-only design is correct; it just needs to be real.

### 13.4 What a simpler design achieves

The brief asks whether a simpler design reaches the same goal. **Yes, for three components:**

| Component | Simpler equivalent | Saving |
|---|---|---|
| Kafka | The `RecordSource` / `ConfirmedProducer` protocols already hide the broker. A `PostgresQueueRecordSource` polling an `ingest_queue` table gives the same at-least-once + dedupe semantics at this scale, with zero operational cost. | Removes a 2-service local topology and ~1,000 lines of retry/DLQ plumbing from the *critical path* (keep it, don't require it). |
| Transactional outbox | Not needed. There is one writer and one reader. | Removes a table, a migration, a repository, and a false claim. |
| LLM in the Memory Gate | Deterministic "recurrence rule": if ≥N prior `blocked` decisions exist for the same `(agent_id, component, change_type)`, propose the historical failing requirement. No LLM, no key, no cost, fully reproducible, and satisfies "historical evidence actually influences planning" *better* than an LLM would. | Removes an external dependency and makes the capability testable. Keep the `LLMAdapter` seam for a future optional provider. |

The third point is the most valuable recommendation in this audit: **the Memory Gate's value is in the retrieval-and-validation pipeline, not in the LLM.** Everything the brief asks of it — relevance, provenance, recurrence, dataset constraints, duplicate suppression, accept/reject recording — is deterministic. The LLM is the *least* defensible part, and it is the only part that is broken.

---

## 14. Prioritized Roadmap

### Phase 0 — Correctness blockers (must precede everything)

| # | Task | Files | Acceptance |
|---|---|---|---|
| 0.1 | Remove the unused `planning.domain` import from `memory/gate.py:8` | 1 line | `python -c "from ai_eval_platform.memory.gate import MemoryGate"` succeeds; `python -m pytest -q` no longer errors at collection |
| 0.2 | Port `_parse_llm_output`, `_validate_candidates`, `_build_rationale` from root `memory/gate.py`; delete the root copy | `memory/gate.py` | `MemoryGate.evaluate` returns a decision; `tests/memory/test_gate.py` **passes unmodified** |
| 0.3 | Delete `_LLMWrapper` from `src/`; make `llm` a required injection with no working default; return an explicit "not configured" decision when absent | `memory/gate.py` | A test asserts that with no adapter, `candidates == ()` and the rationale contains "not configured"; another asserts no network module is imported |
| 0.4 | Delete every 0-byte `.py` under `src/`, `ml/`, `batch/`, `sdk/`, `producers/` (or replace with loud `NotImplementedError` stubs where the path is imported) | 42 `.py` files (28 + 14) | `find src ml batch sdk producers -name "*.py" -size 0` returns nothing; suite still green |
| 0.5 | Delete or implement `contract/evidence/collection.py` | 1 file | `import ai_eval_platform.contract.evidence.collection` succeeds or the file is gone |
| 0.6 | Fix `EvidenceBundle` to permit baseline-version evidence | 1 file | New test: a bundle with `baseline_version_id` set and one candidate + one baseline ref constructs; a bundle with a third version's ref is rejected |
| 0.7 | Resolve schema drift: either add Alembic with a generated initial revision, or delete `migrations/` and document `create_all()` | `migrations/` | A fresh database created by the documented procedure matches `Base.metadata` exactly |
| 0.8 | Move `PersistedMemoryRecord` onto the storage `Base` (or delete the memory index — preferred, per §13.3) | `memory/models.py` | `create_tables()` creates every table the code queries |

**Phase 0 gate:** `python -m pytest -q` exits 0 with **zero** collection errors, and `python -m pytest tests/memory -q` passes.

### Phase 1 — Minimal end-to-end reliable path

| # | Task | Acceptance |
|---|---|---|
| 1.1 | Add `evaluation_plans` table + `EvaluationPlanRepository` (idempotent insert on `plan_id`, stores `model_dump()`) | Planning twice with identical input yields one row; different input yields two |
| 1.2 | Add `POST /changes` (declares a `ChangeDescription` + agent snapshot) and `POST /changes/{id}/plan` | HTTP round trip returns a persisted `plan_id`; `GET /plans/{id}` returns the identical plan |
| 1.3 | Add `deploy/docker-compose.yml` (postgres only) + `.env.example` + `[project.scripts]` (`ai-eval-api`) | `docker compose up -d && ai-eval-api` serves `/health/ready` with 200 |
| 1.4 | Implement **plan execution**: for each `plan.selected_dataset_version_ids`, run the existing `EvaluationRunner`, write `evaluation_runs` + `evaluation_results`, link to the plan | A plan with 2 datasets produces 2 `evaluation_runs` linked to the plan; `GET /plans/{id}` reports execution status |
| 1.5 | Fix P2-1 (dataset identity/version conflation) and add the "unrouted version" limitation | `test_routing_and_planning_agree_on_valid_dataset` updated to assert the corrected semantics |
| 1.6 | Fix P2-3 (`RepositoryError` → DLQ, or auto-create the `Run`) | A test posts an event for an unknown `run_id` and asserts the documented outcome |
| 1.7 | Fix the evidence-derived requirement-type mismatch (§12.1 item 3) | Evidence-derived requirements are mappable to declared `requirement_types_covered`, or are reported as an explicit unmappable limitation rather than a coverage gap |

**Phase 1 gate:** one command starts the stack; one HTTP call creates a change; one HTTP call produces and persists a plan; execution produces `evaluation_runs`; **all verified with a real PostgreSQL**, not SQLite.

### Phase 2 — Historical feedback and Memory Gate integration

| # | Task | Acceptance |
|---|---|---|
| 2.1 | Unify on `evidence_records`; delete `persisted_memory_records` | Only one evidence table remains; `PriorEvidenceProvider` and the gate read the same source |
| 2.2 | Add `evidence_bundles` + `evidence_bundle_items` persistence with schema/provenance/version validation | A bundle containing an evidence ref for a version not in the plan is rejected with a specific error |
| 2.3 | Add `evaluation_plan_suggestions` with the `{proposed, accepted, rejected, executed, useful}` lifecycle and a rejection reason | Each gate candidate produces exactly one suggestion row; rejection reasons are non-empty |
| 2.4 | Implement the deterministic recurrence rule (§13.4) as the non-LLM path | With 3 prior `blocked` decisions on the same `(agent, component, change_type)`, the gate proposes the historical failing requirement; with 0, it proposes nothing |
| 2.5 | Add a **safety test**: the gate can never alter `plan.requirements` | A gate returning an over-broad candidate leaves requirements byte-identical |
| 2.6 | Wire `policies`/`policy_versions` to `plan.policy_version` with `content_hash` verification | A plan referencing an unknown policy version is refused or flagged |

**Phase 2 gate:** a plan is measurably different *in its persisted suggestion rows and limitations* when historical evidence exists, and provably identical *in its requirements*.

### Phase 3 — Advanced analysis and decisions (not partial deployment)

| # | Task | Acceptance |
|---|---|---|
| 3.1 | Implement `DecisionService`: a versioned, hard-coded rule set over a validated bundle producing `allowed / blocked / review` + `reason` + `evidence_ids` | Same bundle + same policy version ⇒ byte-identical decision; a decision references its bundle and policy content hash |
| 3.2 | Add `policy_decisions.evidence_bundle_id` FK | Every decision row resolves to a bundle |
| 3.3 | Add decision reproducibility test: replaying a stored decision from stored inputs reproduces the outcome | Fails if any non-determinism (clock, RNG, dict order) leaks in |
| 3.4 | Add calibration metrics (Brier, ECE) *only if* labelled confidences exist in `evaluation_results` | Metric refuses to compute without labels rather than returning 0 |
| 3.5 | Replace `DriftDetector`'s delta heuristic with a real two-sample test (KS or χ²) — **or** rename the signal to `tool_usage_delta` and stop calling it drift | `grep` for `ks_2samp` exists, or no code claims "drift" |
| 3.6 | Fix P2-2 (`minimum_samples` on observations) | Test: 2 tools × 100 observations passes; 10 tools × 3 observations is refused |

**Phase 3 gate:** `GET /decisions/{id}` returns a decision that cites a persisted bundle, a policy content hash, and reproducible reasons; replaying it reproduces the outcome.

### Future work — only when justified by a concrete need

- **Kafka as the default transport.** Justify only if event volume exceeds what a Postgres queue can absorb, or if a second independent consumer appears. The protocols already allow it; do not make it required.
- **Partial deployment.** Blocked on a deployment target that does not exist. Requires: a component inventory with independent versions, an environment-state registry, and a per-change evidence model. See §8.4 and §15 Phase 3 note.
- **LLM-assisted hypothesis generation in RCA.** Only after Phase 3, only as a *suggestion* source, and only with the same `proposed/accepted/rejected` audit trail as the Memory Gate. Never as the causal authority.
- **Isolation forest / trained anomaly models.** Only after a labelled baseline exists and the deterministic detectors have demonstrated false-positive rates worth improving.
- **Multi-tenant security (`security/*`).** Currently empty. If the platform is ever exposed beyond localhost, `authorization.py` and `pii.py` become P0.

---

## 15. Acceptance Criteria Summary

| Phase | The phase is done only when… | Explicitly **not** required |
|---|---|---|
| **0** | `python -m pytest -q` exits 0 with no collection errors; `tests/memory` passes unmodified; no 0-byte `.py` remains under `src/`; a fresh DB from the documented procedure matches `Base.metadata`; the Memory Gate cannot claim to have an LLM when it has none | Any new capability. This phase only removes lies and restores intent. |
| **1** | With `docker compose up -d` and one console script, an HTTP client can: declare a change → receive a persisted `plan_id` → retrieve the identical plan → trigger execution → see `evaluation_runs` linked to the plan. Verified against **real PostgreSQL**, with the PostgreSQL integration tests **executing, not skipping**. | Kafka. An LLM. ML. Any decision layer. |
| **2** | A plan produced with historical evidence differs from one produced without it in its **persisted suggestion rows**, and is **byte-identical in `requirements`**. Every suggestion row has a terminal status and a recorded reason. Evidence bundles validate provenance and version association or are rejected. | Any change to the LLM's authority. The gate remains advisory. |
| **3** | `GET /decisions/{id}` returns `allowed`/`blocked`/`review` with a `reason`, a persisted `evidence_bundle_id`, and a `policy_version` content hash. Replaying the stored inputs reproduces the outcome exactly. Negative tests prove that a missing/incomplete/stale bundle cannot produce `allowed`. | Partial deployment. Deployment execution of any kind. |

---

## 16. Final Verdict

### What is feasible now (high confidence)

- **A genuinely good observation-and-analysis platform.** Ingestion, idempotency, projection, signals, evidence, statistics, RCA, and the read API are real, tested (1015 passing tests), and correctly reasoned. The statistical layer would survive review by someone who knows statistics. The RCA domain contract is better than most commercial equivalents: it makes unjustified causal claims unrepresentable.
- **Deterministic evaluation planning.** `EvaluationPlanner` + `DatasetMatcher` + `ChangeAnalyzer` are correct, reproducible, and well-covered. Persisting and exposing them is a small, high-value increment.
- **Fixing the Memory Gate.** The correct implementation already exists in the repository. This is a port plus three deletions, not a build. The five P0 items are a day of work and they convert the most-emphasized capability in the brief from "broken and hidden" to "working and honest".

### What is feasible later (conditional)

- **Policy decisions**, *after* plan persistence and bundle persistence exist, because a decision without a persisted bundle is not auditable and therefore not a decision.
- **Calibration and classification metrics**, *after* labelled predictions exist in `evaluation_results`.
- **Real drift statistics**, *after* the observation-count bug is fixed and a baseline window exists.
- **LLM assistance anywhere**, *after* the deterministic path is complete and the LLM's output is validated against it. The current order is inverted: the LLM path exists (as a fake) and the deterministic validation around it does not.

### What should not be built yet

- **Partial deployment.** The brief's own warning applies precisely: the evaluation report can be divided into sections, but there is no deployment target, no component model, no environment state, and no per-change evidence. Building it would mean inventing a deployment system solely to gate it. Postpone until a real deployable unit and environment exist.
- **Kafka as a hard dependency.** The transport abstraction is right and should stay; requiring a broker to demonstrate the platform is wrong for a zero-budget, weak-laptop constraint.
- **A real LLM integration.** Nothing in the platform's value proposition requires one, and adding a paid API conflicts with the stated constraints. The `LLMAdapter` seam should exist and be empty.
- **Trained ML models.** Nothing to train on yet; the deterministic detectors are honest about being thresholds.

### The one-line judgement

**The engineering is real where it is finished and the claims are inflated where it is not.** The fastest route to a project that is genuinely impressive — rather than impressive-looking — is to **delete the empty and broken half, finish the Memory Gate from the copy that already exists, and connect planning to execution to a persisted decision.** That is roughly Phase 0 + Phase 1 + Phase 3.1–3.3, and it is achievable by a single student on a weak laptop with no paid services.

---

## Appendix A — Commands actually executed

```bash
# Environment
python --version                          # Python 3.12.0
python -c "import pydantic, sqlalchemy"   # pydantic 2.13.4, SQLAlchemy 2.0.51
python -m pytest --version                # pytest 9.1.1

# The project's natural command — FAILS at collection
python -m pytest -q
#   ImportError: cannot import name 'MemoryGate' from partially initialized module ...
#   Interrupted: 1 error during collection
#   1 skipped, 1 warning, 1 error in 27.49s

# With the broken module excluded — PASSES
python -m pytest -q --ignore=tests/memory/test_gate.py
#   1015 passed, 21 skipped, 1 warning in 64.69s

# Skip reasons
python -m pytest -q --ignore=tests/memory/test_gate.py -rs
#   20x "DATABASE_URL not configured", 1x "confluent-kafka is not installed"

# Per-subsystem
python -m pytest tests/planning -q        # 135 passed in 0.67s
python -m pytest tests/routing -q         #  52 passed in 0.23s
python -m pytest tests/statistics -q      #  31 passed in 5.63s
python -m pytest tests/ingestion -q       # 132 passed in 3.16s
python -m pytest tests/analysis -q        # 121 passed in 5.93s
python -m pytest tests/evaluation -q      # 107 passed in 3.58s
python -m pytest tests/storage/test_rca_end_to_end.py -q            # 2 passed in 4.70s
python -m pytest tests/storage/test_evaluation_run_comparison.py -q # 37 passed in 8.53s

# Import probes
python -c "import ai_eval_platform.planning; from ai_eval_platform.memory.gate import MemoryGate"
#   planning OK 55 / gate after planning OK
#   has _parse_llm_output: False / _validate_candidates: False / _build_rationale: False
python -c "from ai_eval_platform.memory.gate import MemoryGate"
#   ImportError: circular import
python -c "MemoryGate(...).evaluate(...)"
#   AttributeError: 'MemoryGate' object has no attribute '_parse_llm_output'
python -c "import ai_eval_platform.contract.evidence.collection"
#   ModuleNotFoundError: No module named '...analysis_outcome'

# Structural sweeps
find src -name "*.py" -size 0            # 28 empty modules
find src ml batch sdk producers configs schemas .github -type f -size 0 | wc -l   # 49
find ml batch sdk producers -name "*.py" -size 0 | wc -l                          # 14
grep -rnoE "\b(brier|ece_score|log_loss|roc_auc|auroc)\b" --include=*.py src     # no output
grep -rn "@router\.\|@app\." src         # 6 GET routes, no POST/PUT
grep -rn "__main__\|if __name__" src sdk producers batch ml   # zero hits
```

## Appendix B — What could **not** be verified

| Claim | Why not | What would verify it |
|---|---|---|
| `ON CONFLICT (event_id) DO NOTHING` semantics on PostgreSQL | No `DATABASE_URL`; 20 tests skipped | `DATABASE_URL=... pytest tests/integration tests/storage/test_postgres_integration.py` |
| `uq_event_run_sequence` under concurrent writers | No PostgreSQL | Concurrent-insert test against a real server |
| Kafka offset/commit/rebalance behaviour | No broker, `confluent-kafka` not installed | `docker compose up kafka` + `pytest tests/integration/test_real_kafka_integration.py` |
| Migration 0001–0004 apply cleanly to a real PostgreSQL | No server | `psql -f migrations/0001...` in sequence on a scratch DB |
| RCA ranking quality on realistic evidence | No realistic dataset in-repo | A labelled regression corpus with known root causes |
| Any external API behaviour | No API keys, and no code makes external calls | n/a — by design |

**No benchmark, performance, or throughput numbers are reported in this audit, because none were measured.**
