# R10 Phase 2c summary (unattended run, 2026-12-22)

Plan: `docs/reports/R10_phase2c_plan.md`. It has §0c (owner decisions and amendments), §0d (decision D1 and slice 2b) and §0e (slice 7 decisions D2–D6), all appended verbatim. Slice reports: `R10_phase2c_slice1.md`, `slice2.md` (history, first attempt), `slice2b.md`, `slice3.md`, `slice4.md`, `slice5.md`, `slice6.md` and `slice7.md`, all in `docs/reports/`. Earlier versions of this summary are in `/mnt/c/Users/user/R10_2c_snapshots/slice2b/` and `/mnt/c/Users/user/R10_2c_snapshots/slice7/` under `docs/reports/R10_phase2c_summary.md`.

## Outcome

| Slice | Status |
|---|---|
| 1. `MetricSemantics.scale` and registry test | Completed. TESTED AND PASSED. |
| 2. `statistics/paired_gate.py` | First attempt TESTED AND FAILED on one A3 cell (Monte Carlo 0.07075 > 0.0703; exact 0.0614). Stopped under A6, as recorded in the slice 2 report. |
| 2b. Tango condition (D1), exact A3, mismatch refusal, `paired-gate/2` | Completed. TESTED AND PASSED. |
| 3. `StatisticalGateRules`, hash-preserving serializer, validation, `AI_EVAL_POLICY_STATISTICAL_GATE` | Completed. TESTED AND PASSED. Pinned hashes unchanged. |
| 4. 3.0.0 catalog, engine version selection, findings, precedence, deployer, route, docs | Completed. TESTED AND PASSED. The 2.0.0 golden output was captured before the edit and replays identically. |
| 5. Migration 0020, ORM model, insert-only repository | Completed on SQLite. TESTED AND PASSED. PostgreSQL NOT TESTED; `migrate --check` BLOCKED (no `DATABASE_URL`). |
| 6. Release wiring | Completed. TESTED AND PASSED. |
| 7. D2 no silently ungated metric; D3 review flag docs and end-to-end pair; D4 docs; D5 0020 tenant guard; D6 PostgreSQL | Completed. TESTED AND PASSED on SQLite, with the 0020 guard verified on PostgreSQL 17.12 via `psql`. On PostgreSQL the shipped migration runner fails at 0014: TESTED AND FAILED, pre-existing, not fixed (see `slice7.md`). |

**The gate is not enabled by default anywhere.** With no `statistical_gate` configured:
- behaviour, policy hashes (pins unchanged) and decisions are identical to before;
- the semantics version stays 2.0.0;
- the bundle context and decision details gain no keys;
- no gate rows are written.

Phase 2b and Phase 3 were not started.

## Exact test counts

| Run | Result |
|---|---|
| Baseline rerun before Phase 2c (nothing else running) | 1 failed (benchmark), 2532 passed, 99 skipped |
| Full suite after slice 2 (history) | 2 failed (benchmark and A3 cell), 2620 passed, 99 skipped in 1171.19 s |
| Slice 2b: both statistics test files | 111 passed in 37.67 s (budget 60 s) |
| Slice 3: new tests, `test_rule_catalog.py`, `test_metric_threshold_config.py` | 81 passed |
| Slice 3: `tests/policy tests/release tests/deployment` | 372 passed |
| Slice 4: golden replay before the engine edit | 116 passed |
| Slice 4: `tests/policy tests/deployment tests/api tests/ingestion` | 621 passed |
| **Full suite after slice 4** | **1 failed, 2865 passed, 99 skipped in 1133.93 s**. The failure is `test_http_middleware_overhead_is_reported_and_bounded`: TESTED AND FAILED (pre-existing). |
| Slice 5: `tests/storage tests/migrations`, PostgreSQL bootstrap module, `test_slice1_consumers.py` | 394 passed, 23 skipped |
| Slice 6: `tests/release`, `tests/api/test_release_routes.py`, golden replay | 335 passed |
| **Full suite after slice 6** | **2905 passed, 99 skipped in 668.50 s**. The timing benchmark passed in this run; it is unchanged and was never edited. |
| `tools.packaging.import_check` after slices 4 and 6 | `RESULT: OK` both times |
| Slice 7: D2 engine tests before the implementation | 11 failed, 1 passed (failing first) |
| Slice 7: focused (`tests/policy tests/release tests/deployment tests/migrations tests/storage tests/statistics`, both release route test files, new PostgreSQL module) | 1134 passed, 23 skipped in 264.33 s |
| Slice 7: PostgreSQL-gated modules against disposable PostgreSQL 17.12 (no Kafka) | 17 failed, 139 passed, 13 skipped, 26 errors in 150.26 s. Every failure is traced to pre-Phase 2c code (runner `%` defect at 0014; stale top-level `migrations/` used by test fixtures; hard-coded `pending: 13`; a 2-case fixture below the release floor). TESTED AND FAILED (pre-existing) |
| Slice 7: `migrate --check` on an empty database / `migrate` | `pending: 21` / exit 1 at `0014_tenant_ownership.sql` statement 35 (psycopg 3 and psycopg2). All 21 files apply with `psql`. |
| **Full suite after slice 7** | **2922 passed, 104 skipped, 0 failed in 530.58 s**. The benchmark passed; it was not edited. |
| Slice 7: CI ruff F821 gate; `import_check` | `All checks passed!`; `RESULT: OK` |

The 99 skips are PostgreSQL and Kafka tests (no `DATABASE_URL` or `KAFKA_*`). A green run here does not validate PostgreSQL or Kafka behaviour.

The counts reconcile: 2905 = 2865 + 1 (the benchmark passed) + 21 (slice 5) + 18 (slice 6); 2922 = 2905 + 12 + 4 + 1 (slice 7); 104 skipped = 99 + 5 new PostgreSQL-only tests.

## Simulation and exact tables (binary rule D1)

**Exact error rates at true Δ = −δ** (baseline 0.8; false NON_INFERIOR / false MEANINGFUL_REGRESSION; `slice2b.md`):

| δ | discordance | n=15 | n=30 | n=100 | n=400 | limit |
|---|---|---|---|---|---|---|
| 0.05 | 0.05 | 0.0000 / 0.0010 | 0.0000 / 0.0033 | 0.0371 / 0.0115 | 0.0355 / 0.0307 | 0.055 |
| 0.05 | 0.12 | 0.0117 / 0.0063 | 0.0270 / 0.0163 | 0.0478 / 0.0390 | 0.0497 / 0.0447 | 0.055 |
| 0.05 | 0.20 | 0.0272 / 0.0193 | 0.0379 / 0.0307 | 0.0492 / 0.0460 | 0.0503 / 0.0483 | 0.055 |
| 0.03 | 0.05 | 0.0003 / 0.0022 | 0.0044 / 0.0049 | 0.0392 / 0.0212 | 0.0467 / 0.0338 | 0.065 |
| 0.03 | 0.12 | 0.0106 / 0.0130 | 0.0260 / 0.0229 | 0.0451 / 0.0422 | 0.0489 / 0.0465 | 0.065 |
| 0.03 | 0.20 | 0.0295 / 0.0307 | 0.0376 / 0.0365 | 0.0475 / 0.0450 | 0.0499 / 0.0487 | 0.065 |
| 0.10 | 0.12 | 0.0182 / 0.0045 | 0.0351 / 0.0109 | 0.0466 / 0.0281 | 0.0472 / 0.0400 | 0.065 |
| 0.10 | 0.20 | 0.0395 / 0.0141 | 0.0400 / 0.0236 | 0.0492 / 0.0407 | 0.0499 / 0.0470 | 0.065 |

**Exact power, P(NON_INFERIOR) at true Δ = 0** (δ = 0.05, baseline 0.8):

| discordance | n=60 | n=100 | n=200 | n=300 | n=400 |
|---|---|---|---|---|---|
| 0.05 | 0.3869 | 0.5842 | 0.8853 | 0.9728 | 0.9944 |
| 0.12 | 0.2557 | 0.3966 | 0.6312 | 0.7882 | 0.8839 |
| 0.20 | 0.1998 | 0.2890 | 0.4684 | 0.6106 | 0.7192 |

**Unchanged from slice 2** (Monte Carlo, seeded; `slice2.md`):
- A2 90% coverage: minimum 0.9008, all cells ≥ 0.87.
- Δ = 0 false BLOCK: 0.0065 (n = 20) and 0.0015 (n = 100).
- Detection at Δ = −2δ, n = 830: 0.9523.
- A4 continuous at n = 100, false NI / MR: symmetric 0.0540 / 0.0425; skewed 0.0810 / 0.0285; coarse 0.0455 / 0.0460.

**Tango check.**
- The reviewer values reproduce to 4 dp: 0.0628, 0.0193, 0.0524 and 0.0490.
- The closed-form restricted estimate equals the numerical constrained MLE.
- The plan's 0.0903 came from b and c being swapped in B and C; the plan is corrected.
- The check against Tango (1998) itself is NOT TESTED, because the paper is not available.

D1 was chosen after seeing operating characteristics, not after seeing any release data.

## Files changed

Modified. Pre-change copies are in `/mnt/c/Users/user/R10_2c_snapshots/slice{1,2b,3,4,5,6,7}/`, and each slice's `NEW_FILES.txt` lists its new files.

| File | Slice(s) | Change |
|---|---|---|
| `src/ai_eval_platform/evaluation/metric_semantics.py` (CRLF) | 1 | `scale` |
| `src/ai_eval_platform/statistics/paired_gate.py` | 2, 2b | |
| `src/ai_eval_platform/policy/engine.py` | 3, 4, 7 | |
| `src/ai_eval_platform/policy/rule_catalog.py` | 4 | |
| `src/ai_eval_platform/policy/statistical_gate.py` | 3, 4, 7 | new in 3 |
| `src/ai_eval_platform/deployment/deployer.py` | 4 | |
| `src/ai_eval_platform/api/release_routes.py` | 4 | |
| `src/ai_eval_platform/storage/models.py` (CRLF) | 5 | |
| `src/ai_eval_platform/storage/repositories.py` (CRLF) | 5 | |
| `src/ai_eval_platform/migrations/expectations.json` | 5, 7 | 0020 entry; checksum updated in 7 |
| `src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql` | 7 | new in 5; tenant guard trigger in 7 |
| `src/ai_eval_platform/release/statistical_gate.py` | 7 | new in 6; waiver in decision details |
| `tests/release/test_statistical_gate_release.py`, `tests/migrations/test_statistical_gate_evidence_migration.py` | 7 | new in 6 and 5; see assertions 5 and 6 |
| `CLAUDE.md` | 7 | migration count and gate entry (diff in `slice7.md`) |
| `src/ai_eval_platform/release/service.py` | 6 | |
| `docs/policy/rules.md`, `docs/policy/semantics_changelog.md` | 4, 7 | |
| `docs/reports/R10_phase2c_plan.md` | 2b, 7 | §0c, §0d, Tango corrections, §0e |
| `docs/reports/R10_phase2c_slice2.md` | 2b | history note |
| `tests/statistics/test_paired_gate.py`, `tests/statistics/test_paired_gate_simulation.py` | 2b | |
| `tests/storage/test_models_and_tables.py`, `tests/integration/test_postgres_migration_bootstrap.py` | 5 | inventory lists |

New:
- **Source:**
  - `src/ai_eval_platform/statistics/paired_gate.py`
  - `src/ai_eval_platform/policy/statistical_gate.py`
  - `src/ai_eval_platform/migrations/0020_statistical_gate_evidence.sql`
  - `src/ai_eval_platform/release/statistical_gate.py`
- **Tests:**
  - `tests/policy/test_metric_scale.py`
  - `tests/statistics/test_paired_gate.py`
  - `tests/statistics/test_paired_gate_simulation.py`
  - `tests/policy/test_statistical_gate_rules.py`
  - `tests/policy/test_statistical_gate_engine.py`
  - `tests/policy/test_decision_semantics_2_golden.py` and `tests/policy/golden/decision_semantics_2_0_0.json`
  - `tests/deployment/test_deployment_semantics_3.py`
  - `tests/api/test_release_route_semantics_3.py`
  - `tests/migrations/test_statistical_gate_evidence_migration.py`
  - `tests/storage/test_statistical_gate_evidence_repository.py`
  - `tests/release/test_statistical_gate_release.py`
  - `tests/policy/test_statistical_gate_ungated_metrics.py` (slice 7)
  - `tests/release/test_statistical_gate_slice7.py` (slice 7)
  - `tests/integration/test_postgres_statistical_gate_evidence.py` (slice 7, PostgreSQL-only)
- **Reports:** the slice reports and this summary.

## Existing assertions changed (each authorised or an inventory)

1. `tests/statistics/test_paired_gate.py::test_method_version_is_pinned`: from `paired-gate/1` to `paired-gate/2` (ordered in §0d).
2. `tests/statistics/test_paired_gate_simulation.py`: the Monte Carlo A3 test was replaced by exact enumeration of the same 12 cells with limits 0.055 (authorised in §0d). The old 0.07075 result is kept in `slice2.md`.
3. `tests/storage/test_models_and_tables.py::EXPECTED_TABLES`: `statistical_gate_evidence` added (table inventory).
4. `tests/integration/test_postgres_migration_bootstrap.py`: the expected migration file list gains 0020 (migration inventory; PostgreSQL-only). On PostgreSQL in slice 7 it fails, because the fixture reads the stale top-level `migrations/` directory, which already lacked 0013–0019 before Phase 2c.
5. `tests/migrations/test_statistical_gate_evidence_migration.py`: "no trigger" became "only the tenant guard trigger, no function, no data change" (authorised by D5).
6. `tests/release/test_statistical_gate_release.py`: `_gated_rules` and `_judge_rules` gained explicit `statistically_ungated_metrics` inputs, which D2 requires; no asserted outcome or value changed.

No other existing test, expected value or threshold changed. The benchmark was not edited.

## Deviations and choices made without the owner

Details are in each slice report. These are the ones the owner should review.

1. **Route catalog check (slice 4).** The release route checks the catalog for 3.0.0 decisions only. The owner decided to leave this as is (D4); `rules.md` now documents that the deployer performs the check for 2.0.0 and 3.0.0.
2. **Worked example under REVIEW (decision 10, slice 4).** With 28 failed candidate cases and `review_on_candidate_case_failure=True`, REVIEW outranks INCONCLUSIVE, so the outcome is REVIEW. The `metric_noninferiority_not_shown` finding still matches and records the regression. With review disabled, δ 0.03 gives INCONCLUSIVE and δ 0.01 gives BLOCKED. All three are tested.
3. **Explicit gated version (slice 3).** A gated environment ruleset must name `AI_EVAL_POLICY_VERSION`; there is no default. A gated ruleset may not reuse 1.7.0 or 1.7.1.
4. **Engine fail-closed overrides (slice 4).** Missing evidence, no baseline and out-of-range evidence make a metric UNMEASURABLE without re-running Holm, which can only make a block more likely. Evidence inconsistent with the pinned rules raises, so no decision is produced.
5. **Migration 0020 (slice 5).**
   - `baseline_version_id` is nullable (a no-baseline UNMEASURABLE report is persisted) and `policy_version` is VARCHAR(100).
   - A tenant column and index were added; the tenant guard trigger was added in slice 7 (D5).
   - The id is derived deterministically from the execution.
6. **Release wiring (slice 6).**
   - The gate row is persisted in the bundle's transaction, before the bundle.
   - A failure to load the pinned rules in the snapshot skips the gate, and `decide()` then refuses exactly as before.
   - Undeclared evaluators are UNMEASURABLE.
   - "No evaluator" means no rows on either side.
7. **Exact-test shortcut (slice 2b).** The exact tests evaluate MEANINGFUL_REGRESSION as "Newcombe upper < −δ", and a test proves this equals "inverted p < α" over every table. The δ = 0.10 cells skip discordance 0.05, where Δ = −0.10 is impossible.
8. **Slice 7.** Waived names must also be score metrics (stricter than §0e). The new field is always serialised, so every gated hash changed (3.0.0 amended in place). The PostgreSQL proof of 0020 used `psql`, because the shipped runner fails at 0014. The new PostgreSQL tests keep using the runner, so they fail until that is fixed.
9. **Earlier choices** (slices 1 and 2: margin p continuity, continuous NI from the p-value, A4 as error rates) are unchanged; see `slice2.md`.

## Known limitations

- **PostgreSQL migration runner (pre-existing).** `ai-eval-platform-migrate` cannot apply `0014_tenant_ownership.sql` to an empty PostgreSQL database with psycopg 3 or psycopg2: the `%I` in `format()` is read as a driver placeholder. The SQL itself is valid (`psql` applies all 21 files). So 0020 has been verified on PostgreSQL only via `psql`, not via the shipped runner.
- **PostgreSQL test fixtures (pre-existing).** `tests/integration/postgres_support.py` applies the stale top-level `migrations/` directory (0000–0012), so many PostgreSQL tests fail against the current ORM.
- **Environment configuration.** The environment cannot set `review_on_candidate_case_failure` or `PolicyRules.ungated_metrics`. A gated policy that disables the review (D3) must be built in code.
- **Tango reference.** Verification against the Tango (1998) paper is NOT TESTED.
- **Continuous skewed data.** False NON_INFERIOR is 0.081 at n = 100 (accepted under A4's 0.12). Nominal control is not claimed for skewed data.
- **Power.** At δ = 0.05, an unchanged binary metric is shown non-inferior with probability ≥ 0.8 only from about 200 (discordance 0.05) to more than 400 (discordance 0.2) paired cases. Smaller datasets give INCONCLUSIVE by design.
- **Independence.** Cases are assumed independent; clustering is not modelled, and every result records this.
- **Pairing strictness.** `max_unpaired_fraction` defaults to 0.0, so one missing or failed case on either side makes the metric UNMEASURABLE.
- **LLM judges.** Gated LLM-judge metrics are always UNMEASURABLE until a judge validation registry exists (decision 6). The fixture's groundedness stand-in is undeclared and therefore also UNMEASURABLE.
- **First releases.** A first release (no baseline) under a gated policy is INCONCLUSIVE. It must be decided under an explicit ungated policy (decision 12; documented in `docs/policy/rules.md`).
- **Worker path.** The worker path with the environment variable set is INSPECTED ONLY. The service path it calls is tested.

## What remains

1. **Owner decision: the runner defect at 0014.** Fix `runner.py` (or 0014) so that statements containing `%` reach PostgreSQL unchanged. Then rerun the PostgreSQL suite, including the five 0020 tests in `tests/integration/test_postgres_statistical_gate_evidence.py`.
2. **Owner decision: stale PostgreSQL test fixtures.** Point `postgres_support.MIGRATIONS_DIR` at the packaged migrations or remove the top-level copy, and update the hard-coded `pending: 13` and `APP_TABLES = 46`. All of this predates Phase 2c.
3. **Owner decision: environment variables** for `review_on_candidate_case_failure` and `ungated_metrics`, if gated policies should be configurable without code.
4. **`STATUS_REPORT.md` ledger update**, if wanted. It was not changed in this phase.
5. **The Tango (1998) source check.**
