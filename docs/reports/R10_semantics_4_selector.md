# R10 decision semantics 4.0.0 environment selector (2026-12-24)

Scope: owner decision "yes" on open point 2 of `docs/reports/R10_semantics_4_slice4.md`. `AI_EVAL_POLICY_CASE_OUTCOMES`, a JSON `CaseOutcomeRules`, is read by `rules_from_environment`. No rule, outcome, category, priority or pinned hash changed. No model was called.

## Behaviour

- **Unset or blank** (whitespace only): nothing changes. Every ruleset and content hash is byte-identical to before: the default 2.0.0, thresholded, gated 3.0.0, and gated with the review flag (tested).
- **Set:** it must be a JSON object with exactly `min_resolved_coverage_high`, `min_resolved_coverage_medium` and `min_resolved_coverage_low`, each a number in [0, 1]. It then gives a 4.0.0 ruleset. It composes with `AI_EVAL_POLICY_METRIC_THRESHOLDS`, `AI_EVAL_POLICY_UNGATED_METRICS` and `AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE`.
- **Requirements:** `AI_EVAL_POLICY_STATISTICAL_GATE` and an explicit `AI_EVAL_POLICY_VERSION` that is not a default version (1.7.0, 1.7.1). Without either, it is refused.
- **Refusals** (`ValueError`, which stops the process at import, because `DEFAULT_RULES = rules_from_environment()`):
  - invalid JSON, including `NaN` and `Infinity`;
  - a non-object;
  - a missing minimum;
  - a minimum that is not a number in [0, 1] (string, boolean, null, out of range);
  - an unknown key;
  - a gate on an `llm_judge` metric (R4).

  There is never a fallback to 2.0.0 or 3.0.0.
- **Errors** name the variable and give only validation locations and error types, never the value.

## Fail-closed choices made without asking

1. **`NaN` and `Infinity` are refused as invalid JSON**, through `json.loads(parse_constant=...)`. They are not left to the range check. Python's JSON parser accepts them by default.
2. **An unknown key is reported as `unknown_key:extra_forbidden`, without its name.** Before this change, my first implementation echoed the key name, and the test that the error never shows the value caught it. A key is part of the value, so its name is masked.
3. **A reused default policy version gets its own error naming `AI_EVAL_POLICY_VERSION`**, like the review and ungated variables. Without it, the model validator's error had an empty location (`:value_error`).
4. **The 4.0.0 branch runs before every other branch** of `rules_from_environment`. A set `AI_EVAL_POLICY_CASE_OUTCOMES` can therefore never take the 2.0.0, thresholded or 3.0.0 paths.
5. **Refusing to start means the process fails at import with exit code 1** (the `ValueError` escapes during module import). This is the same behaviour as the existing policy variables. The documented exit code 2 for invalid configuration is not produced, because no entrypoint validates the policy variables before import. This is unchanged, and recorded as known limit 4.

## Known limits (open points 1, 3 and 4 of slice 4, kept as they are, plus one found here)

1. **The deployer trusts the decision-entry verification of the case outcome rows** and does not re-read them. On PostgreSQL the trigger refuses UPDATE and DELETE; SQLite has no such trigger.
2. **`unvalidated_judge_metrics` (Part D) is unchanged under 4.0.0.** It labels `claim_support` `no_validation_record`, even where a case proof cites a VALIDATED record.
3. **The release route does not catalog-check 2.0.0** (D4). The deployer remains the enforcing check there.
4. **A malformed policy variable exits 1, not 2** (choice 5). It applies to all `AI_EVAL_POLICY_*` variables, not only the new one.

## Files

Pre-change copies are in `/mnt/c/Users/user/R10_2c_snapshots/semantics4_selector/` (`engine.py`, `rules.md`, `semantics_changelog.md`, `case_outcomes.md`, `.env.example`); new files are listed in `NEW_FILES.txt` there.

- `src/ai_eval_platform/policy/engine.py`:
  - `ENV_CASE_OUTCOMES`;
  - `_validation_locations` (masks unknown keys);
  - `_reject_non_finite_constant`;
  - `parse_case_outcomes`;
  - the 4.0.0 branch in `rules_from_environment`;
  - `__all__`.
- `docs/policy/rules.md`: the environment table row, and the selector section (variable, requirements, refusals, error rule).
- `docs/policy/semantics_changelog.md`: the slice-4 sentence is now in the past tense; a new subsection "environment selector".
- `docs/cases/case_outcomes.md`: the "Not in scope" bullet now says the minima are chosen at demo time, and names the variable.
- `.env.example`: the commented variable, with an example.
- New: `tests/policy/test_policy_case_outcomes_environment.py` (40 tests); this report.

No existing test was changed, deleted or skipped. The guard in `tests/policy/test_decision_semantics_4_engine.py` still passes, unchanged: `case_outcomes` inside the gate JSON is still refused, and an environment without the new variable never selects 4.0.0.

## Tests (`tests/policy/test_policy_case_outcomes_environment.py`)

- The variable name is exported.
- Unset and three blank forms: default, thresholded, gated and reviewed rulesets are equal and hash-identical to before, the semantics stay 2.0.0 or 3.0.0, and the serialised rules hold no `case_outcomes`.
- A complete 4.0.0 policy from the environment: rules, version and hash equal the same ruleset built in code. It also composes with thresholds, ungated metrics and the review flag.
- Refused:
  - without the gate (the message names both variables);
  - without a version, or with a blank one;
  - with a default version;
  - an `llm_judge` gate (the same gate alone still gives 3.0.0).
- 19 malformed values refused: invalid JSON, a non-object (4 forms), each minimum missing, `{}`, out of range (2), a string, a boolean, null, `NaN`, `Infinity`, and two unknown keys.
- 4 error messages checked to never contain the value, number or key name.
- Process level:
  - a subprocess importing `ai_eval_platform.policy.engine` with a malformed value fails, names the variable on stderr, and never prints 4.0.0;
  - with a valid value it starts and reports `4.0.0`.
- End to end: a 4.0.0 release under the ruleset built only from the environment is ALLOWED `all_requirements_satisfied`, with 100 case outcome rows.

## Verification

| Scenario | Label | Evidence |
|---|---|---|
| New tests before the implementation | TESTED AND FAILED (as intended) | **31 failed, 8 passed** in 7.54 s. The 8 already passed on the old code: the four blank forms (nothing to read), the two version-required cases and the two default-version cases (the gate variable alone already demands an explicit, non-default version). |
| First green attempt | TESTED AND FAILED, then fixed | 3 failed, 36 passed. Two were the default-version cases, which had only a bare `:value_error` message; fixed with choice 3. My own new test had guessed the lowercase message text `policy_version`; it now matches `AI_EVAL_POLICY_VERSION` and also requires the selector's name. The third was an unknown key echoed in the error; fixed with choice 2. |
| Selector, environment, 4.0.0 engine, gate-rule, threshold-config and pinned-policy suites | TESTED AND PASSED | 197 passed in 67.36 s (before the end-to-end test was added) |
| The new file with the end-to-end release test | TESTED AND PASSED | 40 passed in 48.89 s |
| Full suite `env -u DATABASE_URL python -m pytest -q --tb=short -rs`, after the final code change of both steps | TESTED AND PASSED | **6046 passed, 120 skipped, 21 xfailed, 5 warnings in 1209.64 s; 0 failed** |
| Count reconciliation against slice 4 (6001 passed, 120 skipped) | INSPECTED ONLY | 6001 + 40 (selector) + 5 (demo) = 6046. Skipped unchanged at 120. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | 290 modules found, 290 imported from the wheel; `RESULT: OK`. `tools/` is not part of the wheel. |
| Ruff (`--isolated`, F and E9) on `tools/demo`, the changed source and the new tests | TESTED AND PASSED | All checks passed |
| No code comments | TESTED AND PASSED | `grep` finds no `#` comment in the new or changed Python files. The one `#` in `tools/demo/run.py` is inside a Markdown string. |
| PostgreSQL | NOT TESTED | The selector is pure configuration. No PostgreSQL run was made for this step. |
| Docs content | INSPECTED ONLY | Checked against `parse_case_outcomes` and `rules_from_environment` |
