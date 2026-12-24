# R10 Phase 1 — plan (awaiting owner "go")

Date (UTC): 2026-12-19. Scope: evaluator identity (manifest), run-reuse fix, typed measurement failures. No source or test file has been modified. The only command run besides reads is the baseline full suite (read-only, see §8).

## 0. What I read, and confirmed facts

| Claim in the prompt | Verified at | Result |
|---|---|---|
| `evaluator_version` is a constructor default | `evaluation/plan_executor.py:313` (`"plan-executor-1.1"`), written at `:570` | confirmed |
| No judge model id, prompt hash, decoding, truncation or raw reply persisted | `evaluation/evaluators/groundedness.py:106-113` stores only `context_items`, `context_item_ids`; `storage/models.py:646-704` has no such columns | confirmed |
| Judge prompt is built inline | `evaluation/engines/groundedness_judge.py:131-160` (`_build_prompt`) | confirmed |
| `_completed_run` ignores evaluator identity and reuses any completed run when `reusable` is empty | `evaluation/plan_executor.py:801-824`, condition at `:820` | confirmed |
| Empty `reusable` happens on the real resume path | `release/service.py:928-946` `_resumable_run_ids` returns `()` whenever any recorded run is missing or not completed (all-or-nothing); `:833-840` then calls `executor.resume(evaluation_run_ids=())` | confirmed, and this makes the bug reachable in production, not only in theory |
| Failures distinguished only by `type(exc).__name__` | `groundedness.py:71-77`, `semantic_similarity.py:52-58`, `runner.py:72-110`, mapped to `failure_category` at `result_mapper.py:75` | confirmed |
| frozenset hashing bug fixed in policy engine | `policy/engine.py:158` (`ungated_metrics: frozenset`), sorted serializer at `:226`, `canonical_json` at `:621-626` | confirmed; I reuse the same canonical JSON rule |

## 1. Files to change or add

### Added

| File | Why |
|---|---|
| `src/ai_eval_platform/evaluation/manifest.py` | `EvaluatorManifest` (pydantic, `frozen=True`, `extra="forbid"`), `PreprocessingPolicy`, `canonical_manifest_json`, `manifest_hash`, `evaluator_set_hash`, `manifest_for(evaluator)`, `provider_host(url)` |
| `src/ai_eval_platform/evaluation/failures.py` | `MeasurementFailureKind` StrEnum and `failure_kind_of(exc)` |
| `src/ai_eval_platform/migrations/0018_evaluator_identity.sql` | new table + two columns (§3) |
| `tests/evaluation/test_evaluator_manifest.py` | manifest model, hashing, subprocess PYTHONHASHSEED test, round-trip, no-secret host, per-evaluator manifests |
| `tests/evaluation/test_groundedness_prompt_template.py` | byte-for-byte prompt characterization, truncation attributes, raw reply |
| `tests/evaluation/test_measurement_failure_kinds.py` | one test per failure kind, end to end through the evaluator and persisted payload |
| `tests/evaluation/test_plan_executor_reuse.py` | Item 2 failing-first tests and the keep-reusing test |
| `tests/storage/test_evaluator_manifest_repository.py` | insert, idempotent re-insert, payload mismatch fails closed, hash/payload mismatch fails closed |
| `docs/reports/R10_phase1.md` | final report |

### Changed

| File | Change |
|---|---|
| `evaluation/engines/groundedness_judge.py` | `GROUNDEDNESS_PROMPT_TEMPLATE` constant + `PROMPT_TEMPLATE_HASH`; `_build_prompt` renders the template; new `judge(answer, context) -> JudgeVerdict(score, raw_reply, truncation)`; `evaluate()` kept and returns `judge(...).score` (unchanged contract); `GroundednessJudgeError` gains `failure_kind` and optional `raw_reply`; `manifest()` describing model, host, decoding, limits; `IMPLEMENTATION_VERSION`, `TRUNCATION_POLICY_VERSION` constants. Scoring, parsing, limits and the prompt text do not change. |
| `evaluation/engines/protocols.py` | `EngineError` gets a `failure_kind` attribute (constructor keyword, class default); `EngineTransportError` default `PROVIDER_ERROR`, `EngineResponseError` default `INVALID_OUTPUT`. No new exception classes (§6 decision D3). |
| `evaluation/engines/openai_compatible.py` | `_JsonClient.post` marks timeouts (`TimeoutError`/`socket.timeout`, or `URLError` whose reason is a timeout) as `failure_kind=TIMEOUT`; HTTP status and other network errors stay `PROVIDER_ERROR`; non-JSON / empty / malformed bodies stay `EngineResponseError` (`INVALID_OUTPUT`). Chat model and embedder expose `provider_host` (host[:port] only). |
| `evaluation/engines/embedding_similarity.py` | expose the embedder for the manifest (already has `.embedder`); no behaviour change |
| `evaluation/domain.py` | `EvaluationMeasurement.failure_kind: MeasurementFailureKind \| None = None` (appended, defaulted); `__post_init__` rejects `failure_kind` on a SUCCESS measurement |
| `evaluation/evaluator.py` | no abstract change: `manifest` stays optional on the base class so existing subclasses and duck-typed evaluators keep working; `manifest_for` reads it with `getattr` and derives the fallback (§6 D1) |
| `evaluation/evaluators/{exact_match,latency,tool_usage,retrieval,citation}.py` | `IMPLEMENTATION_VERSION` constant + `manifest` (deterministic, no model) |
| `evaluation/evaluators/groundedness.py` | `manifest`; uses `judge()` when the function provides it, persisting `raw_judge_reply` and `truncation` in metadata; records `failure_kind` on every non-success path |
| `evaluation/evaluators/semantic_similarity.py` | `manifest`; `failure_kind` on every non-success path; value semantics unchanged (no clamp, report-only item) |
| `evaluation/result_mapper.py` | `measurement_to_result(..., evaluator_manifest_hash=None)`; adds `failure_kind` to the metrics payload when set |
| `evaluation/runner.py` | generic exception path carries `failure_kind_of(exc)` |
| `evaluation/service.py` | resolves each evaluator's manifest, ensures manifest rows, stamps `evaluator_manifest_hash` on every result |
| `evaluation/plan_executor.py` | computes the evaluator-set hash for the plan's metrics; ensures manifest rows; stores `evaluator_set_hash` on the new `EvaluationRun`; `_completed_run` fixed (§4) |
| `storage/models.py` | `EvaluatorManifest` model; `EvaluationRun.evaluator_set_hash`; `EvaluationResult.evaluator_manifest_hash` |
| `storage/repositories.py` | `EvaluatorManifestRepository.ensure(manifest_hash, payload)` (fail-closed, §2.5) |
| `migrations/expectations.json` (packaged) | `0018` entry (§3) |
| `README.md`, `STATUS_REPORT.md` | short pointer to the R10 Phase 1 report and the new table/columns (documentation instead of code comments) |

Not touched: root `migrations/`, `release/fixture.py` (see risks), policy engine, statistics, API routers, entrypoints.

## 2. Item 1 — manifest

### 2.1 Fields (`EvaluatorManifest`, `frozen=True`, `extra="forbid"`)

| Field | Type | Groundedness | Semantic similarity | Deterministic evaluators |
|---|---|---|---|---|
| `manifest_schema_version` | `Literal["evaluator-manifest/1"]` | same | same | same |
| `metric_name` | `str` (min 1) | `groundedness` | `semantic_similarity` | own metric |
| `implementation_version` | `str` (min 1), class constant | `groundedness/1` | `semantic_similarity/1` | e.g. `exact_match/1` |
| `engine_kind` | `Literal["deterministic","llm_judge","embedding","undeclared"]` | `llm_judge` | `embedding` | `deterministic` |
| `model_id` | `str \| None` | judge model name, or `None` if the injected model exposes none | embedding model name or `None` | `None` |
| `provider_host` | `str \| None` | host[:port] of base URL | host[:port] | `None` |
| `prompt_template_hash` | `str \| None` (64 hex) | sha256 of `GROUNDEDNESS_PROMPT_TEMPLATE` UTF-8 | `None` | `None` |
| `decoding` | `Mapping[str, str\|int\|float\|bool\|None]` | `{"temperature": 0.0, "max_tokens": 8}` | `{}` | `{}` |
| `preprocessing` | `PreprocessingPolicy` (frozen, forbid) | see below | `policy_version="none"` | `exact_match`: `normalizations={"nfkc","casefold","strip_edge_punctuation_and_space","collapse_whitespace"}`; others `none` |
| `output_schema_version` | `str` | `unit_interval_score/1` (number in [0,1], `%` accepted, JSON keys `score/groundedness/value/rating`) | `cosine_similarity/1` (range [-1,1], unclamped) | e.g. `boolean_pass/1`, `latency_ms/1`, `recall_ratio/1` |

`PreprocessingPolicy`: `policy_version: str`, `max_context_items: int | None`, `max_context_chars: int | None`, `max_answer_chars: int | None`, `normalizations: frozenset[str]`. Groundedness: `groundedness-truncation/1`, 20, 6000, 6000, `{"collapse_whitespace_per_context_item","strip_answer"}`.

Excluded on purpose: API key (credential), full base URL and path/query (may carry secrets), request timeout (changes whether a call fails, not the value measured; failures are typed separately). `provider_host` is built with `urllib.parse.urlsplit`: lowercase `hostname` plus `:port` when explicit; userinfo, path, query and fragment are dropped.

### 2.2 Canonical hashing rule

```
payload = manifest.model_dump(mode="json")      # frozensets -> sorted lists via field_serializer
canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False)
manifest_hash = sha256(canonical.encode("utf-8")).hexdigest()
```

No `default=` fallback: an unserializable value raises instead of being stringified. Every set-like field is a `frozenset` with a serializer returning `sorted(...)`. Mapping keys are ordered by `sort_keys`.

Evaluator-set hash: `sha256(canonical_json({metric_name: manifest_hash for each evaluator used for the plan's declared metrics}))`. It covers the metrics actually measured by the run, not every configured evaluator, so adding an unrelated evaluator does not invalidate reuse.

### 2.3 Prompt template

`GROUNDEDNESS_PROMPT_TEMPLATE` is the exact current line list joined with `\n`, with `{answer}` and `{context}` placeholders, rendered with `str.format`. Braces inside the answer or context are substituted values, so `format` does not interpret them. A characterization test records the exact prompt produced by the current `_build_prompt` for a fixed input (including braces, long answer, multi-item context) as a literal, and asserts the refactored output is identical byte for byte. I capture the literal from the current code before refactoring.

### 2.4 Truncation attributes (stored under `metrics["truncation"]`)

Measured after whitespace normalization, because normalization is not truncation:

- `original_context_chars`: sum of lengths of all non-empty normalized context items;
- `effective_context_chars`: sum of lengths of the items placed in the prompt;
- `context_items_dropped`: non-empty normalized items not placed in the prompt (beyond `max_context_items` or after the char budget ran out);
- `original_answer_chars`: `len(answer.strip())`; `effective_answer_chars`: after the 6000-char cut;
- `truncated`: true if any item was dropped or cut, or the answer was cut;
- `truncation_policy_version`: `groundedness-truncation/1`;
- `evidence_retained`: `"unknown"`.

`metrics["raw_judge_reply"]`: the model's reply string, capped at 512 characters, with `metrics["raw_judge_reply_chars"]` holding the original length. Also stored on `INVALID_OUTPUT` failures, because an unreadable reply is the evidence of the failure.

### 2.5 Persistence fail-closed rule

`EvaluatorManifestRepository.ensure(hash, payload)`:
1. recompute the hash from the payload; mismatch → `EvaluatorManifestIntegrityError`;
2. row exists → compare canonical JSON of stored payload with the new one; different → `EvaluatorManifestIntegrityError` (same as `ensure_policy_version` `policy/engine.py:1332-1372`);
3. otherwise insert inside a savepoint; on `IntegrityError` (concurrent insert of the same hash) re-read and apply rule 2.

## 3. Migration 0018 (`src/ai_eval_platform/migrations/0018_evaluator_identity.sql`)

```sql
CREATE TABLE IF NOT EXISTS evaluator_manifests (
    manifest_hash VARCHAR(64) NOT NULL,
    metric_name VARCHAR(100) NOT NULL,
    implementation_version VARCHAR(100) NOT NULL,
    payload JSON NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (manifest_hash)
);
CREATE INDEX IF NOT EXISTS ix_evaluator_manifests_metric_name
    ON evaluator_manifests (metric_name);

ALTER TABLE evaluation_runs
    ADD COLUMN IF NOT EXISTS evaluator_set_hash VARCHAR(64);
CREATE INDEX IF NOT EXISTS ix_evaluation_runs_evaluator_set_hash
    ON evaluation_runs (evaluator_set_hash);

ALTER TABLE evaluation_results
    ADD COLUMN IF NOT EXISTS evaluator_manifest_hash VARCHAR(64)
    REFERENCES evaluator_manifests (manifest_hash) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_evaluation_results_evaluator_manifest_hash
    ON evaluation_results (evaluator_manifest_hash);
```

Additive and nullable. Existing rows keep NULL, which Item 2 treats as never reusable. The table is global, not tenant-owned, like `policy_versions`: a manifest describes an instrument, not tenant data. The file has no SQL comments, per the no-comments rule; the rationale goes in the report. `expectations.json` gets `0018` with its checksum computed by `discovery.read_migration`, objects: table `evaluator_manifests`, index `ix_evaluator_manifests_metric_name`, columns `evaluation_runs.evaluator_set_hash` and `evaluation_results.evaluator_manifest_hash`, the two new indexes.

## 4. Item 2 — reuse fix

`_completed_run` becomes: return `None` immediately if `reusable` is empty; otherwise reuse a row only if `status == "completed"`, the pair matches, `evaluation_run_id in reusable`, and `row.evaluator_set_hash is not None and == current_set_hash`. Runs created before 0018 have NULL and are never reused.

Behaviour change to note: when the release service discards a partial prefix (`_resumable_run_ids` → `()`), the executor now re-evaluates every pair instead of picking up whichever completed runs exist. That is the intended fix; it costs extra agent calls on resume after a partial failure.

## 5. Item 3 — typed failures

`MeasurementFailureKind`: `PROVIDER_ERROR`, `TIMEOUT`, `INVALID_OUTPUT`, `MISSING_INPUT`, `UNAVAILABLE_CONTEXT` (values lower-case strings).

| Situation | Status | failure_kind |
|---|---|---|
| model output missing (groundedness, semantic similarity) | UNAVAILABLE | MISSING_INPUT |
| criteria / expected output missing (semantic similarity) | UNAVAILABLE | MISSING_INPUT |
| no context source / no context text (groundedness) | UNAVAILABLE | UNAVAILABLE_CONTEXT |
| HTTP 4xx/5xx, connection refused, DNS, other OSError | ERROR | PROVIDER_ERROR |
| socket/read timeout | ERROR | TIMEOUT |
| non-JSON, no choices, empty message, malformed embedding, unreadable/out-of-range/non-finite judge score, non-numeric score | ERROR | INVALID_OUTPUT |
| judge refuses empty answer / empty context after normalization | ERROR | MISSING_INPUT / UNAVAILABLE_CONTEXT |
| any other exception without a kind | ERROR | key absent (unclassified) |

`EvaluationStatus` and `failure_category` keep their current values. Every non-success measurement keeps `value`, `score`, `passed` at `None`.

## 6. Decisions I made that you may want to override

- **D1 — duck-typed evaluators without a manifest.** About 10 test modules use stub evaluators that do not subclass `Evaluator`. `manifest_for` gives them a derived manifest: `engine_kind="undeclared"`, `implementation_version="undeclared:<module>.<qualname>"`. This keeps those tests unchanged and still produces a stable hash. A test asserts that every evaluator returned by `production_evaluators()` / `default_evaluators()` declares an explicit, non-`undeclared` manifest. Alternative: fail closed for undeclared evaluators. That would require editing many tests.
- **D2 — Item 3 scope.** Typed kinds are recorded for the two engine-backed evaluators (groundedness, semantic similarity) and the runner's exception path. The deterministic evaluators' UNAVAILABLE/ERROR paths (exact_match, latency, tool_usage, retrieval, citation) are listed for Phase 2. Tell me if you want them in this phase. It is mechanical: MISSING_INPUT/UNAVAILABLE_CONTEXT/INVALID_OUTPUT.
- **D3 — exception typing via an attribute, not new subclasses.** A new `EngineTimeoutError` subclass would change `failure_category` for timeouts from `EngineTransportError` to `EngineTimeoutError`, which contradicts "keep failure_category unchanged". So the kind is a typed attribute on the existing exception classes.
- **D4 — metrics payload shape.** `raw_judge_reply` and `raw_judge_reply_chars` at the top level; truncation attributes nested under `truncation`; `failure_kind` at the top level only when set.

## 7. Tests

### Failing-first tests (written and run before the corresponding fix)

| Item | Test | Expected failure today |
|---|---|---|
| 2 | execution A completes under evaluator set v1. Execution B, with evaluators whose explicit manifest differs (v2), calls `resume(evaluation_run_ids=())` for the same pair → must create new runs and invoke the agent | today reuses A's run (`second == first`, no new invoker calls) |
| 2 | same, but B passes A's run ids as `reusable` with set v2 | today reuses (id is in `reusable`) |
| 2 | run with `evaluator_set_hash` NULL (pre-0018) in `reusable` → not reused | written after the model column exists, before the reuse fix; fails then |
| 1 | manifest/hash/repository/template tests | fail with ImportError before the modules exist (recorded) |
| 3 | per-kind tests | fail with `AttributeError`/missing `failure_kind` before the change |

### Tests that keep passing to prove intent

- `test_resume_reuses_completed_runs_instead_of_asking_again` (`tests/evaluation/test_plan_executor.py:296`) is unchanged: same execution, same evaluator set, ids passed → still reused. A new explicit "same execution + same set hash → reused" test is added as required.
- `test_executor_records_the_bumped_evaluator_version` and `tests/release/test_evaluator_provenance.py` are unchanged: the `evaluator_version` string is kept.
- Existing `error_type` / `failure_category` assertions (e.g. `tests/evaluation/test_openai_compatible.py:432` expects `EngineTransportError`, `test_groundedness_judge.py:262-299`) are unchanged.

### Existing tests I expect to change

| Test | Change | Why intent is preserved |
|---|---|---|
| `tests/storage/test_models_and_tables.py:23` `EXPECTED_TABLES` | add `evaluator_manifests` | the test asserts the ORM registers exactly the declared tables; the new table is declared |
| `tests/storage/test_postgres_integration.py` (PG-only, skipped here) | same addition if it pins the table set | same reason; NOT TESTED without `DATABASE_URL` |

No other test changes expected. If one turns up during implementation, I will stop and list it with a reason before editing. I will not weaken an assertion.

### New tests (summary)

Manifest: frozen and forbid-extra; hash stability across two subprocesses with `PYTHONHASHSEED=1` and `=2` on a manifest with multi-element frozensets; `model_dump`/`model_validate` round trip gives an equal hash; changing the judge model, temperature, max_tokens, a limit, the template or the implementation version changes the hash; `provider_host` drops userinfo/path/query (a URL with `user:secret@` and `?api_key=` → manifest JSON contains neither); the evaluator-set hash is order-independent. Template: byte-for-byte characterization; score unchanged for the existing judge test inputs. Truncation: a no-truncation case, an item-count overflow, a char-budget overflow, an answer cut, with exact numbers. Repository: insert, idempotent re-insert, conflicting payload fails closed, payload/hash mismatch fails closed. Persistence: executor stores `evaluator_set_hash` on runs and `evaluator_manifest_hash` on results; manifest rows exist for each. Failures: one per kind (TIMEOUT via a monkeypatched `urlopen` raising `TimeoutError` and `URLError(socket.timeout())`, plus a real slow local stub server with a short timeout), each asserting status, `failure_kind`, and `score is value is passed is None`, both on the measurement and in the persisted `metrics` payload.

## 8. Baseline

Full suite run before any source or test change, with `DATABASE_URL` and all `KAFKA_*` unset (0 `KAFKA_*` variables):

`PYTHONDONTWRITEBYTECODE=1 python -m pytest -q --tb=short -rs -p no:cacheprovider` → `2360 passed, 99 skipped in 511.07s (0:08:31)`, `EXIT=0`, no FAILED/ERROR lines. TESTED AND PASSED.

The prompt stated 2357 passed, 99 skipped. My run has three more passes and the same number of skips. I did not investigate the difference. 2360/99 is the baseline used for comparison.

## 8a. Owner amendments (2026-12-19, "go")

1. Baseline recorded above before the first edit.
2. D1 accepted. Also: a run whose evaluator set contains any `engine_kind="undeclared"` manifest is never reusable (fail closed). If that breaks an existing test, stop and list it before editing.
3. D2 changed: the five deterministic evaluators are in scope. Every non-success path in every evaluator gets a `failure_kind`.
4. D3 and D4 accepted.
5. `EvaluationRun.metrics["evaluator_set"] = {metric_name: manifest_hash}` is stored alongside `evaluator_set_hash`. A test recomputes the hash from it.
6. A test that `evaluators_from_environment` with a configured judge and embedder yields manifests with non-null `model_id` and `provider_host`.
7. Migration 0018 is reported as: checksum/manifest/ORM parity TESTED on SQLite; applying the SQL NOT TESTED (no `DATABASE_URL`).

## 9. Risks and contradictions found

1. **"Migration 0018 on SQLite through the existing migration tests" does not apply the SQL.** Packaged migrations use PostgreSQL syntax (`ADD COLUMN IF NOT EXISTS`, `now()`) and no SQLite test executes them. SQLite schemas come from `Base.metadata.create_all`. On SQLite, what can be tested is: discovery/contiguity/checksum (`tests/migrations/test_discovery.py`, but its `MIGRATIONS` constant points at the root `migrations/`, line 26), manifest/checksum parity for the packaged directory (`tests/migrations/test_expectations.py:166`), and ORM parity. Applying 0018 is NOT TESTED without `DATABASE_URL`.
2. **The `0018` expectations entry will be hand-written.** `expectations.py` says entries are generated by applying to PostgreSQL and diffing the catalog. Without PostgreSQL I write it by hand. It is checked against a real catalog only in the PG suite (NOT TESTED).
3. **Resume cost.** Item 2 makes partial-prefix resumes re-invoke the agent for every pair (§4).
4. **Manifest is declared configuration only** (decision 2). A provider silently changing weights behind the same model id is not detected.
5. **Injected models without `model`/`provider_host`** (test fakes, custom adapters) produce `model_id=None` / `provider_host=None` under `engine_kind="llm_judge"`. The hash still covers prompt, decoding and limits, but two different unnamed models are indistinguishable.
6. **`release/fixture.py` (`FixtureAgentExecutor`) creates `EvaluationRun` rows with `evaluator_version="fixture-1.1"` and no set hash.** It has no `resume`, so the reuse fix does not affect it. Its runs will have NULL `evaluator_set_hash`. Left as is (test/demo executor); its results still get manifest hashes through `EvaluationService`.
7. **The set composition is not stored on the run.** Only the set hash is stored; the per-metric manifest hashes are recoverable from the run's results. Phase 2 may want an explicit `{metric: manifest_hash}` column.
8. **Report-only item (to verify during implementation, not fixed):** `metric_semantics.py:106-115` declares `semantic_similarity` in [0, 1], while `cosine_similarity` returns [-1, 1] (`engines/embedding_similarity.py:73`) and `SemanticSimilarityEvaluator` does not clamp. I will trace what the policy/statistics path does with a negative value and report it.
9. **Existing code comments.** Touched files already contain comments. I will not add new comments. Existing ones stay unless the code they describe is moved, in which case I move them unchanged.

## 10. Verification after the last change (planned)

Focused (`tests/evaluation tests/release tests/worker tests/migrations`), full suite, `python -m tools.packaging.import_check`, `ruff check --isolated --select F401,F821 --no-cache` on every changed file. Real PostgreSQL and Kafka: NOT TESTED unless `DATABASE_URL` is set (it is not set now).

**Stopping here. Waiting for "go".**
