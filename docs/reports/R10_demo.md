# R10 end-to-end release demo (2026-12-24)

Command: `python -m tools.demo.run [--output DIR] [--seed N] [--per-level N]`. The default output is `<system temp>/r10-demo`, and an output folder inside the repository is refused.

Setup (defaults):
- Seed `20261224` and 200 LOW plus 200 MEDIUM classified cases. Each case is an arithmetic question with a reference answer checked deterministically by `exact_match`.
- The agent is a **scripted in-process agent**, and every judge is a **FAKE in-process judge**: no network, no model call. The output says so.
- The baseline answers 3 % of the cases wrongly (12 of 400, chosen by the seed). Each scenario lists the candidate's wrong answers.
- Storage is in-memory SQLite, one new database per release. The releases are tenant-owned (`ApiTriggerService.begin`, then `resume_execution`), with the clock fixed at 2026-12-24T12:00Z.
- Policies:
  - **2.0.0** is the default `PolicyRules()`.
  - **3.0.0** is built from the environment variables: gate `exact_match`, margin 0.05, alpha 0.05, statistically ungated `citation`, `groundedness` and `retrieval`, and `AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE=false`.
  - **4.0.0** is the same plus `AI_EVAL_POLICY_CASE_OUTCOMES`, with minima HIGH 1.0, MEDIUM 0.95 and LOW 0.90.

## Expected outcomes (written before the first run)

These expectations were written before the demo was run for the first time. They are not changed afterwards; any difference is reported under "Actual results".

| Scenario | 2.0.0 | 3.0.0 | 4.0.0 | Why |
|---|---|---|---|---|
| A. First release, no baseline | REVIEW `candidate_case_failures` | INCONCLUSIVE `metric_comparison_unmeasurable` | INCONCLUSIVE `metric_comparison_unmeasurable` | 2.0.0 still sees 12 failed cases. The gate has nothing to compare (`no_baseline`), and 4.0.0 has no ungated path. |
| B. Unchanged candidate (same 12 wrong answers) | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | ALLOWED `all_requirements_satisfied` | Any failed case sends 2.0.0 to review. 0 discordant pairs over 400 make `exact_match` NON_INFERIOR. Under 4.0.0, the 12 LOW/MEDIUM FAILs count as resolved: coverage is 1.0 at both levels. |
| C. Regressed candidate (12 + 60 wrong answers) | BLOCKED `pass_rate_regression` | BLOCKED `metric_meaningful_regression` | BLOCKED `metric_meaningful_regression` | A 15-point drop is far beyond the 0.05 margin. 4.0.0 inherits the gate, and the gate blocks before any case rule. |
| D. One HIGH-risk case added, no reviewer | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | INCONCLUSIVE `case_outcome_inconclusive` | 2.0.0 and 3.0.0 ignore classification. A pass-eligible HIGH case needs review, which is unavailable, so it is INCONCLUSIVE `reviewer_unavailable`; HIGH coverage 0/1 also misses 1.0. |
| E. `claim_support` consulted, judge not validated | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | INCONCLUSIVE `case_risk_coverage_insufficient` | Under 2.0.0 and 3.0.0, `claim_support` is not gated. Under 4.0.0 each correct case consulting the unvalidated judge is INCONCLUSIVE (`judge_not_validated`, registry `RECORD_MISSING`); only the 12 trusted FAILs resolve, so coverage is about 0.03. |
| F. Mixed dataset (40 of 400 unclassified) | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | BLOCKED `dataset_not_fully_classified` | B6: 4.0.0 needs every case classified; the earlier versions ignore classification. |
| G. Synthetic external judge record through the registry | — | — | INCONCLUSIVE `case_risk_coverage_insufficient` | `external_evidence` gives INCONCLUSIVE with `EXTERNAL_ANNOTATION_RULES_UNVERIFIABLE`. The registry refuses the external label set, so no record can exist and the resolution is `RECORD_MISSING`. The judge is never validated, and the release is as in E. |
| H. `groundedness` under 2.0.0 | REVIEW `candidate_case_failures` (the B decision) | — | — | The decision carries `unvalidated_judge_metrics` with `groundedness`, `not_validated` / `no_validation_record`. |

## Actual results

The default run (`python -m tools.demo.run`, seed `20261224`, 200 + 200 cases) took 9 min 40 s. It wrote `results.md`, `results.json` and 20 files under `details/` to `%TEMP%\r10-demo`. **Label: TESTED AND PASSED** (the run itself); the comparison follows.

| Scenario | 2.0.0 | 3.0.0 | 4.0.0 | Matches expectation |
|---|---|---|---|---|
| A | REVIEW `candidate_case_failures` | INCONCLUSIVE `metric_comparison_unmeasurable` (`no_baseline`) | INCONCLUSIVE `metric_comparison_unmeasurable` (`no_baseline`) | yes |
| B | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | ALLOWED `all_requirements_satisfied`; 400 rows: LOW 194 PASS / 6 FAIL, MEDIUM 194 PASS / 6 FAIL | yes |
| C | BLOCKED `pass_rate_regression` | BLOCKED `metric_meaningful_regression` | BLOCKED `metric_meaningful_regression`; 72 FAIL rows | yes |
| D | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | INCONCLUSIVE `case_outcome_inconclusive`; the HIGH row is INCONCLUSIVE with `reviewer_unavailable` | yes |
| E | **REFUSED at plan admission** | **REFUSED at plan admission** | INCONCLUSIVE `case_risk_coverage_insufficient`; 388 INCONCLUSIVE + 12 FAIL rows, all 400 judge proofs `RECORD_MISSING` | **no** for 2.0.0 and 3.0.0; yes for 4.0.0 |
| F | REVIEW `candidate_case_failures` | ALLOWED `all_requirements_satisfied` | BLOCKED `dataset_not_fully_classified`; 360 rows for the classified cases | yes |
| G | — | — | INCONCLUSIVE `case_risk_coverage_insufficient`; external evidence `INCONCLUSIVE` + `EXTERNAL_ANNOTATION_RULES_UNVERIFIABLE`; the study registered, the external label set refused ("only a human LabelSet can be registered; external or model label sets are refused."), resolution `RECORD_MISSING`, `validated: false` | yes |
| H | REVIEW `candidate_case_failures`, label `[{"metric_name": "groundedness", "engine_kinds": ["llm_judge"], "validation_status": "not_validated", "reason_code": "no_validation_record"}]` | — | — | yes |

### The one difference: E under 2.0.0 and 3.0.0

- **Expected:** REVIEW `candidate_case_failures` (2.0.0) and ALLOWED (3.0.0). The `claim_support` metric was assumed to be carried as a descriptive metric.
- **Actual:** `ApiTriggerService.begin` refuses the plan before any agent call: "Plan '<plan>' declares claim_support, case-outcome evidence with no score and no pass verdict; decision semantics 2.0.0 cannot use it, so the plan is refused before any agent call." (likewise for 3.0.0). No execution, bundle or decision exists, so the demo records `refused` / `plan_admission_refused`.
- **Explanation:** this is the existing case-outcome metric admission rule (`release/plan_admission.py`, `CASE_OUTCOME_EVIDENCE_METRICS`). `claim_support` produces case-outcome evidence only: no score and no pass verdict. 2.0.0 and 3.0.0 have nothing that could use it, so a plan declaring it is refused rather than run and silently ignored. My expectation missed this rule. The behaviour is fail-closed and correct, and it was not changed.

### How the demo is built, and choices made without asking

1. **Scripted in-process agent, not `FixtureAgentExecutor`.** A probe showed that the fixture executor records no `evaluator_set` on its runs. Under 4.0.0 every case then becomes INCONCLUSIVE (`measurement_unavailable`, `judgment_missing`), with `case_risk_coverage_insufficient`, so no 4.0.0 scenario could ever be ALLOWED. The demo therefore uses `EvaluationPlanExecutor` with a scripted agent (`ScriptedAgent`: an answer lookup plus a seeded wrong-answer set). It is equally deterministic and makes no network or model call. The output labels the agent "scripted in-process agent (deterministic, no model call)".
2. **FAKE judge.** `FakeJudgeModel` (`model = "FAKE-in-process-judge"`, host `fake.invalid`) always returns `SUPPORTED` for claims and `1.0` for groundedness. It is named FAKE in `results.md`, in `results.json` and on stdout.
3. **Scenario A is evaluated by the policy engine only.** The release service always takes the baseline from the plan's required `from_agent_version_id`, so a first release cannot go through it. The demo records the exact `PolicySubject` the service built for B (it wraps `service.evaluate_release_policy` for that one call) and removes its baseline. It then evaluates it with the real `evaluate_release_policy` under the same pinned rules. The `path` column says "policy engine only".
4. **3.0.0 and 4.0.0 policies come from the environment variables** through `rules_from_environment`, which exercises the new selector. The 3.0.0 policy sets `AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE=false`, as `docs/policy/rules.md` recommends for gated policies. With the default `true`, any failed case would make 3.0.0 REVIEW. 4.0.0 ignores the flag.
5. **The wrong answers are shared between baseline and candidate.** The baseline gets 3 % wrong answers chosen by the seed; B uses the same set for the candidate (0 discordant pairs), and C adds 15 % more. The failures are there so that 2.0.0's `candidate_case_failures` and 4.0.0's handling of LOW/MEDIUM FAILs (resolved, not blocking) are both visible.
6. **One new in-memory database per release, and tenant-owned releases.** G registers a study for the demo tenant, and the registry refuses unowned writes.
7. **G uses a SYNTHETIC external label set** (44 invented items, `example.invalid` source, CC0). Every name says SYNTHETIC. No real dataset or pilot file is read.
8. **The output folder must be outside the repository.** A folder inside it is refused with exit code 2, and nothing is written (tested).
9. **Reproducibility covers outcomes, not identifiers.** `results.json` and `results.md` hold no ids or timestamps, and the plan id in a refusal is masked as `<plan>`, so two runs are byte-identical. The `details/` files are the stored decision details and contain random bundle and decision ids, so they differ between runs by design.

### Files

New (listed in `/mnt/c/Users/user/R10_2c_snapshots/semantics4_selector/NEW_FILES.txt`):
- `tools/demo/__init__.py`;
- `tools/demo/run.py`;
- `tests/tools/test_demo_reproducible.py`;
- this report.

No source file under `src/` was changed for the demo.

### Tests

`tests/tools/test_demo_reproducible.py` (5 tests) runs the demo twice on seed 7 with 6 + 6 cases into two temporary folders and checks:
- byte-identical `results.json` and `results.md`;
- every scenario and version present, with a details file for each;
- the FAKE and scripted labels;
- the outcomes that are structural at any size (A `metric_comparison_unmeasurable`, F `dataset_not_fully_classified`, G never validated with the external finding, H label present);
- an output folder inside the repository is refused.

Result: **5 passed** in 54.83 s.

At that size the gate is underpowered. The 20-case smoke run gave `metric_noninferiority_not_shown` for B, C, D, F and G under 3.0.0/4.0.0, so the test does not assert those outcomes.

### Verification

| Scenario | Label | Evidence |
|---|---|---|
| Expectations written before the first run | INSPECTED ONLY | The expectations table was written before `tools.demo.run` had ever run; it is unchanged. |
| Smoke runs (`--per-level 10`) | TESTED AND FAILED, then fixed | Three code faults were found and fixed: a wrong ORM model name, a wrong column name (`risk`), and an uncaught plan-admission refusal. The fourth smoke run completed in 68 s. |
| Default demo run | TESTED AND PASSED | 20 rows, as in the table above; 9 min 40 s |
| Reproducibility test | TESTED AND PASSED | 5 passed |
| Full suite without `DATABASE_URL`, after the final code change | TESTED AND PASSED | 6046 passed, 120 skipped, 21 xfailed in 1209.64 s; 0 failed (details in `docs/reports/R10_semantics_4_selector.md`) |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | 290 of 290 modules, `RESULT: OK` |
| Model or network calls | INSPECTED ONLY | The agent and both judges are in-process classes, and no HTTP invoker or provider client is constructed. Not measured by a network monitor. |
