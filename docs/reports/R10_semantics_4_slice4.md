# R10 decision semantics 4.0.0, slice 4: consumers and documentation (2026-12-24)

Scope: `docs/reports/R10_semantics_4_plan.md` section 7. Section 9 wins where it conflicts.
- Owner decision 8 (approved): consumers accept {2.0.0, 3.0.0, 4.0.0}.
- No 2.0.0, 3.0.0 or 4.0.0 catalog entry, outcome, rule, policy hash or decision detail changed.
- No model was called.

## What changed

1. **`policy/rule_catalog.py`**
   - `SUPPORTED_DECISION_SEMANTICS_VERSIONS` is {1.0.0, 2.0.0, 3.0.0, 4.0.0}.
   - `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS` is {2.0.0, 3.0.0, 4.0.0}.
   - New `CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS` = {3.0.0, 4.0.0}, exported.
2. **Deployer.** No code change. `_require_current_semantics` already reads the deployable set and checks the recorded rule, outcome and category against that version's catalog. A catalog-consistent 4.0.0 decision is now accepted. A mismatched outcome, rule or category, 1.0.0 and unknown versions are refused exactly as before.
3. **Release route** (`api/release_routes.py`, `_status`). An `allowed` decision is catalog-checked when its version is in `CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS`; before, only 3.0.0 was. The 2.0.0 branch is unchanged (D4). 1.0.0, unknown versions and a null version stay `failed`. Non-allowed outcomes pass through as before.
4. **API, models, outbox.** No code change. They keep no acceptance set and pass `4.0.0`, its rule id and its rule category through unchanged. Serialization tests prove this.
5. **Docs.** `docs/policy/rules.md`, `docs/policy/semantics_changelog.md` and `docs/cases/case_outcomes.md`; see Files.

## Fail-closed choices made without asking

1. **One shared catalog-checked set for the route.** Routing 3.0.0 and 4.0.0 through one named set keeps the route and the documentation in step. Any future version stays `failed` until it is added explicitly.
2. **The deployer does not re-read the `case_outcomes` rows.** They are verified on decision entry, before the policy engine runs. The deployer already re-verifies the bundle content hash, and that hash covers the case outcome digest. Re-reading the rows would duplicate the decision-entry check. Recorded as open point 1.
3. **No environment variable selects 4.0.0.** None was asked for, and `rules_from_environment` cannot produce `case_outcomes`. The docs say so explicitly. Recorded as open point 2.
4. **Rollout guidance (Option E) is documentation only, not enforced in code.** This follows R8 decision 5: "Option A, with Option E as documentation only".
5. **First releases are documented as INCONCLUSIVE under 4.0.0.** 4.0.0 has no ungated path, so a first release must use an explicit ungated 2.0.0 policy (plan 6.2, owner decision 4). The engine test that proves this already existed.
6. **A docs-versus-catalog test was added** (`test_the_rules_doc_states_every_rule_s_4_0_0_outcome_as_in_the_catalog`). The existing doc test only checks that every rule id has a heading. The new test makes the 33 "Outcome in 4.0.0" lines fail as soon as they drift from the catalog.
7. **Transaction proof on PostgreSQL.** The first draft of the PostgreSQL test compared `xmin` of the rows and the bundle, and failed. `CaseOutcomeRepository.record` writes each row inside a savepoint (`begin_nested`), and on PostgreSQL every savepoint gets its own subtransaction id. That assertion was therefore wrong, not the writer. It was replaced with two checks:
   - an independent connection sees neither the bundle nor any row halfway through the writes, and sees 1 bundle and 100 rows after the commit;
   - a separate test fails the 50th row write and finds 0 bundles and 0 rows.

## Files

Pre-change copies are in `/mnt/c/Users/user/R10_2c_snapshots/semantics4_slice4/`; new files are listed in `NEW_FILES.txt` there. `judge_validation_registry.md` was copied there but not changed.

Modified (source):
- `src/ai_eval_platform/policy/rule_catalog.py` (two sets, one new set, `__all__`);
- `src/ai_eval_platform/api/release_routes.py` (import, one condition).

Modified (docs):
- `docs/policy/rules.md`:
  - intro: deployer and route sets;
  - new section "Decision semantics 4.0.0 selector", with "First releases under 4.0.0" and "No reviewer until Phase 4";
  - an "Outcome in 4.0.0" line for every rule (33), generated from the catalog and pinned by the new test;
  - `candidate_case_failures` marked retired in 4.0.0;
  - "Conditions in 4.0.0" for `all_requirements_satisfied`;
  - `dataset_not_fully_classified` limitation corrected (the release service now supplies the counts).
- `docs/policy/semantics_changelog.md`:
  - the slice-1 "not yet deployable" sentence is now in the past tense;
  - new subsections "slices 2 and 3: release evidence and registry proof" and "slice 4: consumers (owner decision 8)".
- `docs/cases/case_outcomes.md`:
  - the "Not in scope" bullet about slice 4 is replaced;
  - new sections "How 4.0.0 decides on the rows" (B1, B2, B6, coverage, first release, no reviewer) and "Consumers".

Modified (tests):
- `tests/policy/test_decision_semantics_4_catalog.py`: one set expectation changed (below) and one test added.
- `tests/policy/test_statistical_gate_engine.py`: one set expectation changed (below).

New:
- `tests/deployment/test_deployment_semantics_4.py` (17 tests);
- `tests/api/test_release_route_semantics_4.py` (19 tests);
- `tests/integration/test_postgres_semantics_4_release.py` (2 tests, PostgreSQL only);
- this report.

### Changed exact-set expectations (owner review R7)

| Test | Before | After | Reason |
|---|---|---|---|
| `tests/policy/test_decision_semantics_4_catalog.py::test_4_0_0_is_not_deployable_or_supported_yet` | renamed `test_4_0_0_is_supported_and_deployable_and_1_0_0_is_not_deployable`. Supported {1.0.0, 2.0.0, 3.0.0}; deployable {2.0.0, 3.0.0}; `V4 not in` deployable | supported {1.0.0, 2.0.0, 3.0.0, 4.0.0}; deployable {2.0.0, 3.0.0, 4.0.0}; `V4 in` deployable; plus a new assertion that `1.0.0` is not deployable | Owner decision 8; the slice-1 guard said "not yet" |
| `tests/policy/test_statistical_gate_engine.py::test_version_constants_and_selection` | supported {1.0.0, 2.0.0, 3.0.0}; deployable {2.0.0, 3.0.0} | supported {1.0.0, 2.0.0, 3.0.0, 4.0.0}; deployable {2.0.0, 3.0.0, 4.0.0} | Owner decision 8. The other assertions (constants, 2.0.0 and 3.0.0 selection) are unchanged. |

No other test was changed, and no test was deleted or skipped. Every negative test stays:
- `test_deployment_semantics.py` and `test_deployment_semantics_3.py`, including 1.0.0, 3.0.1, 9.9.9 and the retired 3.0.0 rules;
- `test_release_route_semantics_3.py`, including the 1.0.0, 3.0.1, 9.9.9 and `None` cases;
- `test_an_unknown_version_is_still_refused`, for 4.0.1, 5.0.0 and the empty string.

## Tests

`tests/deployment/test_deployment_semantics_4.py`:
- **Positive:**
  - the deployable set is exactly {2.0.0, 3.0.0, 4.0.0};
  - a catalog-consistent 4.0.0 `allowed` / `all_requirements_satisfied` / `acceptance` decision is authorized;
  - a real 4.0.0 ALLOWED release, produced by the release service with 100 case outcome rows, is authorized end to end;
  - 2.0.0 and 3.0.0 stay deployable.
- **Negative (all refused, nothing applied):**
  - a 4.0.0 decision naming the retired `candidate_case_failures` (unknown rule);
  - an `allowed` 4.0.0 decision recording `case_outcome_failed`, `case_risk_coverage_insufficient` or `dataset_not_fully_classified` (outcome does not match the catalog);
  - a mismatched category;
  - a 2.0.0 or 3.0.0 decision naming a 4.0.0 rule (unknown rule);
  - versions 1.0.0, 4.0.1, 5.0.0, 9.9.9 and the empty string (unsupported version);
  - a 4.0.0 `inconclusive` decision (only `allowed` deploys).

`tests/api/test_release_route_semantics_4.py`:
- **Positive:**
  - the supported set is exactly {1.0.0, 2.0.0, 3.0.0, 4.0.0};
  - a catalog-consistent 4.0.0 `allowed` decision is reported `allowed`;
  - 3.0.0 is still catalog-checked, now also against a 4.0.0-only rule, and 2.0.0 is unchanged.
- **Reported `failed`:**
  - a 4.0.0 `allowed` decision with `candidate_case_failures`, `case_outcome_failed`, `dataset_not_fully_classified`, `case_risk_coverage_insufficient`, `pass_rate_regression` or no rule;
  - versions 1.0.0, 4.0.1, 5.0.0, 9.9.9 and `None`.
- **Pass-through:**
  - 4.0.0 `blocked`, `review` and `inconclusive` map directly;
  - the outbox payload builder passes `4.0.0`, its rule id and its category through, and through JSON;
  - a real 4.0.0 ALLOWED decision reaches `DecisionResponse` (and its JSON dump), the persisted outbox event and the route status unchanged.

`tests/integration/test_postgres_semantics_4_release.py`, on a migrated empty PostgreSQL database (chain through `0022`):
- **End to end:**
  - a tenant-owned 4.0.0 release through `ApiTriggerService.begin` and `resume_execution` is ALLOWED, with 100 `PASS` rows for `tenant-a` at the injected `now`;
  - an independent connection sees (0 bundles, 0 rows) halfway through the writes and (1, 100) after the commit;
  - `UPDATE` and `DELETE` on a row are refused by the trigger ("case_outcomes is append-only"), and the rows are unchanged;
  - `verify_case_outcome_evidence` re-verifies the bundle, and its digest equals the snapshot context and the decision details;
  - a repeat `decide` re-runs the verification and returns the same decision, with still 1 decision;
  - the deployer authorizes the decision on PostgreSQL.
- **Rollback:** a failure injected at the 50th row write refuses the snapshot and leaves 0 bundles and 0 rows.

## Verification

| Scenario | Label | Evidence |
|---|---|---|
| New consumer tests before the code change | TESTED AND FAILED (as intended) | **11 failed, 25 passed** in 45.04 s. The 11 are the positive 4.0.0 cases, plus the negative cases whose refusal message changes once 4.0.0 is deployable (before, they were refused earlier as "unsupported version"). The 25 already passed: they are negative or unchanged-behaviour tests that hold on the old code. |
| Consumer, deployment and policy suites after the change (`tests/deployment`, both route semantics files, `tests/policy`) | TESTED AND PASSED | 667 passed, 17 xfailed in 155.80 s |
| Docs-versus-catalog test | TESTED AND PASSED | 38 passed with `test_rule_catalog.py`. A wrong 4.0.0 outcome written into `rules.md` made it fail (1 failed); the file was restored and checked with `cmp`. |
| New PostgreSQL test | TESTED AND FAILED, then fixed in the test | The first run gave 1 failed, 1 passed: the `xmin` assertion, which was wrong because of the per-row savepoints (choice 7). After the fix: **2 passed** in 122.36 s. |
| All PostgreSQL-gated modules (28: the 27 of Step 1 plus the new file), new empty database, after the final change | TESTED AND PASSED | **183 passed, 7 skipped in 1004.43 s.** The 7 skips are `tests/e2e/test_kafka_to_postgres.py`, which has no broker. |
| Full suite `env -u DATABASE_URL python -m pytest -q --tb=short -rs`, after the final change | TESTED AND PASSED | **6001 passed, 120 skipped, 21 xfailed, 5 warnings in 2231.89 s; 0 failed.** The accepted benchmark flake passed in this run. |
| Count reconciliation against the slice 2 and 3 run (5963 passed, 1 flake, 118 skipped) | INSPECTED ONLY | 5963 + 1 (flake now passed) + 37 new (17 + 19 + 1 docs test) = 6001. Skipped: 118 + 2 (new PostgreSQL file without `DATABASE_URL`) = 120. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | 290 modules found, 290 imported from the wheel; `RESULT: OK` |
| Ruff (`--isolated`, F401/F811/F821/F841/E9) on changed and new Python files | TESTED AND PASSED | All checks passed |
| No code comments | TESTED AND PASSED | `grep` finds no `#` in the three new test files. One draft line imported fixtures with `# noqa`; it was replaced with a local fixture before any run was recorded. |
| Docs content (selector, rules, retired rule, conditions, first release, no reviewer) | INSPECTED ONLY | Checked against `policy/engine.py` (`_sanity`, `decision_semantics_version_for`, the `all_requirements_satisfied` metrics) and the cited tests. Only the 4.0.0 outcome lines are pinned by a test. |
| Mutation of the PostgreSQL transaction check (writer committing rows separately) | NOT TESTED | No mutant was run against the PostgreSQL test. The rollback test and the mid-write visibility check are the evidence. |
| Kafka end to end | NOT TESTED | No broker |

## PostgreSQL container (procedure of `docs/reports/postgres_path_repair.md`)

- **Container:** one new disposable container `r10-s4-pg`: image `postgres:17` (17.12, Debian 17.12-1.pgdg13+1), published on `127.0.0.1:55494` (free port found by probing). Data on tmpfs; `docker inspect` showed 0 mounts.
- **Password:** random (`secrets.token_hex`), written to an env file and a connection file under `%LOCALAPPDATA%\Temp\r10s4\`, never printed. The test wrapper redacts it from all output.
- **Databases:** each run used a new empty database (`r10s4_<random>`).
- **Logs:** 353 lines, 0 password occurrences. The two scratch result files also have 0. The raw log copy was deleted.
- **Cleanup:** removed with `docker rm -f r10-s4-pg`, and the secret directory was deleted (`ls` reports it absent).
- **Other containers:** not touched. Afterwards `docker ps -a` lists only `aidledger-c1-db-1` (Up 7 days, healthy) and `aidledger-t4-pg` (Up 2 weeks).

## Open points for the owner

1. **The deployer trusts the decision-entry verification of the case outcome rows** and does not re-read them. A row cannot change after the decision, because the PostgreSQL trigger refuses UPDATE and DELETE (tested here). SQLite has no such trigger. If the owner wants a deploy-time re-check, it is a small addition.
2. **No runtime entrypoint can produce a 4.0.0 decision yet.** `rules_from_environment` has no variable for `case_outcomes`, so the worker and the API run 2.0.0 or 3.0.0 only. 4.0.0 is reachable only through a ruleset constructed in code, as in the tests. Adding a selector variable (for example a JSON `CaseOutcomeRules`) is an owner decision. The three minima are decided at demo time (R8 decision 3).
3. **The Part D label `unvalidated_judge_metrics` is still unchanged under 4.0.0** (open point 1 of `R10_semantics_4_slice2.md`).
4. **The release route still does not catalog-check 2.0.0** (D4, unchanged). The deployer remains the enforcing check there.
