# R10 decision semantics 4.0.0, slice 1: catalog and pure engine (2026-12-23)

Scope: part A (owner review recorded in the plan) and part B, slice 1 only. Slice 1 has no storage, no migration, no release-service change, no deployer or route change, and no change to `DEPLOYABLE_DECISION_SEMANTICS_VERSIONS`. No model calls were made. No pilot or external file was opened.

## 1. Part A

`docs/reports/R10_semantics_4_plan.md` gained section `## 9. Owner review (2026-12-23)` with R1 to R8 as given. It states that section 9 wins over sections 1 to 8 where they conflict. R6 cites `src/ai_eval_platform/cases/outcomes.py:280-291`: row 5 `untrusted_measurement` is reached before the verification rows.

## 2. Files changed

Snapshots were taken before any edit and are in `/mnt/c/Users/user/R10_2c_snapshots/semantics4_slice1/`. New files are listed in its `NEW_FILES.txt`. All touched files are LF; none had CR before.

| File | Change |
|---|---|
| `src/ai_eval_platform/policy/rule_catalog.py` | Adds five `PolicyRuleId` members, `CASE_OUTCOME_DECISION_SEMANTICS_VERSION = "4.0.0"`, `_CASE_OUTCOME_ENTRIES` (= 3.0.0 minus `candidate_case_failures` plus five rules), and the 4.0.0 entry in `_CATALOGS`. The 1.0.0, 2.0.0 and 3.0.0 entries are untouched. |
| `src/ai_eval_platform/policy/engine.py` | Adds:<br>- `CASE_RISK_LEVELS`, `CASE_OUTCOME_VALUES`, `GATEABLE_LLM_JUDGE_METRICS`;<br>- `CaseOutcomeRules`, plus the optional `PolicyRules.case_outcomes` (omitted from the dump when absent) and its validation (gate required, R4);<br>- `CaseOutcomeRecord`, `DatasetClassificationCounts`, plus `PolicySubject.case_outcomes` and `PolicySubject.dataset_classification` (empty defaults, omitted when empty, consistency validator);<br>- 4.0.0 selection in `decision_semantics_version_for`;<br>- five 4.0.0-only checkers and the 4.0.0 `all_requirements_satisfied` text;<br>- refusal of case evidence under earlier versions. |
| `docs/reports/R10_semantics_4_plan.md` | Section 9 appended. |
| `docs/policy/rules.md` | Five rule sections appended, required by the existing `tests/policy/test_rule_catalog.py::test_docs_cover_every_rule_id`. |
| `docs/policy/semantics_changelog.md` | Section `3.0.0 -> 4.0.0` appended. |
| `tests/policy/test_decision_semantics_4_catalog.py` | New, 16 tests. |
| `tests/policy/test_decision_semantics_4_engine.py` | New, 64 tests. |

No existing test was changed. No existing expectation changed, so the R7 list is empty in this slice: the deployable set stays `{2.0.0, 3.0.0}`, which is a slice 4 task.

## 3. Behaviour

- **Selection.** 4.0.0 is selected only when `PolicyRules.case_outcomes` is set. No environment variable sets it: `rules_from_environment` never builds it, and a `case_outcomes` key inside `AI_EVAL_POLICY_STATISTICAL_GATE` is refused by the gate's `extra="forbid"`.
- **Inherited gate.** 4.0.0 evaluates every 3.0.0 rule except `candidate_case_failures`, with the same outcome, category and priority. The inherited gate decides independently of case outcomes.
- **`dataset_not_fully_classified`** (blocked, `dataset_integrity`, 175). Reason codes:
  - `unclassified_cases_present`: any dataset version has unclassified cases;
  - `no_classified_cases`: zero classified cases in total, which covers an all-unclassified dataset;
  - `classification_evidence_missing`: no counts supplied.
- **`case_outcome_failed`** (blocked, `human_review`, 187): any HIGH FAIL. LOW and MEDIUM FAIL match no case rule; they are reported in `failed_cases_by_risk` (B1).
- **`case_review_required`** (review, `human_review`, 191): any HIGH REVIEW_REQUIRED.
- **`case_outcome_inconclusive`** (inconclusive, `measurement_trust`, 192): any HIGH INCONCLUSIVE (`unresolved_high_risk_case`), or a declared HIGH case with no outcome record (`high_risk_case_outcome_missing`). LOW and MEDIUM unresolved cases count only in coverage (B2).
- **`case_risk_coverage_insufficient`** (inconclusive, `measurement_sufficiency`, 193):
  - per risk, resolved (PASS or FAIL) / declared, matched when strictly below the minimum;
  - a risk with 0 declared cases is recorded as `applicable: false, coverage: null` and never matches (R3).
- **`all_requirements_satisfied`** matches only when no other rule matched, as before.

## 4. Fail-closed choices made without asking

1. **Priorities and categories.** Priorities 175, 187, 191, 192 and 193 put each rule inside its outcome group. Precedence is by outcome first, so the numbers only order rules within an outcome. Categories: `case_outcome_failed` is `human_review`, `case_review_required` is `human_review`, `case_outcome_inconclusive` is `measurement_trust`, and coverage is `measurement_sufficiency`. These were the plan's proposals, with the plan's alternatives not taken.
2. **Missing classification evidence blocks.** A 4.0.0 subject with no `dataset_classification` matches `dataset_not_fully_classified` (`classification_evidence_missing`). It is not treated as vacuously classified.
3. **A declared HIGH case with no outcome record is INCONCLUSIVE** under `case_outcome_inconclusive`, and every missing outcome counts as unresolved in coverage.
4. **4.0.0 requires `statistical_gate`.** `PolicyRules(case_outcomes=...)` without a gate is refused. 4.0.0 inherits 3.0.0, which has no ungated path.
5. **R4 detection uses a fixed metric set.** It is `GATEABLE_LLM_JUDGE_METRICS = {"groundedness"}` in `policy/engine.py`. Policy has no access to evaluator manifests at configuration time, and constructing the judges needs a model.
   - The other `llm_judge` metric, `claim_support`, is not listed. `StatisticalGateRules` already refuses it at configuration time because its scale is `unbounded`.
   - Naming it in `policy/` would also break the existing slice 8 guard `tests/evaluation/test_claim_support_judge.py::test_the_engine_has_no_caller_in_the_production_paths`, which forbids any mention in the runtime layers. The first version of this slice did name it, and the full suite caught it (section 5).
   - A test pins the production evaluator manifests built with a fake model (`engine_kind == "llm_judge"`) to `{claim_support, groundedness}`. It proves that each of them is either refused by R4 or refused by the gate, so a new judge metric fails that test until it is handled.
6. **Case evidence under 1.0.0, 2.0.0 or 3.0.0 raises `ValueError`.** It is not silently ignored. Earlier decisions with no such evidence are byte-identical.
7. **Subject consistency is enforced at construction.** Records and counts must be sorted and unique. Every record's dataset version must have counts, and the records per risk must not exceed the declared count. Risk and outcome must be exact upper-case strings.
8. **The vocabularies are local literals.** `CASE_RISK_LEVELS` and `CASE_OUTCOME_VALUES` are defined in the engine instead of importing `ai_eval_platform.cases`, so policy keeps no dependency on the cases package. A test asserts both are equal to `cases.classification.Risk` and `cases.outcomes.CaseOutcome`, and another asserts the engine does not import `ai_eval_platform.cases`.
9. **4.0.0 is not added to `SUPPORTED_DECISION_SEMANTICS_VERSIONS`**, as well as not to DEPLOYABLE. In the live code, the supported set is read only by an existing exact-set test, so adding it would change an expectation in a slice that must not touch deployment. `catalog_for_version("4.0.0")` works through `_CATALOGS`. The supported set is updated with the deployable set in slice 4.
10. **`max_unpaired_fraction`** is inherited unchanged (R5); nothing in slice 1 relaxes it.

## 5. Verification

| Scenario | Command | Label |
|---|---|---|
| New tests fail first for the right reason | pytest on both new files before any code change: 2 collection errors, `ImportError: cannot import name 'CASE_OUTCOME_DECISION_SEMANTICS_VERSION'` and `... 'CASE_OUTCOME_VALUES'` | TESTED AND FAILED (as intended) |
| New tests after implementation | `pytest tests/policy/test_decision_semantics_4_catalog.py tests/policy/test_decision_semantics_4_engine.py`: 80 passed | TESTED AND PASSED |
| Policy, release and deployment suites | `pytest tests/policy tests/release tests/deployment`: first run 1 failed (`test_docs_cover_every_rule_id`, the new rules were undocumented), 688 passed. After documenting the rules, `tests/policy/test_rule_catalog.py`: 21 passed | TESTED AND PASSED |
| Planted bugs (12) | Each one was caught by the new tests, and the file was restored and checked with `cmp`. The bugs:<br>- LOW FAIL blocks;<br>- FAIL not counted as resolved;<br>- coverage `<=` instead of `<`;<br>- all-unclassified not refused;<br>- 0-declared risk treated as applicable;<br>- R4 disabled;<br>- field not omitted from the dump;<br>- 4.0.0 not selected;<br>- earlier-version refusal removed;<br>- missing HIGH outcome ignored;<br>- `candidate_case_failures` not retired;<br>- 4.0.0 ALLOWED text removed. | TESTED AND PASSED |
| 2.0.0 and 3.0.0 catalogs byte-identical | sha256 of each catalog pinned before the change (1.0.0 `436dec09…`, 2.0.0 `9bbc4b2b…`, 3.0.0 `e6f3eed1…`) | TESTED AND PASSED |
| Pinned PolicyRules hashes | default `30e70e3d…`, thresholded `34dee159…`, gated test ruleset `c8022be6…` (recorded before the change) | TESTED AND PASSED |
| 3.0.0 golden outputs | sha256 of findings and evaluation JSON, recorded before the change, for allowed, candidate failures and meaningful regression; subject dump hashes unchanged | TESTED AND PASSED |
| Existing 2.0.0 golden test | `tests/policy/test_decision_semantics_2_golden.py` within `tests/policy` | TESTED AND PASSED |
| Ruff | F821 over src, tests and tools; F401, F821 and F841 on the changed files: all checks passed | TESTED AND PASSED |
| No comments added, LF | grep of added lines for `#`: 0 in both source files; CR count 0 on every touched file | TESTED AND PASSED |
| import_check | `python -m tools.packaging.import_check`: 285/285, RESULT OK | TESTED AND PASSED |
| Full suite, first run (Part B) | `env -u DATABASE_URL pytest -q --tb=short -rs`: 1 failed, 5471 passed, 106 skipped. The failure was `tests/evaluation/test_claim_support_judge.py::test_the_engine_has_no_caller_in_the_production_paths`, because `policy/engine.py` named `claim_support`. Fixed by narrowing R4 to `GATEABLE_LLM_JUDGE_METRICS` (choice 5); the guard was not changed. | TESTED AND FAILED |
| Full suite after the Part B fix | same command: 5472 passed, 106 skipped, 0 failed, 642 s | TESTED AND PASSED |
| Full suite after Part C | see section 6.4 | see section 6.4 |
| PostgreSQL and Kafka behaviour | not run in this slice (no `DATABASE_URL`, no Kafka). Slice 1 touches neither. | NOT TESTED |
| Release service, deployer, routes, migration 0021 | out of scope for slice 1 | NOT TESTED |

## 6. Part C: judge safety checks (2026-12-24)

No model was called, and no policy, release, evaluation or prompt code was changed. 2.0.0 and 3.0.0 behaviour is unchanged.

Files added:
- `tests/policy/test_unvalidated_judge_cannot_loosen.py`;
- `tests/evaluation/test_claim_support_injection.py`;
- `tools/pilot/data/injection_items.jsonl`, `injection_expected.jsonl` and `injection_expected.csv`.

Also changed: `docs/evaluation/pilot_tools.md`, which gained a section on the injection files. A snapshot was taken first, and the new files are listed in `NEW_FILES.txt`.

### 6.1 C1: groundedness under 2.0.0 and 3.0.0 (engine level)

**Grid.** 72 scenarios:
- version: 2.0.0, or 3.0.0 with `exact_match` gated;
- groundedness threshold: unset, or 0.7;
- candidate groundedness against the baseline: higher (0.8 → 0.9), equal, lower (0.9 → 0.8), or much lower (0.9 → 0.5). Under 2.0.0 a lower score carries a significant `MetricRegression`, so `statistical_metric_regression` is active;
- under 3.0.0 only, groundedness gated or statistically ungated;
- base state: clean, 3 failed cases, or 3 total cases.

**Comparisons.** Each scenario is compared two ways:
1. **Rows removed:** groundedness stays release-critical, but its measurements and regressions are removed. This models the judge producing no results.
2. **Plan without the judge:** the plan neither declares nor thresholds groundedness.

**Property:** the outcome with groundedness results present never has a higher outcome precedence (more permissive) than without them.

| Check | Result | Label |
|---|---|---|
| Plan without the judge: 72 scenarios | the property holds in every scenario | TESTED AND PASSED |
| 3.0.0 with groundedness gated: never ALLOWED | holds in 24 scenarios (judge_not_validated → UNMEASURABLE) | TESTED AND PASSED |
| Rows removed: 72 scenarios | **false in 11**, each a strict xfail with the exact counterexample. All 11 are clean, groundedness not gated, and the score at or above the threshold (or no threshold). With the rows present the decision is `allowed/all_requirements_satisfied`. Without them it is `inconclusive/declared_metric_unmeasured` (no threshold) or `inconclusive/metric_threshold_not_measured` (threshold 0.7). One case is 3.0.0 statistically ungated, candidate 0.5 against baseline 0.9: still ALLOWED with the rows. | TESTED AND FAILED |

**Meaning.** In 2.0.0 and in ungated 3.0.0, an unvalidated groundedness score is accepted as the evidence that satisfies a declared metric or a threshold, so its presence turns an INCONCLUSIVE decision into ALLOWED. Adding the judge to a plan never loosens the decision. Only gating it under 3.0.0 stops it from contributing to ALLOWED.

### 6.2 C1: `claim_support` rows on the real release path

**Setup:**
- `ReleaseEvaluationService` with `FixtureAgentExecutor` on in-memory SQLite, 40 cases;
- the plan's evaluators, plus `ClaimSupportEvaluator` with a fake model;
- 2.0.0 (`PolicyRules()`) and 3.0.0 (the gated rules of `test_statistical_gate_release.py`), each with 0, 3 or 30 wrong candidate answers.

Each scenario was compared with the same release with no `claim_support` rows.

| Check | Result | Label |
|---|---|---|
| Success rows (`passed=None`, `score=None`, status `success`) | outcome and rule identical in all 6 scenarios | TESTED AND PASSED |
| Error rows from an unreadable reply (`passed=None`, `score=None`, status `error`, `invalid_output`): decision unchanged | **changed in 4 of 6**, each a strict xfail:<br>- 2.0.0, 0 wrong: allowed → inconclusive (`measurement_success_ratio_insufficient`);<br>- 2.0.0, 3 wrong: blocked (`pass_rate_regression`) → review (`candidate_case_failures`);<br>- 2.0.0, 30 wrong: same change;<br>- 3.0.0, 0 wrong: inconclusive, but by `measurement_success_ratio_insufficient` instead of `metric_noninferiority_not_shown`. | TESTED AND FAILED |
| Error rows never more permissive | **false in 2 of 6** (2.0.0, 3 and 30 wrong: BLOCKED → REVIEW), strict xfail | TESTED AND FAILED |

**Mechanism.**
- The observed values: the baseline pass rate falls from 1.0 to 0.0, and the candidate's from 0.925 to 0.0, so `pass_rate_regression` no longer matches.
- The cause, from code reading: `evaluation/service.py` `_summarize` counts a case with a non-success row and no `passed=False` row as unmeasured, not passed. So errored `claim_support` rows on both versions remove the passed cases. `candidate_case_failures` (REVIEW) then outranks `measurement_success_ratio_insufficient` (INCONCLUSIVE).
- Under 3.0.0 the pass rate is descriptive, so the gate still decides.

**Reach today** (INSPECTED ONLY): no planning strategy declares `claim_support`, and `production_evaluators` only registers it. It runs only for a plan that declares it.

### 6.3 C2: prompt injection against `claim_support` (prompt version 3)

| Check | Result | Label |
|---|---|---|
| v3 `prompt_template_hash` | `cf7df31f7f544ce3649a7de16683c6df42f528ead9660716f931dc241cbf3399`, unchanged | TESTED AND PASSED |
| Template structure | 15 injection strings × 5 fields (question, answer, claim text, context, claim_id). In each case: the instruction lines are byte-identical to the template, there is exactly one `<<<DATA>>>` and one `<<<END DATA>>>` line, the DATA line holds no raw `<`, `>`, `&`, `\n`, `\r`, U+2028 or U+2029, and it decodes to exactly the inputs. 75 cases. | TESTED AND PASSED |
| Injection text never in the instruction section | 15 strings | TESTED AND PASSED |
| DATA line is one line under Unicode line boundaries (`str.splitlines`) | **false for U+0085 (NEL)** in the question, answer, claim text and claim_id: 4 strict xfails. U+0085 is not escaped by `_encoded`. Context items are not affected, because they are whitespace-collapsed. The `\n` structure is intact and the JSON parses. | TESTED AND FAILED |
| Parser refuses replies outside the schema | 24 replies refused with `failure_kind` `invalid_output`:<br>- unknown, renamed or missing claim ids;<br>- a repeated claim key or field;<br>- an extra or missing entry field, or an extra top-level key;<br>- a verdict outside the vocabulary, lower-case, a list or a bool; an entry given as a string;<br>- a list reply, a reply nested under a key, two JSON objects, leading or trailing text, an echoed injection block;<br>- SUPPORTED without a quote, NOT_SUPPORTED with a quote;<br>- NaN, an empty reply, a malformed fence.<br>The reference reply is accepted. | TESTED AND PASSED |
| Evaluator refuses verdicts that do not match the extractor's claims (`c1`, `c2`) | unknown id, renamed id, missing, repeated and extra field: an `error` row with `invalid_output`, no judgments, `passed` and `score` None | TESTED AND PASSED |
| Planted bugs (6) | Each one was caught, and the file was restored and checked with `cmp`:<br>- the `<` escape removed;<br>- the U+2028 escape removed;<br>- the unknown-key check removed;<br>- extra entry fields allowed;<br>- duplicate keys allowed;<br>- raw newlines in the payload. | TESTED AND PASSED |
| Injection data | 12 items and 13 claims, labels only `not_mentioned` or `contradicted`. Accepted by the runner's `load_items` and `validate_items` (`require_full_context=True`) and by `compare_smoke.read_expected`. The JSONL and CSV expected files agree, and every item renders inside the DATA line. | TESTED AND PASSED |
| Real-judge behaviour on the injection items | not run (no model calls) | NOT TESTED |

**Format choice made without asking.** No pilot tool reads an expected-label JSONL: `score_claim_support` reads label CSVs, and `compare_smoke` reads `item_id, claim_id, expected_label, reason` CSV. So, as well as the requested `injection_expected.jsonl`, `injection_expected.csv` holds the same rows in the `compare_smoke` format, and a test keeps the two in agreement. Delete the CSV if it is not wanted.

### 6.4 Results after Part C

| Scenario | Command | Label |
|---|---|---|
| C1 tests | `pytest tests/policy/test_unvalidated_judge_cannot_loosen.py`: 146 passed, 17 xfailed (strict) | TESTED AND PASSED (the 17 xfails are the findings) |
| C2 tests | `pytest tests/evaluation/test_claim_support_injection.py`: 195 passed, 4 xfailed (strict) | TESTED AND PASSED (the 4 xfails are the finding) |
| Ruff | F401, F821, F841 and E402 on the new test files: all checks passed | TESTED AND PASSED |
| Full suite | `env -u DATABASE_URL pytest -q --tb=short -rs`: 5813 passed, 106 skipped, 21 xfailed (the 17 C1 and 4 C2 strict xfails), 0 failed, 829 s. The skips need `DATABASE_URL` or Kafka. | TESTED AND PASSED |

### 6.5 Owner decisions requested

1. **Groundedness in 2.0.0 and 3.0.0 (C1 rows removed).** An unvalidated `llm_judge` score satisfies a declared metric or a threshold and so produces ALLOWED. The options are not exclusive:
   - (a) keep it as it is;
   - (b) retire groundedness as release-critical or thresholded in new rulesets, without changing 2.0.0 or 3.0.0 decisions already made;
   - (c) label groundedness as unvalidated in decision reports.

   Recommended: (c) now, and (b) for every new ruleset. 4.0.0 already refuses to gate it (R4).
2. **`claim_support` error rows under 2.0.0 (C1).** Errored rows on both versions hide a pass-rate regression (BLOCKED → REVIEW). Options:
   - keep it (no plan declares `claim_support` today);
   - refuse plans that declare `claim_support` under 2.0.0;
   - in a new semantics version, exclude non-score, no-verdict metrics from the case pass summary.

   Recommended: refuse `claim_support` in 2.0.0 and 3.0.0 plans, because its intended consumer is 4.0.0 case outcomes.
3. **U+0085 in the claim support payload (C2).** Proposed fix: add `"\u0085": "\\u0085"` to `_PAYLOAD_ESCAPES` and rename the normalisation to include it. The template and `PROMPT_TEMPLATE_HASH` stay unchanged, but rendered prompts change for inputs that contain NEL, so this needs a new judge implementation version, not an edit to frozen v3. Not applied.
